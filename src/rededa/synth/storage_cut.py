"""Separate synchronous arrays from a native, signed, arbitrary-state RTL DAG.

No port name, program byte or reachable-state assumption is used. A candidate
needs one complete read reduction, a private hold mux at every D, and identical
signed address cubes across all bits. A masked read/modify/write arm may become
a local strobe only where its read and write addresses coincide by construction.
The cut is a mapping proposal. RedProof still sees the original board and the
unlabelled, fully reconnected physical graph, including every old memory bit.
"""

from __future__ import annotations

from collections import defaultdict
from copy import copy
from dataclasses import dataclass
import re

from .. import rtl
from ..pnr import program_bus
from . import compact_logic


class Unsupported(ValueError):
    """Not a single-port gated array eligible for this technology."""


def _check(test):
    if not test:
        raise Unsupported("incomplete or inconsistent 1R1W boundary")


def _or(g, literal, width=None):
    op, args = g.nodes[abs(literal)]
    _check(literal > 0 and op == "OR" and (width is None or len(args) == width))
    return args


def _mux(g, v):
    """Yield (selector, true, false) in both polarities, including inverted outputs."""
    try:
        a, b = _or(g, abs(v), 2)
        left, right = _or(g, -a, 2), _or(g, -b, 2)
    except Unsupported:
        return
    sign = 1 if v > 0 else -1
    for enable, data in (left, left[::-1]):
        if -enable in right:
            other = right[1 - right.index(-enable)]
            yield -enable, -sign * data, -sign * other
            yield enable, -sign * other, -sign * data


def _address(g, codes):
    """Recover the same signed literal for a bit from *all* row codes."""
    bits = max(codes).bit_length()
    patterns = {row: set(_or(g, -code, bits)) for row, code in codes.items()}
    first = min(patterns)
    out = []
    for i in range(bits):
        matches = [
            l
            for pin in patterns[first]
            for l in [(-pin if first >> i & 1 else pin)]
            if all((-l if row >> i & 1 else l) in pat for row, pat in patterns.items())
        ]
        _check(len(matches) == 1)
        out.extend(matches)
    _check(len(set(map(abs, out))) == bits)
    return tuple(out)


def _reads(g, cells):
    """Match one read reduction per bit. Identical fanouts collapse in the DAG."""
    count, width = len(cells), len(next(iter(cells.values())))
    by_q = {
        g.state_bits[name]: (row, bit) for row, bits in cells.items() for bit, name in bits.items()
    }
    reads, address = {}, None
    for n, (op, fan) in g.nodes.items():
        if op != "OR" or len(fan) != count:
            continue
        try:
            codes, index = {}, None
            for term in fan:
                a, b = _or(g, -term, 2)
                if -a not in by_q:
                    a, b = b, a
                _check(-a in by_q)
                row, bit = by_q[-a]
                _check(index in (None, bit) and row not in codes)
                index = bit
                codes[row] = -b
            addr = _address(g, codes)
        except Unsupported:
            continue
        _check(index not in reads and address in (None, addr))
        reads[index], address = n, addr
    _check(set(reads) == set(range(width)))
    return address, tuple(reads[i] for i in range(width))


def _writes(g, cells):
    enables, data = {}, {}
    for row, bits in cells.items():
        for bit, name in bits.items():
            arms = [
                (sel, high)
                for sel, high, low in _mux(g, g.next_bits[name])
                if low == g.state_bits[name]
            ]
            _check(len(arms) == 1)
            sel, high = arms[0]
            _check(enables.setdefault(row, sel) == sel and data.setdefault(bit, high) == high)
    parts = {row: set(_or(g, -en, 2)) for row, en in enables.items()}
    common = set.intersection(*parts.values())
    _check(len(common) == 1)
    enable = -next(iter(common))
    addr = _address(g, {row: -next(iter(pins - common)) for row, pins in parts.items()})
    return addr, enable, tuple(data[i] for i in range(len(data)))


