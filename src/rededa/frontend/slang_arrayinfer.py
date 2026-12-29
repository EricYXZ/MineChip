"""Infer 1RW, 1R1W and single-copy 2R1W memories from SystemVerilog.

Use the normal Slang expression lowering and event/guard semantics. Memory
operations are collected before bit blasting a bank. Its read result becomes
a free word in the peripheral graph. All live accesses on each physical port
must provably agree. The independent reference remains the original HDL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pyslang as sl
from pyslang import ast as A

from .. import frontend, macro_rtl, rominfer
from .arrayinfer import (
    InferredSRAM,
    _Access,
    _Operand,
    _Bank,
    _WordLogic,
    _Allocation,
    _check_placement,
)
from .logic import ZERO, const, resize
from ..pnr.macrogen import Spec


@dataclass
class _SharedAddress:
    """A tentative port-sharing obligation, distinguishable from safety checks."""

    path: str
    syntax: object


class _SeparatePorts(Exception):
    """A satisfiable sharing violation asks for a different physical boundary."""


_CONFLICT = "simultaneous SRAM addresses differ"


def _target(expr):
    if (
        isinstance(expr, A.ElementSelectExpression)
        and isinstance(expr.value, A.NamedValueExpression)
        and expr.value.type.isUnpackedArray
        and isinstance(expr.value.symbol, A.VariableSymbol)
    ):
        return expr.value.symbol
    return None


def _candidates(root):
    # Typed symbols distinguish shadowed declarations and multiple instances
    # of the same parameterized module. Skip purely combinational arrays and
    # banks written only at literal indices, such as ordinary shift registers.
    result = {}

    def visit(assignment):
        if assignment.isNonBlocking:
            expr = assignment.left
            symbol = _target(expr)
            if symbol is not None and expr.selector.constant is None:
                result.setdefault(symbol, None)

    root.body.visit(lookup_table={A.ExpressionKind.Assignment: visit})
    return result


def _instance(symbol, top, separate, two_reads):
    ty = symbol.type.canonicalType
    if not (
        isinstance(ty, A.FixedSizeUnpackedArrayType)
        and ty.fixedRange.lower == 0
        and ty.arrayElementType.isIntegral
        and symbol.lifetime.name == "Static"
        and symbol.initializer is None
    ):
        raise ValueError("expected a zero-based, uninitialized fixed array")
    depth, width = ty.fixedRange.width, ty.arrayElementType.bitWidth
    # Use the generator's supported sizes. The physical state name convention
    # is numeric row, then the canonical packed bit number (omitted for width 1).
    Spec("sram", depth, width)
    if width > 1:
        bits = ty.arrayElementType.fixedRange
        if bits.right != 0 or bits.left != width - 1:
            raise ValueError("expected a descending [WIDTH-1:0] packed word")
    path = symbol.hierarchicalPath.removeprefix(top + ".")
    if not path or not re.fullmatch(
        r"[a-zA-Z_][a-zA-Z_0-9$]*(?:\[\d+\]|\.[a-zA-Z_][a-zA-Z_0-9$]*)*", path
    ):
        raise ValueError("ambiguous hierarchical array path")
    kind = "sram_1r1w" if path in separate else "sram"
    if path in two_reads:
        kind = "sram_2r1w"
    spec = macro_rtl._Spec("rededa_" + kind, kind, depth, width)
    return InferredSRAM(
        path,
        spec.module,
        spec.kind,
        depth,
        width,
        {pin: f"{path}.{pin}" for pin in spec.inputs},
        {pin: f"{path}.{pin}" for pin in spec.outputs},
    )


class _Infer(_Allocation, macro_rtl._Cut):
    """Execute ordinary controllers but intercept full-word array operations."""

    def __init__(
        self,
        root,
        manager,
        symbols,
        separate=(),
        two_reads=(),
        *,
        allow_rom=False,
        skip_cases=(),
    ):
        self.banks = {}
        self.images = rominfer.Images(skip_cases) if allow_rom else None
        self.active_process = None
        super().__init__(root, manager, {})
        for symbol in symbols:
            inst = _instance(symbol, self.top, separate, two_reads)
            if inst.path in self.macro_paths:
                raise ValueError("duplicate memory path")
            self.macro_paths.add(inst.path)
            self.macros.append(inst)
            outputs = []
            for pin in inst.outputs.values():
                key = (symbol, pin)
                self.input_keys[key] = pin
                outputs.append(self.ref(key))
            self.banks[symbol] = _Bank(inst, tuple(outputs))
        self.logic = _WordLogic(
            self.raw, (lit for bank in self.banks.values() for lit in bank.outputs)
        )

    def name(self, k):
        # A Slang bit key has an integer index. Virtual port keys instead hold
        # a qualified pin name, and never alias the original unpacked bits.
        return k[1] if isinstance(k[1], str) else super().name(k)

    def fail(self, obj, msg):
        # The frontend reports SAT with the original reason and UNKNOWN with
        # its own inconclusive diagnostic. Only SAT can request a second port.
        if isinstance(obj, _SharedAddress) and msg == _CONFLICT:
            raise _SeparatePorts({obj.path})
        super().fail(obj, msg)

    def prove_guards(self, g, tests):
        # Use the linker's resolved nets, including child port aliases. Keep
        # bounds/undefined-behavior checks strict even in the exploratory pass.
        checks, trials = [], {}
        for item in tests:
            if isinstance(item[1], _SharedAddress) and item[0] != ZERO:
                # Vector lanes in separate banks often share one address pair.
                trials.setdefault(item[0], []).append(item)
            else:
                checks.append(item)
        if checks:
            super().prove_guards(g, checks)
        separate = set()
        for group in trials.values():
            try:
                super().prove_guards(g, group)
            except _SeparatePorts:
                separate.update(obj.path for _, obj, _ in group)
        if separate:
            raise _SeparatePorts(separate)

    def keys(self, sym):
        if sym in self.banks:
            self.fail(sym, "unsupported whole-array reference or partial write")
        return super().keys(sym)

    def procedure(self, sym):
        self.active_process = sym
        try:
            super().procedure(sym)
        finally:
            self.active_process = None

    def _access(self, bank, expr, frame, data=()):
        width = (bank.inst.depth - 1).bit_length()
        # The native select operation emits the exact signed-index and
        # out-of-range read obligations under the current procedural guard.
        sel = self.select(expr, frame, write=bool(data))
        guard = self.guard
        if isinstance(sel, slice):
            addr = const(sel.start // bank.inst.width, width)
        else:
            addr = resize(sel, width)
            if data and len(sel) > width:
                # An out-of-range write must not alias a valid low address.
                guard = self.raw.make("AND", guard, *(-x for x in sel[width:]))
        return _Access(expr, guard, addr, data)

    def expr(self, e, f):
        if self.images is not None:
            word = self.images.read(self, e, f)
            if word is not None:
                return word
        symbol = _target(e)
        bank = self.banks.get(symbol)
        if bank is None:
            return super().expr(e, f)
        read = self._access(bank, e, f)
        bank.reads.append(read)
        if bank.inst.kind != "sram_2r1w":
            return bank.outputs
        # Accesses to the same address share one pending word. Port choices
        # can depend on the full set of guarded reads, so defer the binding.
        address = self.logic.address_hint(read) or read.address
        if address not in bank.operands:
            prefix = f"{bank.inst.path}.$read{len(bank.operands)}"
            keys = tuple((symbol, f"{prefix}[{i}]") for i in range(bank.inst.width))
            word = tuple(self.ref(k) for k in keys)
            self.logic.words.update(word)
            bank.operands[address] = _Operand(keys, word)
        operand = bank.operands[address]
        operand.uses.append(read)
        return operand.word

    def case(self, s, f):
        if self.images is None or not self.images.case(self, s, f):
            super().case(s, f)

    def assign(self, e, f):
        bank = self.banks.get(_target(e.left)) if isinstance(e, A.AssignmentExpression) else None
        if bank is None:
            return super().assign(e, f)
        if not (
            self.active_process is not None
            and f.clocked
            and e.isNonBlocking
            and not e.isCompound
            and not e.timingControl
            and not self.call_stack
        ):
            self.fail(e, "SRAM needs a positive-edge nonblocking whole-word write")
        if bank.writer is not None and bank.writer != self.active_process:
            self.fail(e, "multiple processes write the same array")
        bank.writer = self.active_process
        word = self.expr(e.right, f)
        if len(word) != bank.inst.width:
            self.fail(e, "memory assignment width mismatch")
        bank.writes.append(self._access(bank, e.left, f, word))

    def _drive_read(self, keys, word, symbol):
        self.drive(keys, word, symbol)

    def _address(self, accesses, *, trial=None, literals=False):
        active = [a for a in accesses if a.guard != ZERO]
        address = self._choose_address(active, literals)
        conflicts = []
        for access in active:
            if access.address == address:
                continue
            bad = self.raw.make("AND", access.guard, -self.logic.equal(access.address, address))
            # The linker discharges every obligation with RedProof using
            # independently free inputs, old controller Qs and macro data.
            if trial is None:
                self.require_false(bad, access.expr, _CONFLICT)
            elif bad != ZERO:
                conflicts.append(bad)
        if conflicts:
            probe = _SharedAddress(trial, active[0].expr.syntax)
            self.obligations.append((self.raw.make("OR", *conflicts), probe, _CONFLICT))
        return address

    def cut(self, *, allow_feedback=False, allow_dual=False, trial=False, try_two=False):
        if not self.macros:
            raise ValueError("no supported memory accesses")
        selectors = {}
        for symbol, bank in self.banks.items():
            if not bank.reads or not bank.writes:
                raise ValueError("an inferred SRAM needs a read and a write")
            self._check_rows(bank)
            kind = bank.inst.kind
            read_pins = ()
            if kind == "sram_2r1w":
                first, second = self._read_pair(symbol, bank, selectors)
                read_pins = first + second
                write_address = self._address(bank.writes, literals=True)
            elif kind == "sram_1r1w":
                address = self._address(
                    bank.reads,
                    trial=bank.inst.path if try_two else None,
                    literals=True,
                )
                read_pins = address
                write_address = self._address(bank.writes, literals=True)
            else:
                address = self._address(
                    (*bank.reads, *bank.writes),
                    trial=bank.inst.path if trial else None,
                    literals=allow_dual,
                )
                write_address = address
            if kind != "sram_2r1w":
                self._decoder(selectors, bank.inst.depth, address, bank.reads, bank.outputs)
            we = self.raw.make("OR", *(w.guard for w in bank.writes))
            if we == ZERO:
                raise ValueError("no active write")
            # Multiple NBAs from a single process update the same location.
            # A later enabled assignment overrides earlier enabled writes.
            data = bank.writes[0].data
            for write in bank.writes[1:]:
                data = self.logic.choose(write.guard, write.data, data)
            pins = (we, *write_address, *data, *read_pins)
            for pin, value in zip(bank.inst.inputs.values(), pins, strict=True):
                key = (symbol, pin)
                self.output_keys[key] = pin
                self.drive((key,), (value,), symbol)
        if selectors:
            for bindings in (self.drivers, self.next):
                for key, literal in bindings.items():
                    bindings[key] = self.logic.collapse(literal, selectors)
        design = self.finish(allow_registers=True)
        if not design.clock or not design.outputs:
            raise ValueError("no physical clock or visible output")
        unused = set(design.graph.unused_inputs)
        if any(
            pin in unused for m in design.instances if m.kind != "rom" for pin in m.outputs.values()
        ):
            raise ValueError("unobserved data lane may be absent from the RTL reference")
        names = design.state_bits
        if len(set(names)) != len(names):
            raise ValueError("state name collision")
        if not allow_feedback:
            _check_placement(design)
        return design


def split(
    files,
    top,
    parameters=None,
    include_dirs=(),
    defines=(),
    *,
    allow_feedback=False,
    allow_dual=False,
    allow_two_reads=False,
    allow_rom=False,
) -> macro_rtl.SplitDesign | None:
    """Partition behavioral SRAMs and single-clock peripheral logic, or decline.

    No replacement RTL is emitted. Call the normal frontend when this optional
    recognition pass returns None. An elaboration error, unsupported access or
    inconclusive guard proof cannot produce an inferred hard macro. Set
    allow_feedback only for a backend able to return read data to WE/DIN.
    With allow_dual, a proven read/write address conflict can use independent
    ports. Also set allow_two_reads to permit a second read port on the
    same physical Qs. Simultaneous writes to different rows, a third active
    read row and combinational read-address loops are never permitted.
    Set allow_rom for aligned packed constant-table reads inside a
    synchronous design. The ROM has no clock or architectural state.
    """
    if not isinstance(top, str) or not re.fullmatch(r"[A-Za-z_]\w*", top):
        return None
    paths = frontend._sources(files)
    if not paths:
        return None
    opts = A.CompilationOptions()
    opts.topModules = {top}
    opts.paramOverrides = frontend._options(parameters)
    manager = sl.SourceManager()
    for folder in frontend._sources(include_dirs):
        manager.addUserDirectories(folder)
    pp = sl.parsing.PreprocessorOptions()
    pp.predefines = frontend._options(defines)
    options = sl.Bag([opts, pp])
    compilation = A.Compilation(options)
    try:
        compilation.addSyntaxTree(sl.syntax.SyntaxTree.fromFiles(paths, manager, options))
        roots = compilation.getRoot().topInstances
        diagnostics = compilation.getAllDiagnostics()
        if compilation.hasIssuedErrors or any(d.isError() for d in diagnostics) or len(roots) != 1:
            return None
        symbols = _candidates(roots[0])
        if not symbols and not (allow_rom and rominfer.has_candidate(roots[0])):
            return None
        separate, two_reads, skipped = set(), set(), set()
        while True:
            # All retries are monotone. Each one either upgrades at least
            # one bank or permanently keeps more control tables as logic.
            # Reuse typed symbols, but never retain an old boundary or proof.
            design = _Infer(
                roots[0],
                manager,
                symbols,
                separate,
                two_reads,
                allow_rom=allow_rom,
                skip_cases=skipped,
            )
            design.walk(roots[0].body)
            try:
                result = design.cut(
                    allow_feedback=allow_feedback,
                    allow_dual=allow_dual,
                    trial=allow_dual,
                    try_two=allow_dual and allow_two_reads,
                )
            except _SeparatePorts as conflict:
                paths = conflict.args[0]
                if not paths or paths & two_reads:
                    return None
                two_reads.update(separate & paths)
                separate.update(paths)
                continue
            if design.images is not None:
                controls = design.images.state_tables(result) - skipped
                if controls:
                    skipped.update(controls)
                    # The restored control logic can prove more accesses
                    # mutually exclusive. Try the smaller banks again.
                    separate.clear()
                    two_reads.clear()
                    continue
            return result
    except ValueError:
        return None
