"""Select the native or Slang array inference implementation on demand."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from graphlib import TopologicalSorter

from .. import macro_rtl, memrtl
from .logic import ONE, ZERO, Logic, as_int, const, resize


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


class _Allocation:
    """Port selection over guarded words, shared by both source frontends."""

    def _check_rows(self, bank):
        if not any(
            a.guard != ZERO and as_int(a.address) is None for a in (*bank.reads, *bank.writes)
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
            if not choices:
                raise ValueError("no dynamic memory address")
            address = choices[0][1]
            for guard, candidate in choices[1:]:
                if candidate != address:
                    address = self.logic.choose(guard, candidate, address)
        return address

    def _decoder(self, selectors, depth, address, reads, outputs):
        if len(reads) < depth:
            return
        aw = len(address)
        decoded = frozenset(self.logic.equal(address, const(row, aw)) for row in range(depth))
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
                    other == address or self.raw.make("AND", r.guard, read.guard) == ZERO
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
                self._drive_read(operand.keys, ports[0], symbol)
                continue
            address = self._address(operand.uses, literals=True)
            self._decoder(selectors, bank.inst.depth, address, operand.uses, operand.word)
            active.append((_Access(operand.uses[0].expr, guard, address), operand))
        groups = self._static_pair(active)
        if groups:
            addresses = []
            for group, word in zip(groups, ports, strict=True):
                addresses.append(self._address([r for r, _, _ in group], literals=True))
                for _, operand, _ in group:
                    self._drive_read(operand.keys, word, symbol)
            return addresses
        first = self._choose_address([r for r, _ in active], literals=True)
        remaining = []
        for read, operand in active:
            same = self.logic.equal(read.address, first)
            guard = self.raw.make("AND", read.guard, -same)
            remaining.append(_Access(read.expr, guard, read.address))
            self._drive_read(operand.keys, self.logic.choose(same, *ports), symbol)
        second = self._address(remaining, literals=True)
        return first, second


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
    frontend="native",
) -> macro_rtl.SplitDesign | None:
    """Partition behavioral SRAMs and single-clock peripheral logic, or decline.

    No replacement RTL is emitted. Native recognition returns None if no safe
    cut exists and never switches to Slang. An elaboration error, unsupported access or
    inconclusive guard proof cannot produce an inferred hard macro. Set
    allow_feedback only for a backend able to return read data to WE/DIN.
    With allow_dual, a proven read/write address conflict can use independent
    ports. Also set allow_two_reads to permit a second read port on the
    same physical Qs. Simultaneous writes to different rows, a third active
    read row and combinational read-address loops are never permitted.
    Set allow_rom for aligned packed constant-table reads inside a
    synchronous design. The ROM has no clock or architectural state.
    """
    if frontend == "native":
        from .native_macro import infer as partition
    elif frontend == "slang":
        from .slang_arrayinfer import split as partition
    else:
        raise ValueError(f"unknown array frontend {frontend!r}")
    return partition(
        files,
        top,
        parameters=parameters,
        include_dirs=include_dirs,
        defines=defines,
        allow_feedback=allow_feedback,
        allow_dual=allow_dual,
        allow_two_reads=allow_two_reads,
        allow_rom=allow_rom,
    )


def __getattr__(name):
    if name not in (
        "A",
        "sl",
        "frontend",
        "rominfer",
        "Spec",
        "_SharedAddress",
        "_SeparatePorts",
        "_CONFLICT",
        "_target",
        "_candidates",
        "_instance",
        "_Infer",
    ):
        raise AttributeError(name)
    from .. import slang_arrayinfer

    return getattr(slang_arrayinfer, name)
