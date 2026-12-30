"""Find shared, signed write enables and bind independently extracted word tiles."""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass

from . import cluster_logic, storage_cut


@dataclass(frozen=True)
class Word:
    enable: int
    landing: int
    names: tuple[str, ...]
    data: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Landing:
    """A signed enable and data cut. A missing data pin denotes a constant."""

    enable: int
    active_low: bool
    data: int | None
    invert: bool
    absorbed: int


def _holds(q, cut, table, size):
    """Derive DFFE pins by universal, two-state cofactoring of a physical cut.

    In particular, neither a coincidental fanout pattern nor an induction
    hypothesis about reachable state can justify deleting the old-Q path.
    """
    if q not in cut:
        return
    masks = (0xA, 0xC) if len(cut) == 2 else (0xAA, 0xCC, 0xF0)
    full = (1 << (1 << len(cut))) - 1
    bits = dict(zip(cut, masks, strict=True))
    for e in cut:
        if e == q:
            continue
        data = next((n for n in cut if n not in (q, e)), None)
        for active_low in (False, True):
            enable = bits[e] ^ (full if active_low else 0)
            if (bits[q] ^ table) & (full ^ enable):
                continue
            # D = E ? !Q : Q is a conditional toggle. Synthesize its
            # inverted data arm only if no independent data pin is needed.
            for pin in ((data,) if data is not None else (None, q)):
                for inv in (False, True):
                    value = bits.get(pin, 0) ^ (full if inv else 0)
                    if (value ^ table) & enable or (pin == q and not inv):
                        continue
                    yield Landing(e, active_low, pin, inv, size)


def landings(c):
    """Find a complete, signed hold equation at every physical D endpoint."""
    from .native_cells import truth_cuts

    roots = defaultdict(list)
    for name, node in c.next.items():
        roots[node].append(name)
    choices = defaultdict(list)
    for n, cut, table, tree in truth_cuts(c, roots):
        for name in roots[n]:
            choices[name].extend(_holds(c.state[name], cut, table, len(tree)))
    demand = Counter(
        key
        for options in choices.values()
        for key in {(p.enable, p.active_low) for p in options}
    )

    def cost(p):
        return (-demand[p.enable, p.active_low], -p.absorbed, p.active_low + p.invert, p.enable)

    return {k: min(choices[k], key=cost) for k in c.state if choices[k]}


def project(g):
    """Expose shared enables before factoring can absorb the hold cones.

    The cut is private to mapping. Its temporary ports are removed before
    planning and never enter the user's proof, pin order or ROM interface.
    """
    cut = copy(g)
    cut.outputs, cut.next_bits = g.outputs.copy(), g.next_bits.copy()
    ports, controls = {}, {}
    for name, q in g.state_bits.items():
        arms = {(e, d) for e, d, hold in storage_cut._mux(g, g.next_bits[name]) if hold == q}
        if len(arms) != 1:
            continue
        (enable, data), = arms
        if enable not in controls:
            port = f"$write[{len(controls)}]"
            while port in cut.outputs or port in g.inputs or port in g.state_bits:
                port = "$" + port
            controls[enable] = port
            cut.outputs[port] = enable
        ports[name] = controls[enable]
        cut.next_bits[name] = data
    return (cut if ports else g), ports


