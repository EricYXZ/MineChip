"""Find shared, signed write enables and bind independently extracted word tiles."""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from random import Random

from . import cluster_logic, storage_cut

# A strip occupies one row of eight adjacent slots. Wider logical enables
# may drive several independent strips. The physical source count is the
# number of strips, never the number of logical enables.
WIDTH = 8
_SAMPLES = 1024
_MASK = (1 << _SAMPLES) - 1


def pitch(c):
    """Physical X separation of neighboring state slots, including the Q shaft."""
    return getattr(c, "register_pitch", 8)


def clock_offset(c):
    """Location of the independent negative-phase tap, measured from a slot."""
    return 3 if pitch(c) == 6 else 1


def data_offset(c, name):
    """A direct DFFE rises beside its slave instead of traversing an unused master."""
    if pitch(c) == 6:
        return 4 if name in getattr(c, "write_enable", {}) else 2
    return 0


def control_offset(c):
    return clock_offset(c) + 3


def _activity(c):
    """Exercise the mapped AND/NAND DAG on arbitrary-state Boolean assignments.

    Each independent source gets a reproducible, balanced bit stream. These
    vectors rank candidates only, and are never used as proof assumptions.
    """
    rng = Random(276)
    half = _SAMPLES // 2
    values = {}
    for v in c.sources:
        sample = rng.getrandbits(half)
        values[v] = sample | ((sample ^ ((1 << half) - 1)) << half)
    for v, bit in c.ties.items():
        values[v] = _MASK if bit else 0
    for n, gate in c.gates.items():
        value = _MASK
        for pin in gate.args:
            value &= values[pin]
        values[n] = value ^ (_MASK if gate.inv else 0)
    return values


def _cost(signature):
    """Conservatively charge all shared activity against the observed baseline.

    Phase 1's eight-bit workload has 25% writes and 25% WE transitions,
    with 4,166.5 vs 1,846.0 neighbor calls per cycle (two-bit vs shared).
    Charge a linear increase above that combined activity, with no credit for
    extrapolating below it. Keep a 5% margin on the preliminary comparison.
    """
    writes = signature.bit_count() / _SAMPLES
    flips = ((signature ^ (signature >> 1)) & (_MASK >> 1)).bit_count() / (_SAMPLES - 1)
    # A permanently asserted write line has no lock savings, even if the
    # enable itself never toggles. Bound duty and aggregate stress separately.
    predicted = 1846.0 * max(1.0, writes / 0.25, (writes + flips) / 0.5)
    return dict(
        write_fraction=writes, transition_fraction=flips,
        estimated_calls=round(predicted, 3), accepted=predicted < 4166.5 * 0.95,
    )


def anchors(c):
    """Map the center-left register of each strip to its one physical WE lead."""
    strips = getattr(c, "word_strips", None)
    if strips is None:
        return getattr(c, "write_enable", {})
    return {names[WIDTH // 2 - 1]: tap for tap, names in strips.items()}


def report(c):
    """Distinguish equivalent logical controls from physical one-shots."""
    groups = getattr(c, "write_groups", {})
    strips = getattr(c, "word_strips", {})
    return dict(
        bits=sum(map(len, groups.values())), shared_enables=len(groups),
        register_pitch=pitch(c),
        widths=[len(group) for group in groups.values()],
        pulse_sources=len(strips), strip_widths=[len(strip) for strip in strips.values()],
        activity_estimates=getattr(c, "word_costs", []),
    )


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
    groups = defaultdict(list)
    protected = set(getattr(g, "program_rom", {}).get("address", ()))
    protected.update(getattr(g, "fixed_registers", ()))
    for name, q in g.state_bits.items():
        if name in protected:
            continue
        arms = {(e, d) for e, d, hold in storage_cut._mux(g, g.next_bits[name]) if hold == q}
        if len(arms) != 1:
            continue
        (enable, data), = arms
        groups[enable].append((name, data))
    cut = copy(g)
    cut.outputs, cut.next_bits = g.outputs.copy(), g.next_bits.copy()
    ports = {}
    for enable, candidates in groups.items():
        count = len(candidates) // WIDTH * WIDTH
        if not count:
            continue
        port = f"$write[{len(ports)}]"
        while port in cut.outputs or port in g.inputs or port in g.state_bits:
            port = "$" + port
        cut.outputs[port] = enable
        for name, data in candidates[:count]:
            ports[name] = port
            cut.next_bits[name] = data
    return (cut if ports else g), ports


def apply(c, ports=None):
    """Select complete, profitable WE groups and preserve every rejected hold."""
    from .fabric import Gate

    if not c.next or hasattr(c, "write_enable"):
        return c
    ports = ports or {}
    sources = {port: c.outputs.pop(port) for port in dict.fromkeys(ports.values())}
    protected = set((getattr(c, "program", None) or {}).get("address", ()))
    if cut := getattr(c, "partition", None):
        protected.update(getattr(cut.main, "fixed_registers", ()))
    cuts = {k: m for k, m in landings(c).items() if k not in ports and k not in protected}
    c.write_enable = {}
    c.write_groups = {}
    c.word_strips = {}
    c.word_costs = []
    if not cuts and not ports:
        return c
    values = _activity(c)
    fresh = max([*c.sources, *c.gates], default=1) + 1
    constants = {v: k for k, v in c.ties.items()}

    def gate(*pins, inv=False):
        nonlocal fresh
        index = fresh
        fresh += 1
        c.gates[index] = Gate(pins, inv)
        return index

    candidates = defaultdict(list)
    for name in c.state:
        if name in ports:
            candidates[sources[ports[name]], False].append(name)
        elif name in cuts:
            match = cuts[name]
            candidates[match.enable, match.active_low].append(name)

    for (source, invert), names in candidates.items():
        cost = _cost(values[source] ^ (_MASK if invert else 0))
        eligible = [name for name in names if name not in protected]
        count = len(eligible) // WIDTH * WIDTH if cost["accepted"] else 0
        c.word_costs.append({
            **cost, "accepted": bool(count), "candidates": len(names), "selected": count,
            "reason": "selected" if count else (
                "incomplete" if len(eligible) < WIDTH else "activity"
            ),
        })
        selected = eligible[:count]
        # Projected data no longer has its original hold cone. Restore the
        # full mux for every rejected bit rather than clocking DIN on a hold.
        rejected = [name for name in names if name in ports and name not in selected]
        if not selected and not rejected:
            continue
        enable = gate(source, inv=True) if invert else source
        if rejected:
            inactive = gate(enable, inv=True)
            for name in rejected:
                write = gate(enable, c.next[name], inv=True)
                keep = gate(inactive, c.state[name], inv=True)
                c.next[name] = gate(write, keep, inv=True)
        for start in range(0, count, WIDTH):
            strip = tuple(selected[start:start + WIDTH])
            tap = gate(enable)
            c.word_strips[tap] = strip
            c.write_groups.setdefault(enable, []).extend(strip)
            for name in strip:
                if name in cuts:
                    match = cuts[name]
                    if match.data is None:
                        value = int(match.invert)
                        if value not in constants:
                            constants[value] = fresh
                            c.ties[fresh] = value
                            fresh += 1
                        c.next[name] = gate(constants[value])
                    else:
                        c.next[name] = gate(match.data, inv=match.invert)
                c.write_enable[name] = tap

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