def _unmerge(g, raddr, waddr, enable, din, dout):
    """Factor a whole-word override and contiguous equal-sized byte enables.

    If override=0, waddr=raddr at every bit. Thus a low mask feeds precisely
    the *old* selected Q back to itself. If override=1 the full word wins.
    A different write-address mux, or a crossed read bit, defeats the rewrite.
    """
    gates, data = [], []
    for d, q in zip(din, dout, strict=True):
        choices = [
            (override, ext, mask, value)
            for override, ext, merged in _mux(g, d)
            for mask, value, hold in _mux(g, merged)
            if hold == q
            and all(
                any(s == override and lo == a for s, _, lo in _mux(g, b))
                for a, b in zip(raddr, waddr, strict=True)
            )
        ]
        if len(choices) != 1:
            return (enable,), din
        override, ext, mask, value = choices[0]
        gates.append(g.make("AND", enable, g.make("OR", override, mask)))
        data.append(g.make("OR", g.make("AND", override, ext), g.make("AND", -override, value)))
    strobes = tuple(dict.fromkeys(gates))
    group = len(gates) // len(strobes)
    if (
        len(strobes) & (len(strobes) - 1)
        or group < 2
        or gates != [s for s in strobes for _ in range(group)]
    ):
        return (enable,), din
    return strobes, tuple(data)


@dataclass(frozen=True)
class Bank:
    name: str
    rows: tuple[int, ...]
    width: int
    cells: tuple[tuple[str, ...], ...]
    raddr: tuple[int, ...]
    waddr: tuple[int, ...]
    we: tuple[int, ...]
    din: tuple[int, ...]
    dout: tuple[int, ...]

    def pin(self, port):
        return f"$bank.{self.name}.{port}"

    def inputs(self):
        return {
            self.pin(f"{port}[{i}]" if len(bus) > 1 else port): value
            for port in ("raddr", "waddr", "we", "din")
            for bus in (getattr(self, port),)
            for i, value in enumerate(bus)
        }

    def outputs(self):
        return {self.pin(f"dout[{i}]"): q for i, q in enumerate(self.dout)}


def arrays(g):
    groups = defaultdict(lambda: defaultdict(dict))
    for name in g.state_bits:
        match = re.fullmatch(r"(.+)\[(\d+)\]\[(\d+)\]", name)
        if match:
            groups[match[1]][int(match[2])][int(match[3])] = name
    result = []
    for name, table in groups.items():
        rows = tuple(sorted(table))
        width = len(table[rows[0]])
        if (
            not 4 <= len(rows) <= 32
            or not 2 <= width <= 32
            or width & (width - 1)
            or max(rows) > 31
            or any(set(v) != set(range(width)) for v in table.values())
        ):
            continue
        cells = tuple(tuple(table[r][i] for i in range(width)) for r in rows)
        if any(getattr(g, "initial_state", {}).get(k) for row in cells for k in row):
            continue
        try:
            raddr, dout = _reads(g, table)
            waddr, enable, data = _writes(g, table)
            we, din = _unmerge(g, raddr, waddr, enable, data, dout)
        except Unsupported:
            continue
        result.append(Bank(name, rows, width, cells, raddr, waddr, we, din, dout))
    return tuple(result)