def apply(c, ports=None):
    """Cut hold muxes into separately routable D and shared write inputs.

    Each user gets a landing buffer, even when several D pins share data.
    The upstream enable, including a required phase inverter, is shared at
    word scope. Full-circuit LVS rediscovers the condition at the side lock.
    """
    from .fabric import Gate

    if not c.next or hasattr(c, "write_enable"):
        return c
    ports = ports or {}
    sources = {port: c.outputs.pop(port) for port in dict.fromkeys(ports.values())}
    cuts = {k: match for k, match in landings(c).items() if k not in ports}
    c.write_enable = {}
    c.write_groups = {}
    if not cuts and not ports:
        return c
    fresh = max([*c.sources, *c.gates], default=1) + 1
    taps = {}
    constants = {v: k for k, v in c.ties.items()}

    def gate(pin, inv=False):
        nonlocal fresh
        index = fresh
        fresh += 1
        c.gates[index] = Gate((pin,), inv)
        return index

    for name, port in ports.items():
        # A projected D is already an independently mapped logic endpoint.
        # The scheduler isolates it if it also drives another consumer.
        source = sources[port]
        c.write_enable[name] = gate(source)
        c.write_groups.setdefault(source, []).append(name)

    for name, match in cuts.items():
        if match.data is None:
            value = int(match.invert)
            if value not in constants:
                constants[value] = fresh
                c.ties[fresh] = value
                fresh += 1
            data = gate(constants[value])
        else:
            data = gate(match.data, match.invert)
        key = match.enable, match.active_low
        if key not in taps:
            taps[key] = gate(match.enable, True) if match.active_low else match.enable
        c.next[name] = data
        c.write_enable[name] = gate(taps[key])
        c.write_groups.setdefault(taps[key], []).append(name)

    # A hold cone used by an output or another state equation remains live.
    # No re-numbering: pre-existing debug and source correspondences survive.
    live = set(c.endpoints)
    for n, g in reversed(c.gates.items()):
        if n in live:
            live.update(g.args)
    c.gates = {n: g for n, g in c.gates.items() if n in live}
    c.ties = {n: v for n, v in c.ties.items() if n in live}
    if hasattr(c, "boundary_nodes"):
        available = set(c.gates) | set(c.sources)
        c.boundary_nodes = {
            k: pins
            for k, v in c.boundary_nodes.items()
            if (pins := [p for p in v if p in available])
        }
    return c


def detect(g, plan):
    """Collect exact D = WE ? DIN : Q matches at a common physical landing."""
    holds = defaultdict(list)
    visible = set(map(abs, g.outputs.values()))
    protected = set(getattr(g, "program_rom", {}).get("address", ()))
    for name, q in g.state_bits.items():
        if q in visible or name in protected or getattr(g, "initial_state", {}).get(name):
            continue
        arms = [(s, v) for s, v, keep in storage_cut._mux(g, g.next_bits[name]) if keep == q]
        if len(arms) == 1:
            ((enable, data),) = arms
            holds[enable, plan.end(name)].append((name, data))
    for (enable, level), pins in holds.items():
        while len(pins) >= 2:
            width = min(32, 1 << (len(pins).bit_length() - 1))
            names, data = zip(*pins[:width], strict=True)
            yield Word(enable, level, names, data)
            pins = pins[width:]


def stitch(g, words, tiles):
    """Map the compute cut with explicit WE/DIN and reconnect every extracted Q.

    Only the repeated word cells have voxel-level models here. All other
    logic is covered normally. Each outgoing Q is taken from the extracted
    read port, and each incoming D from the extracted, side-locked cell.
    """
    words = tuple(words)
    cut = copy(g)
    cut.next_bits, cut.outputs = g.next_bits.copy(), g.outputs.copy()
    seen = set()
    for i, word in enumerate(words):
        if seen.intersection(word.names) or len(set(word.names)) != len(word.names):
            raise ValueError("multiple drivers on a gated word")
        if not set(word.names) <= g.state_bits.keys() or f"$we{i}" in g.outputs:
            raise ValueError("unknown state or occupied write port")
        seen.update(word.names)
        cut.outputs[f"$we{i}"] = word.enable
        cut.next_bits.update(zip(word.names, word.data, strict=True))
    c = cluster_logic.cover(cut, share_arithmetic=True, share_addends=True, share_groups=True)
    physical = cluster_logic._physical(c, 6)
    nodes, state = physical["nodes"], physical["state"]
    compute = list(nodes)
    readbacks = {}
    for i, word in enumerate(words):
        tile = tiles[len(word.names)]
        pins = {tile["inputs"]["we"]: physical["outputs"].pop(f"$we{i}")}
        for j, name in enumerate(word.names):
            pins[tile["inputs"][f"din[{j}]"]] = physical["next"][name]
            pins[tile["state"][f"word[{j}]"]] = state[name]
        for node, (op, args) in tile["nodes"].items():
            if node not in pins:
                pins[node] = len(nodes) + 1
                nodes[pins[node]] = (op, [pins[a] for a in args])
        for j, name in enumerate(word.names):
            readbacks[state[name]] = pins[tile["outputs"][f"dout[{j}]"]]
            physical["next"][name] = pins[tile["next"][f"word[{j}]"]]
    for node in compute:
        op, args = nodes[node]
        nodes[node] = (op, [readbacks.get(v, v) for v in args])
    for key in ("outputs", "next"):
        physical[key] = {k: readbacks.get(v, v) for k, v in physical[key].items()}
    return physical, len(c.gates)
