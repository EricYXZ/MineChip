"""Native inference of asynchronous ROMs and single-copy, one-writer arrays.

Collect guarded accesses in source order before choosing a port count. While
testing a proposed port, each pending read operand is an unrestricted word.
Only a *proved* compatibility allows sharing. A satisfiable counterexample
can request another physical port, but inconclusive checks always decline.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field

from .. import arrayinfer as arrays
from .. import macro_rtl as boundary
from .. import native_hdl as hdl
from .. import native_macro
from .logic import ONE, ZERO, as_int, const, resize
from .native_macro import _static


@dataclass
class InferredROM(boundary.MacroInstance):
    inferred: bool = field(default=True, init=False)


def _spec(kind, depth, width):
    return boundary._Spec("rededa_" + kind, kind, depth, width)


def _bank(e, scope):
    if e.op == "[]" and e.args[0].op == "id":
        candidate = scope.get(e.args[0].value)
        if isinstance(candidate, arrays._Bank):
            return candidate
    return None


class _Infer(arrays._Allocation, native_macro._Cut):
    def __init__(self, modules, top, allow_rom, skip_cases):
        super().__init__(modules, top, {})
        self.logic = arrays._WordLogic(self.raw, ())
        self.banks = {}
        self.signed = {}
        self.virtual = {}
        self.guard = ONE
        self.bounds = []
        self.proofs = []
        self.results = {}
        self.images = {} if allow_rom else None
        self.parameters = {}
        self.case_paths = {}
        self.skip_cases = skip_cases
        # The common allocation routines only follow simple alias drivers.
        self.drivers = self.drv

    @contextmanager
    def enabled(self, condition):
        previous = self.guard
        self.guard = self.bit("AND", previous, condition)
        try:
            yield
        finally:
            self.guard = previous

    def declare(self, d, scope, path, override=None):
        if not d.unpacked or d.kind == "wire":
            super().declare(d, scope, path, override)
            if d.kind in ("parameter", "localparam"):
                # Track the binding, not just the textual name. Two generated
                # instances of one declaration may have different images.
                pin = scope[d.name]
                self.parameters[id(pin)] = pin, path + d.name
            return
        if d.direction or d.init or d.kind not in ("reg", "logic"):
            hdl.error(d, "expected an internal, uninitialized register array")
        left, right = (self.int(x, scope) for x in d.unpacked)
        width, first, delta = self.dimensions(d, scope)
        if min(left, right) != 0 or first or delta != 1:
            hdl.error(d, "expected zero-based rows and [WIDTH-1:0] words")
        name = path + d.name
        if name in self.banks:
            hdl.error(d, "ambiguous hierarchical memory name")
        spec = _spec("sram", abs(left - right) + 1, width)
        inst = native_macro._instance(arrays.InferredSRAM, name, spec)
        scope[d.name] = self.banks[name] = arrays._Bank(inst, ())
        self.signed[name] = d.signed

    def pin(self, scope, e):
        pin = super().pin(scope, e)
        if isinstance(pin, arrays._Bank):
            hdl.error(e, "whole-array references and partial writes are unsupported")
        return pin

    def natural(self, e, env):
        bank = _bank(e, env)
        if bank is not None:
            return bank.inst.width, self.signed[bank.inst.path]
        return super().natural(e, env)

    def _index(self, word, depth, expr, label, write=False):
        """Preserve high bits until bounds have been checked or write disabled."""
        bits = word.bits
        if word.signed and as_int(bits, True) is None:
            hdl.error(expr, "expected an unsigned memory index")
        while len(bits) > 1 and bits[-1] == ZERO:
            bits = bits[:-1]
        valid = ONE
        if (1 << len(bits)) > depth:
            valid = self.logic.less(bits, const(depth, len(bits)))
        if word.signed and as_int(word.bits, True) < 0:
            valid = ZERO
        if not write and valid != ONE:
            self.bounds.append((self.bit("AND", self.guard, -valid), expr, label))
        return resize(bits, (depth - 1).bit_length()), valid

    def _access(self, bank, e, scope, live, data=()):
        index = self.read(e.args[1], scope, live)
        address, valid = self._index(index, bank.inst.depth, e, "SRAM row", bool(data))
        guard = self.bit("AND", self.guard, valid) if data else self.guard
        return arrays._Access(e, guard, address, data)

    def _read_word(self, bank, e, scope, live):
        read = self._access(bank, e, scope, live)
        bank.reads.append(read)
        address = self.logic.address_hint(read) or read.address
        if address not in bank.operands:
            stem = f"{bank.inst.path}.$read{len(bank.operands)}"
            keys = tuple(f"{stem}[{i}]" for i in range(bank.inst.width))
            word = tuple(self.ref(k) for k in keys)
            self.virtual.update(zip(keys, word, strict=True))
            self.logic.words.update(word)
            bank.operands[address] = arrays._Operand(keys, word)
        operand = bank.operands[address]
        operand.uses.append(read)
        return hdl.Word(operand.word, self.signed[bank.inst.path])

    def _rom(self, name, words, width, address, *, case=False):
        key = name, words, width, address
        if key in self.images:
            return self.images[key]
        path = name
        ordinal = 0
        while path in self.macro_paths or path in self.banks:
            ordinal += 1
            path = f"{name}_read{ordinal}"
        spec = _spec("rom", len(words), width)
        inst = native_macro._instance(InferredROM, path, spec, words)
        data = self.boundary(inst)
        self.outputs.update(zip(inst.inputs.values(), address, strict=True))
        if case:
            self.case_paths[path] = name
        self.images[key] = data
        return data

    def _image(self, e, scope, live):
        base, offset, *size = e.args
        if base.op != "id" or _static(offset, scope):
            return None
        binding = self.parameters.get(id(scope.get(base.value)))
        if binding is None:
            return None
        pin, name = binding
        source = pin.word
        width = self.int(size[0], scope) if size else 1
        if width <= 0 or source.first or source.delta != 1 or len(source.bits) % width:
            return None
        depth = len(source.bits) // width
        if depth < 2:
            return None
        if width == 1:
            row = offset
        elif offset.op == "*" and len(offset.args) == 2:
            left, right = offset.args
            if _static(right, scope) and self.int(right, scope) == width:
                row = left
            elif _static(left, scope) and self.int(left, scope) == width:
                row = right
            else:
                return None
        elif (
            offset.op in ("<<", "<<<")
            and not width & (width - 1)
            and self.int(offset.args[1], scope) == width.bit_length() - 1
        ):
            row = offset.args[0]
        else:
            return None
        n, signed = self.natural(offset, scope)
        if (depth - 1) * width >= (1 << (n - int(signed))):
            hdl.error(offset, "truncated packed ROM offset")
        _spec("rom", depth, width)
        # The scale operator can widen an arithmetic row expression. Dropping
        # its context would let e.g. a two-bit (row+1'b1) wrap before the
        # bounds proof, while the source computes (row+1'b1)*4 in 32 bits.
        index = self.read(row, scope, live, n, signed)
        address, _ = self._index(index, depth, e, "ROM row")
        if as_int(address) is not None:
            return None
        words = tuple(as_int(source.bits[i : i + width]) for i in range(0, len(source.bits), width))
        return hdl.Word(self._rom(name, words, width, address))

    def read(self, e, scope, live, context=0, sign=None):
        bank = _bank(e, scope)
        if bank is not None:
            return self._read_word(bank, e, scope, live)
        if self.images is not None and e.op in ("[]", "+:"):
            word = self._image(e, scope, live)
            if word is not None:
                return word
        if e.op == "?:":
            width, signed = self.natural(e, scope)
            width = max(context, width)
            signed = signed and sign is not False
            test, yes, no = e.args
            condition = self.truth(test, scope, live)
            if abs(condition) == ONE:
                arm = yes if condition == ONE else no
                return hdl.Word(self.fit(arm, scope, live, width, signed), signed)
            with self.enabled(condition):
                a = self.fit(yes, scope, live, width, signed)
            with self.enabled(-condition):
                b = self.fit(no, scope, live, width, signed)
            return hdl.Word(self.logic.choose(condition, a, b), signed)
        if e.op in ("&&", "||"):
            a = self.truth(e.args[0], scope, live)
            conjunction = e.op == "&&"
            with self.enabled(a if conjunction else -a):
                b = self.truth(e.args[1], scope, live)
            return hdl.Word((self.bit("AND" if conjunction else "OR", a, b),))
        return super().read(e, scope, live, context, sign)

    def _case_image(self, stmt, scope, frame):
        """Only dense, constant, total combinational lookups qualify."""
        if stmt.expr.op != "id":
            return False
        aw, signed = self.natural(stmt.expr, scope)
        if signed or not 1 <= aw <= 12:
            return False
        depth = 1 << aw
        _, label_width, _ = self._case_type(stmt, scope)
        target = default = None
        table = {}
        branches = 0
        for labels, body in stmt.cases:
            if len(body) != 1 or body[0].kind != "=" or body[0].lhs.op != "id":
                return False
            assignment = body[0]
            if not _static(assignment.rhs, scope):
                return False
            keys = self.destinations(assignment.lhs, scope)
            if target is not None and keys != target:
                return False
            target = keys
            width = len(keys)
            if width > 512 or width * depth > 65536:
                return False
            value = as_int(self.read(assignment.rhs, scope, frame, width).wide(width))
            if value is None:
                return False
            if not labels:
                if default is not None:
                    return False
                default = value
            else:
                branches += 1
            for label in labels:
                if not _static(label, scope):
                    return False
                row = as_int(self.fit(label, scope, frame, label_width, False))
                if row is None or not 0 <= row < depth or row in table:
                    return False
                table[row] = value
        if (
            branches < 2
            or len(table) * 2 < depth
            or set(table) != set(range(len(table)))
            or (default is None and len(table) != depth)
        ):
            return False
        stem = target[0].rsplit("[", 1)[0] if len(target) > 1 else target[0]
        name = stem + "_table"
        if name in self.skip_cases:
            return False
        address = self.read(stmt.expr, scope, frame).bits
        if as_int(address) is not None:
            return False
        words = tuple(table.get(i, default) for i in range(depth))
        data = self._rom(name, words, len(target), address, case=True)
        frame.update(zip(target, data, strict=True))
        return True

    def _cases(self, stmt, scope, live):
        original, n, signed = self._case_type(stmt, scope)
        key = self.fit(stmt.expr, scope, live, n, signed)
        arms = []
        default = None
        covered = set()
        for labels, branch in stmt.cases:
            if not labels:
                if default is not None:
                    hdl.error(stmt, "duplicate default")
                default = branch
                continue
            tests = []
            for item in labels:
                bits = self.fit(item, scope, live, n, signed)
                tests.append(self.logic.equal(key, bits))
                # Count only values that really are possible extensions of
                # the selector, including sign extension to wide labels.
                pattern = bits[:original]
                if as_int(pattern) is not None and resize(pattern, n, signed) == bits:
                    covered.add(pattern)
            arms.append((self.bit("OR", *tests), branch))
        if default is None and len(covered) == 1 << original:
            _, default = arms.pop()
        return arms, default or ()

    def stmts(self, scope, body, clocked, frame):
        self._process(scope, body, clocked, frame, object())

    def _process(self, scope, body, clocked, frame, process):
        for stmt in body:
            live = {} if clocked else frame
            if stmt.kind == "for":
                for sub, _ in self.iterations(stmt.start, stmt.expr, stmt.step, scope):
                    self._process(sub, stmt.body, clocked, frame, process)
                continue
            if stmt.kind in ("=", "<="):
                if clocked != (stmt.kind == "<="):
                    hdl.error(stmt, "expected nonblocking writes only on positive edges")
                bank = _bank(stmt.lhs, scope)
                if bank is None:
                    self.assign(stmt, scope, frame, clocked)
                else:
                    if not clocked or bank.writer not in (None, process):
                        hdl.error(stmt, "expected one positive-edge writer per memory")
                    bank.writer = process
                    n = bank.inst.width
                    data = self.read(stmt.rhs, scope, live, n).wide(n)
                    bank.writes.append(self._access(bank, stmt.lhs, scope, live, data))
                continue
            if stmt.kind == "if":
                test = self.truth(stmt.expr, scope, live)
                if abs(test) == ONE:
                    sub = stmt.body if test == ONE else stmt.other
                    self._process(scope, sub, clocked, frame, process)
                    continue
                arms, default = [(test, stmt.body)], stmt.other
            elif stmt.kind == "case":
                if not clocked and self.images is not None and self._case_image(stmt, scope, frame):
                    continue
                arms, default = self._cases(stmt, scope, live)
            else:
                hdl.error(stmt, f"unsupported procedure {stmt.kind}")
            remaining = ONE
            branches = []
            for test, statements in [*arms, (ONE, default)]:
                local = frame.copy()
                with self.enabled(self.bit("AND", remaining, test)):
                    self._process(scope, statements, clocked, local, process)
                branches.append((test, local))
                remaining = self.bit("AND", remaining, -test)
            for k in dict.fromkeys(k for _, local in branches for k in local):
                value = branches[-1][1].get(k, self.ref(k))
                for test, local in reversed(branches[:-1]):
                    value = self.logic.mux(test, local.get(k, self.ref(k)), value)
                frame[k] = value

    def _prove(self, bad, expr, check):
        """Resolve aliases first and check guards for *all* old Q and input bits."""
        if bad not in self.results:
            from ..verify.redproof import guards

            trial = copy(self)
            trial.clocks = set()
            trial.inputs = {**self.inputs, **self.virtual}
            trial.inputs.update((k, self.ref(k)) for k in self.pending)
            trial.outputs = {"$violation": bad}
            trial.pending = {}
            trial.limits = []
            g = trial.link()
            (result,) = guards(g.nodes, [g.outputs["$violation"]])
            if result not in ("sat", "unsat"):
                hdl.error(expr, f"inconclusive memory proof for {check}")
            self.results[bad] = result
        if self.results[bad] == "sat":
            return False
        self.proofs.append(dict(check=check, result="unsat", expr=expr.op))
        return True

    def _drive_read(self, keys, word, symbol):
        self.drive(symbol, dict(zip(keys, word, strict=True)))

    def _address(self, accesses, *, trial=False, literals=True):
        active = [a for a in accesses if a.guard != ZERO]
        bus = self._choose_address(active, literals)
        conflicts = [
            self.bit("AND", a.guard, -self.logic.equal(a.address, bus))
            for a in active
            if a.address != bus
        ]
        if conflicts and not self._prove(
            self.bit("OR", *conflicts), active[0].expr, "simultaneous SRAM addresses differ"
        ):
            if trial:
                return None
            raise ValueError("too many simultaneous memory addresses")
        return bus

    def _allocate(self, bank, selectors, dual, two):
        if not bank.reads or not any(
            event.guard != ZERO and as_int(event.address) is None for event in bank.writes
        ):
            raise ValueError("an inferred SRAM needs a read and an indexed write")
        self._check_rows(bank)
        first = self._address([*bank.reads, *bank.writes], trial=dual)
        if first is not None:
            kind, write = "sram", first
        else:
            write = self._address(bank.writes)
            first = self._address(bank.reads, trial=two)
            kind = "sram_1r1w" if first is not None else "sram_2r1w"
        inst = bank.inst
        spec = _spec(kind, inst.depth, inst.width)
        bank.inst = native_macro._instance(arrays.InferredSRAM, inst.path, spec)
        bank.outputs = self.boundary(bank.inst)
        if kind == "sram_2r1w":
            first, second = self._read_pair(bank.inst, bank, selectors)
            reads = first + second
        else:
            reads = () if kind == "sram" else first
            for operand in bank.operands.values():
                self._decoder(selectors, inst.depth, first, operand.uses, operand.word)
                self._drive_read(operand.keys, bank.outputs, bank.inst)
        enable = self.bit("OR", *(w.guard for w in bank.writes))
        if enable == ZERO:
            raise ValueError("no active memory writer")
        data = bank.writes[0].data
        for event in bank.writes[1:]:
            data = self.logic.choose(event.guard, event.data, data)
        pins = (enable, *write, *data, *reads)
        self.outputs.update(zip(bank.inst.inputs.values(), pins, strict=True))

    def cut(self, *, allow_feedback, allow_dual, allow_two_reads):
        if not self.macros and not self.banks:
            raise ValueError("no memory candidates")
        for bad, expr, check in self.bounds:
            if not self._prove(bad, expr, check):
                hdl.error(expr, check + " out of bounds")
        selectors = {}
        for bank in self.banks.values():
            self._allocate(bank, selectors, allow_dual, allow_dual and allow_two_reads)
        if selectors:
            for bindings in (self.drv, self.pending):
                for key, value in bindings.items():
                    bindings[key] = self.logic.collapse(value, selectors)
        design = self.finish(allow_registers=True)
        design.graph.guard_proofs.extend(self.proofs)
        if not design.clock or not design.outputs:
            raise ValueError("a mixed assembly requires a clock and visible outputs")
        unused = set(design.graph.unused_inputs)
        if any(
            pin in unused for m in design.instances if m.kind != "rom" for pin in m.outputs.values()
        ):
            raise ValueError("unobserved array data lane")
        if len(set(design.state_bits)) != len(design.state_bits):
            raise ValueError("ambiguous state names")
        if not allow_feedback:
            arrays._check_placement(design)
        return design

    def state_tables(self, design):
        """Keep an ordinary next-state case in logic even through wire aliases."""
        graph = design.graph
        transitions = {graph.inputs[q]: graph.outputs[d] for q, d in design.registers.values()}

        def leaves(roots):
            result, seen, pending = set(), set(), list(roots)
            while pending:
                node = abs(pending.pop())
                if node in seen:
                    continue
                seen.add(node)
                op, args = graph.nodes[node]
                if op == "IN":
                    result.add(node)
                elif op != "TRUE":
                    pending.extend(args)
            return result

        controls = set()
        for inst in design.instances:
            if inst.path not in self.case_paths:
                continue
            address = leaves(graph.outputs[k] for k in inst.addr)
            updates = leaves(transitions[x] for x in address if x in transitions)
            if any(graph.inputs[k] in updates for k in inst.outputs.values()):
                controls.add(self.case_paths[inst.path])
        return controls


def infer(
    files,
    top,
    *,
    parameters,
    include_dirs,
    defines,
    allow_feedback,
    allow_dual,
    allow_two_reads,
    allow_rom,
):
    if not isinstance(top, str) or not boundary._MODULE.fullmatch(top):
        return None
    skip_cases = set()
    try:
        modules, values = native_macro.sources(files, top, parameters, include_dirs, defines)
        while True:
            data = _Infer(modules, top, allow_rom, skip_cases)
            data.module(modules[top], values, "")
            result = data.cut(
                allow_feedback=allow_feedback,
                allow_dual=allow_dual,
                allow_two_reads=allow_two_reads,
            )
            controls = data.state_tables(result) - skip_cases
            if not controls:
                return result
            # Re-elaborate before retrying. Restored control logic may prove
            # some ports mutually exclusive and allow a smaller memory.
            skip_cases.update(controls)
    except (ValueError, OverflowError):
        return None