def _slice(g, outputs, ds, states, substitutions, *, all_inputs):
    """Rehash a closed combinational slice. Reject any leaked storage leaf."""
    work = rtl.Graph()
    roots = [*outputs.values(), *ds.values()]
    pending = list(map(abs, roots))
    live = set()
    while pending:
        n = pending.pop()
        if n in live:
            continue
        live.add(n)
        op, args = g.nodes[n]
        if n not in substitutions and op in ("OR", "XOR"):
            pending.extend(map(abs, args))
    table = {1: 1}
    inputs = {k: v for k, v in g.inputs.items() if all_inputs or v in live}
    if not ds:
        inputs.update((k, v) for k, v in states.items() if v in live)
    for k, v in inputs.items():
        work.inputs[k] = table[v] = work.make("IN", k)
    for v, k in substitutions.items():
        if v in live:
            _check(k not in work.inputs)
            work.inputs[k] = table[v] = work.make("IN", k)
    if ds:
        work.clock = g.clock
        for k, v in states.items():
            work.state_bits[k] = table[v] = work.make("IN", k)

    def remap(v):
        return table[abs(v)] if v > 0 else -table[-v]

    for n in sorted(live - table.keys()):
        op, args = g.nodes[n]
        _check(op in ("OR", "XOR"))
        table[n] = work.make(op, *map(remap, args))
    work.outputs = {k: remap(v) for k, v in outputs.items()}
    work.next_bits = {k: remap(v) for k, v in ds.items()}
    work.net_names = {k: remap(v) for k, v in g.net_names.items() if abs(v) in table}
    work.initial_state = {
        k: v for k, v in getattr(g, "initial_state", {}).items() if k in work.state_bits
    }
    return work


@dataclass
class Partition:
    banks: tuple[Bank, ...]
    main: rtl.Graph
    ingress: rtl.Graph
    state_order: tuple[str, ...]
    toggles: tuple[str, ...] = ()


def sense(name):
    return "$toggle." + name + ".q"


def enable(name):
    return "$toggle." + name + ".enable"


def _toggles(g, removed):
    """D = !Q & run has the exact T excitation Q | run, also during reset."""
    exclude = set(getattr(g, "program_rom", {}).get("address", ()))
    for name, q in g.state_bits.items():
        if (
            q in g.outputs.values()
            or name in exclude
            or name in removed
            or getattr(g, "initial_state", {}).get(name)
        ):
            continue
        d = g.next_bits[name]
        op, args = g.nodes[abs(d)]
        if d >= 0 or op != "OR" or len(args) != 2 or q not in args:
            continue
        run = -args[1 - args.index(q)]
        yield name, g.make("OR", q, run)


def _toggle_group(g, removed, banks, limit, *, direct_holds=True):
    """Lift a contiguous set of gated increments using only signed DAG evidence.

    If D = run & (Q xor carry), then T = (run & carry) | (!run & Q).
    Requiring a shared gate and only lower toggle bits as carry inputs keeps
    all new physical ports on the write deck. No CPU or bus naming convention
    participates in the match.
    """
    program = getattr(g, "program_rom", {})
    available = {pin for key, pin in g.inputs.items() if key not in program.get("data", ())}
    eligible = {k for b in banks for k in b.inputs().values()}
    todo = list(map(abs, eligible))
    used = set()
    while todo:
        node = todo.pop()
        if node in used:
            continue
        used.add(node)
        op, args = g.nodes[node]
        if op not in ("IN", "TRUE"):
            todo.extend(map(abs, args))

    def depends_only_on(root, leaves):
        pending = [abs(root)]
        seen = set()
        while pending:
            node = pending.pop()
            if node in leaves or node in seen or node == 1:
                continue
            seen.add(node)
            op, children = g.nodes[node]
            if op not in ("OR", "XOR"):
                return False
            pending.extend(map(abs, children))
        return True

    best = {}
    for first, excite in _toggles(g, removed):
        q0 = g.state_bits[first]
        d0 = g.next_bits[first]
        args = g.nodes[-d0][1]
        run = -args[1 - args.index(q0)]
        if q0 not in used or not depends_only_on(run, available):
            continue
        chosen = {first: excite}
        previous = {q0}
        for name, q in g.state_bits.items():
            if len(chosen) >= limit:
                break
            if (
                name in removed
                or q in previous
                or q not in used
                or q in g.outputs.values()
                or name in getattr(g, "program_rom", {}).get("address", ())
                or getattr(g, "initial_state", {}).get(name)
            ):
                continue
            d = g.next_bits[name]
            op, pins = g.nodes[abs(d)]
            if d >= 0 or op != "OR" or len(pins) != 2 or -run not in pins:
                continue
            x = -pins[1 - pins.index(-run)]
            op, pair = g.nodes[abs(x)]
            if x < 0 or op != "XOR" or q not in pair:
                continue
            carry = pair[1 - pair.index(q)]
            if not depends_only_on(carry, previous):
                continue
            chosen[name] = g.make("OR", g.make("AND", run, carry), g.make("AND", -run, q))
            previous.add(q)
        if len(chosen) > len(best):
            best = chosen
        if len(best) == limit:
            break
    if len(best) >= limit or not direct_holds:
        return best
    # A shared write enable with D = enable ? data : Q has the exact
    # copper excitation enable & (data xor Q). Only charge already
    # available write-deck sources. Never create a new array read port.
    accessible = available | {q for k, q in g.state_bits.items() if q in used and k not in removed}
    groups = defaultdict(dict)
    visible = set(map(abs, g.outputs.values()))
    for name, q in g.state_bits.items():
        if (
            q not in used
            or name in removed
            or q in visible
            or name in program.get("address", ())
            or getattr(g, "initial_state", {}).get(name)
        ):
            continue
        arms = [(sel, data) for sel, data, hold in _mux(g, g.next_bits[name]) if hold == q]
        if len(arms) != 1:
            continue
        sel, data = arms[0]
        if not (depends_only_on(sel, accessible) and depends_only_on(data, accessible)):
            continue
        toggle = g.make("AND", sel, g.make("XOR", data, q))
        if toggle not in groups[sel].values() and abs(toggle) != 1:
            groups[sel][name] = toggle
    for group in groups.values():
        if len(group) > len(best):
            best = dict(list(group.items())[:limit])
    return best


