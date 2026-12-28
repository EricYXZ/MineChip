"""Infer 1RW, 1R1W and single-copy 2R1W memories from SystemVerilog.

Use the normal Slang expression lowering and event/guard semantics. Memory
operations are collected before bit blasting a bank. Its read result becomes
a free word in the peripheral graph. All live accesses on each physical port
must provably agree. The independent reference remains the original HDL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property
from graphlib import TopologicalSorter

import pyslang as sl
from pyslang import ast as A

from . import frontend, macro_rtl, memrtl, rominfer
from .logic import ONE, ZERO, Logic, as_int, const, resize
from .macrogen import Spec


@dataclass
class InferredSRAM(macro_rtl.MacroInstance):
    """A physical SRAM whose state bits belong to a user array declaration."""

    inferred: bool = field(default=True, init=False)

    @cached_property
    def state(self):
        return {
            key: self.path + key.removeprefix("mem")
            for key in memrtl.state_names(self.depth, self.width)
        }


@dataclass
class _Access:
    expr: object
    guard: int
    address: tuple[int, ...]
    data: tuple[int, ...] = ()


@dataclass
class _Operand:
    """A logical read value bound to physical read pins after collection."""

    keys: tuple
    word: tuple[int, ...]
    uses: list[_Access] = field(default_factory=list)


@dataclass
class _Bank:
    inst: InferredSRAM
    outputs: tuple[int, ...]
    reads: list[_Access] = field(default_factory=list)
    writes: list[_Access] = field(default_factory=list)
    writer: object = None
    operands: dict[tuple[int, ...], _Operand] = field(default_factory=dict)


@dataclass
class _SharedAddress:
    """A tentative port-sharing obligation, distinguishable from safety checks."""

    path: str
    syntax: object


class _SeparatePorts(Exception):
    """A satisfiable sharing violation asks for a different physical boundary."""


_CONFLICT = "simultaneous SRAM addresses differ"


class _WordLogic(Logic):
    """Remember row-select muxes before their Boolean representation obscures them."""

    def __init__(self, graph, outputs):
        super().__init__(graph, "auto")
        self.words = set(outputs)
        self.muxes = {}
        self.row_tests = {}

    def equal(self, a, b):
        # A procedural decoder often compares a short address against a
        # 32-bit loop variable. Keep a hint about that pre-extension bus.
        test = super().equal(a, b)
        if abs(test) != ONE:
            for index, word in ((a, b), (b, a)):
                row = as_int(word)
                if row is not None:
                    self.row_tests.setdefault((test, row), index)
                    break
        return test

    def address_hint(self, access):
        row = as_int(access.address)
        if row is None:
            return access.address
        bits = self.row_tests.get((access.guard, row))
        if bits is not None:
            address = resize(bits, len(access.address))
            if super().equal(address, access.address) == access.guard:
                return address
        return None

    def mux(self, s, t, f):
        result = super().mux(s, t, f)
        if t in self.words and abs(result) > max(abs(s), abs(t), abs(f)):
            self.muxes[result] = (s, t, f)
        return result

    def collapse(self, literal, selectors):
        """Fold an exact decoded-row loop into one guarded macro output.

        mux(a, X, mux(b, X, Y)) == mux(a | b, X, Y). Only replace the
        predicate union by an unsigned range check if every row of precisely
        this address bus was present. Arbitrary defaults remain untouched.
        """
        if literal not in self.muxes:
            return literal
        word = self.muxes[literal][1]
        if word not in selectors:
            return literal
        expected, valid = selectors[word]
        value = literal
        covered = set()
        while value in self.muxes:
            test, selected, default = self.muxes[value]
            if selected != word or test not in expected:
                break
            covered.add(test)
            value = default
            if len(covered) == len(expected):
                return super().mux(valid, word, default)
        return literal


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


class _Infer(macro_rtl._Cut):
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
        bank = (
            self.banks.get(_target(e.left))
            if isinstance(e, A.AssignmentExpression)
            else None
        )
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

    def _check_rows(self, bank):
        if not any(
            a.guard != ZERO and as_int(a.address) is None
            for a in (*bank.reads, *bank.writes)
        ):
            raise ValueError("not an indexed memory")
        # Missing constant-decoded rows (or a tied high address) leave DFFs
        # that the reference can discard. Reject any *structural* hole here.
        # The final independent state correspondence remains mandatory.
        fixed_rows = set()
        patterns = set()
        for read in bank.reads:
            if read.guard == ZERO:
                continue
            row = as_int(read.address)
            if row is not None:
                fixed_rows.add(row)
                continue
            mask = sum(1 << j for j, v in enumerate(read.address) if abs(v) == ONE)
            value = sum(1 << j for j, v in enumerate(read.address) if v == ONE)
            patterns.add((mask, value))
        if (0, 0) not in patterns and any(
            row not in fixed_rows and not any(row & mask == v for mask, v in patterns)
            for row in range(bank.inst.depth)
        ):
            raise ValueError("some memory rows have no read path")

    def _choose_address(self, active, literals):
        if not active:
            raise ValueError("no active memory port")
        # An unconditional reference fixes the bus. Otherwise multiplex live
        # addresses. Keep decoded row loops on their existing binary bus when
        # an equality guard already implies the requested literal row.
        fixed = next((a for a in active if a.guard == ONE), None)
        if fixed is not None:
            address = fixed.address
        else:
            choices = []
            for a in active:
                if literals:
                    candidate = self.logic.address_hint(a) or a.address
                elif as_int(a.address) is None:
                    candidate = a.address
                else:
                    continue
                choices.append((a.guard, candidate))
            address = choices[0][1]
            for guard, candidate in choices[1:]:
                if candidate != address:
                    address = self.logic.choose(guard, candidate, address)
        return address

    def _address(self, accesses, *, trial=None, literals=False):
        active = [a for a in accesses if a.guard != ZERO]
        address = self._choose_address(active, literals)
        conflicts = []
        for access in active:
            if access.address == address:
                continue
            bad = self.raw.make(
                "AND", access.guard, -self.logic.equal(access.address, address)
            )
            # The native linker discharges every obligation with Z3 using
            # independently free inputs, old controller Qs and macro data.
            if trial is None:
                self.require_false(bad, access.expr, _CONFLICT)
            elif bad != ZERO:
                conflicts.append(bad)
        if conflicts:
            probe = _SharedAddress(trial, active[0].expr.syntax)
            self.obligations.append((self.raw.make("OR", *conflicts), probe, _CONFLICT))
        return address

    def _decoder(self, selectors, depth, address, reads, outputs):
        if len(reads) < depth:
            return
        aw = len(address)
        decoded = frozenset(
            self.logic.equal(address, const(row, aw)) for row in range(depth)
        )
        valid = ONE if depth == 1 << aw else self.logic.less(address, const(depth, aw))
        selectors.update((v, (decoded, valid)) for v in outputs)

    def _alias(self, literal):
        """Follow simple continuous wires only. The linker proves the result."""
        seen = set()
        while abs(literal) not in seen:
            seen.add(abs(literal))
            op, args = self.raw.nodes[abs(literal)]
            if op != "REF" or args[0] not in self.drivers:
                break
            source = self.drivers[args[0]]
            literal = source if literal > 0 else -source
        return literal

    def _static_pair(self, active):
        # Sharing a fixed port between disjoint reads needs just an address
        # mux. An output mux or a wide equality comparator is unnecessary.
        groups = [[], []]
        for read, operand in active:
            address = tuple(map(self._alias, read.address))
            for group in groups:
                if all(
                    other == address
                    or self.raw.make("AND", r.guard, read.guard) == ZERO
                    for r, _, other in group
                ):
                    group.append((read, operand, address))
                    break
            else:
                return None
        return groups if all(groups) else None

    def _read_pair(self, symbol, bank, selectors):
        """Bind all requests to two read ports without cloning any state.

        Direct operands get their own bus. More complex guarded expressions
        select one live address, then request the other port only for live
        accesses that differ. The regular address proof rejects any third
        simultaneous row, including across net aliases and control paths.
        """
        width = bank.inst.width
        ports = bank.outputs[:width], bank.outputs[width:]
        active = []
        for operand in bank.operands.values():
            guard = self.raw.make("OR", *(r.guard for r in operand.uses))
            if guard == ZERO:
                self.drive(operand.keys, ports[0], symbol)
                continue
            address = self._address(operand.uses, literals=True)
            self._decoder(
                selectors, bank.inst.depth, address, operand.uses, operand.word
            )
            active.append((_Access(operand.uses[0].expr, guard, address), operand))
        groups = self._static_pair(active)
        if groups:
            addresses = []
            for group, word in zip(groups, ports, strict=True):
                addresses.append(self._address([r for r, _, _ in group], literals=True))
                for _, operand, _ in group:
                    self.drive(operand.keys, word, symbol)
            return addresses
        first = self._choose_address([r for r, _ in active], literals=True)
        remaining = []
        for read, operand in active:
            same = self.logic.equal(read.address, first)
            guard = self.raw.make("AND", read.guard, -same)
            remaining.append(_Access(read.expr, guard, read.address))
            self.drive(operand.keys, self.logic.choose(same, *ports), symbol)
        second = self._address(remaining, literals=True)
        return first, second

    def cut(
        self, *, allow_feedback=False, allow_dual=False, trial=False, try_two=False
    ):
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
                self._decoder(
                    selectors, bank.inst.depth, address, bank.reads, bank.outputs
                )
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
            pin in unused
            for m in design.instances
            if m.kind != "rom"
            for pin in m.outputs.values()
        ):
            raise ValueError(
                "unobserved data lane may be absent from the RTL reference"
            )
        names = design.state_bits
        if len(set(names)) != len(names):
            raise ValueError("state name collision")
        if not allow_feedback:
            _check_placement(design)
        return design


def _check_placement(design):
    """Reject a feedback wire the current forward-only assembly cannot route."""
    graph = design.graph
    owner = {
        graph.inputs[pin]: macro.path
        for macro in design.instances
        for pin in macro.outputs.values()
    }
    deps = TopologicalSorter()
    for macro in design.instances:
        pending = [abs(graph.outputs[k]) for k in macro.inputs.values()]
        visited = set()
        parents = set()
        while pending:
            node = pending.pop()
            if node in visited:
                continue
            visited.add(node)
            if node in owner:
                parents.add(owner[node])
                continue
            op, args = graph.nodes[node]
            if op != "IN":
                pending.extend(map(abs, args))
        deps.add(macro.path, *parents)
    deps.prepare()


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
        compilation.addSyntaxTree(
            sl.syntax.SyntaxTree.fromFiles(paths, manager, options)
        )
        roots = compilation.getRoot().topInstances
        diagnostics = compilation.getAllDiagnostics()
        if (
            compilation.hasIssuedErrors
            or any(d.isError() for d in diagnostics)
            or len(roots) != 1
        ):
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