def toggle_capacity(banks):
    """Maximum positive-phase taps between the bank trunk and compute Q.

    The active bank plan fixes the lowest clock socket. Every independent
    toggle requires another four-block rise, leaving one clear inverter
    pair above its highest device. Actual X/Z reservations are checked by
    the floorplanner against the routed ingress contacts.
    """
    from ..pnr import near_bank

    low = min(
        near_bank.plan(b.rows, b.width, len(b.we), q_y=-16).inputs["clk"][1]
        for b in banks
    )
    cell = near_bank.make_toggle()
    headroom = cell.high[1] - cell.base
    first = low + 10
    return max(0, 1 + (-4 - headroom - first) // 4)


def split(original, *, toggles=True, toggle_count=1):
    g = copy(original)
    g.nodes, g.cache = original.nodes.copy(), original.cache.copy()
    banks = arrays(g)
    _check(banks)
    removed = {k for bank in banks for row in bank.cells for k in row}
    if toggle_count is not None and (type(toggle_count) is not int or toggle_count < 1):
        raise ValueError("expected a positive number of isolated copper ports")
    selected = {}
    if toggles:
        capacity = toggle_capacity(banks)
        limit = min(capacity, toggle_count) if toggle_count is not None else capacity
        if toggle_count == 1:
            selected = dict(list(_toggles(g, removed))[:1])
        elif limit:
            # A close-by DFFE uses DIN directly. Only an actual toggle
            # excitation warrants the additional copper read/copy shaft.
            selected = _toggle_group(g, removed, banks, limit, direct_holds=toggle_count is not None)
            if toggle_count is not None and len(selected) <= 1:
                selected = dict(list(_toggles(g, removed))[:1])
    states = {k: v for k, v in g.state_bits.items() if k not in removed}
    compute = {k: v for k, v in states.items() if k not in selected}
    ds = {k: v for k, v in g.next_bits.items() if k in compute}
    outputs = {k: v for bank in banks for k, v in bank.inputs().items()}
    substitutions = {v: k for bank in banks for k, v in bank.outputs().items()}
    outputs.update({enable(k): v for k, v in selected.items()})
    substitutions.update({states[k]: sense(k) for k in selected})
    main = _slice(g, g.outputs, ds, compute, substitutions, all_inputs=True)
    # The distributed external face fixes its Q contacts independently of
    # the write deck. They must remain free to occupy those exact slots.
    visible = set(map(abs, main.outputs.values()))
    main.fixed_registers = tuple(k for k, q in main.state_bits.items() if q in visible)
    ingress = _slice(g, outputs, {}, states, {}, all_inputs=False)
    if program := getattr(g, "program_rom", None):
        main.program_rom = program
        _check(not set(program["data"]).intersection(ingress.inputs))
    # When an entire word is local to the write deck it no longer needs
    # the upper Q lift. Memory read ports must still have real consumers.
    _check({k for b in banks for k in b.outputs()} <= main.inputs.keys())
    _check(set(selected) <= ingress.inputs.keys())
    return Partition(banks, main, ingress, tuple(g.state_bits), tuple(selected))


class Compute(program_bus.ProgramCircuit):
    """All sockets are internal. Only real levers are visible as primary inputs."""

    @property
    def program_pins(self):
        return self.program["data"] if self.program else {}

    @property
    def sources(self):
        return [*super().sources, *self.read_pins.values()]

    def as_dict(self):
        from .fabric import Circuit

        base = super().as_dict() if self.program else Circuit.as_dict(self)
        return dict(**base, read_pins=self.read_pins)


CLUSTER_COVERS = ("compact", "factored", "arithmetic", "shared", "grouped", "native")


def independent_contacts(c):
    """Give each aliased storage contact a separate, physical exit buffer.

    A single read/write address may drive many socket pins. Sharing the
    logical cone is desirable, but one fixed landing cannot occupy several
    coordinates. Isolate all aliases, including the first, so moving a pin
    never shortens the route of an upstream consumer or another memory.
    """
    from collections import Counter

    from .fabric import Gate

    refs = Counter(c.outputs.values())
    if len(refs) == len(c.outputs):
        return c
    c = copy(c)
    c.gates = c.gates.copy()
    c.outputs = c.outputs.copy()
    index = max([*c.gates, *c.sources], default=1) + 1
    for name, v in c.outputs.items():
        if refs[v] > 1:
            c.gates[index] = Gate((v,))
            c.outputs[name] = index
            index += 1
    return c


def map_partition(partition, fanin=6, *, cover="compact", write_gating=True, register_pitch=6):
    from . import word_gate
    from .native_cells import bind

    if cover not in CLUSTER_COVERS:
        raise ValueError("unknown clustered logic cover")
    if type(register_pitch) is not int or register_pitch not in (6, 8):
        raise ValueError("unsupported register pitch")
    projected, ports = word_gate.project(partition.main) if write_gating else (partition.main, {})
    if cover != "compact":
        from . import cluster_logic

        raw = cluster_logic.cover(
            projected,
            fanin,
            share_arithmetic=cover in ("arithmetic", "shared", "grouped", "native"),
            share_addends=cover in ("shared", "grouped", "native"),
            share_groups=cover in ("grouped", "native"),
        )
    else:
        raw = compact_logic.cover(projected, fanin)
    rom = getattr(partition.main, "program_rom", None)
    c = program_bus.bind(raw, rom) if rom else raw
    core = Compute(c.inputs, c.state, c.clock, c.gates, c.outputs, c.next, c.ties)
    core.program = getattr(c, "program", None) or {}
    core.read_pins = {key: c.inputs.pop(key) for bank in partition.banks for key in bank.outputs()}
    for name in partition.toggles:
        if sense(name) in c.inputs:
            core.read_pins[sense(name)] = c.inputs.pop(sense(name))
    core.boundary_nodes = raw.boundary_nodes
    core.partition = partition
    core.cluster_cover = cover
    core.register_pitch = register_pitch
    core.ingress = bind(independent_contacts(compact_logic.cover(partition.ingress, fanin)))
    return bind(core, ports=ports, write_gating=write_gating)
