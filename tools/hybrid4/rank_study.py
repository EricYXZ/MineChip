"""Pre-route study of independent, phase-compatible capture shelves.

The study never changes an RTL node, register count, address identity, memory
mask, state cut or clock aperture. It changes only the allowed physical heights
of D landings. A trial still has to pass the ordinary router and all electrical
checks. Lower-bound reports alone are ineligible for an admission.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from math import ceil

from rededa.pnr import clustered, weave3
from rededa.pnr.schedule import spread
from rededa.synth.fabric import Plan


@dataclass(frozen=True)
class Group:
    """A physical enable strip or one single capture, with its real last input."""
    keys: tuple
    earliest: int
    anchored: int
    address: bool


def bundles(c, earliest):
    """Recover inseparable capture groups without looking at any label spelling."""
    strips = getattr(c, "word_strips", {})
    ports = getattr(c, "write_enable", {})
    roots = {k: k for k in c.state}

    def root(k):
        while roots[k] != k:
            roots[k] = roots[roots[k]]
            k = roots[k]
        return k

    def together(keys):
        if not keys:
            return
        anchor = root(keys[0])
        for k in keys[1:]:
            roots[root(k)] = anchor

    for strip in strips.values():
        together(strip)
    enables = defaultdict(list)
    for k, n in ports.items():
        enables[n].append(k)
    for group in enables.values():
        together(group)
    port = tuple((getattr(c, "program", None) or {}).get("address", ()))
    together(port)
    address = set(port)
    locked = set(c.ingress.inputs) | address
    locked.update(getattr(c.partition.main, "fixed_registers", ()))
    users = defaultdict(list)
    for k in c.state:
        users[root(k)].append(k)
    result = []
    for group in users.values():
        need = max(max(earliest[c.next[k]], earliest[ports.get(k, c.next[k])]) for k in group)
        result.append(Group(tuple(group), max(4, need + need % 2), len(locked.intersection(group)),
                            bool(address.intersection(group))))
    return tuple(result)


def candidates(groups, floor, *, max_extra=4, separation=6, top_only=False):
    """Enumerate even banks including any real upper output-only logic.

    The physical space above a capture is max(28, 4 * rank separation).
    One landing supplies all bits of an inseparable group. There is no
    artificial deadline, activity oracle or source-dependent weight.
    """
    if not groups or max_extra < 0 or separation < 4 or separation % 2:
        raise ValueError("invalid capture search")
    low = max(4, floor + floor % 2, max(g.earliest for g in groups))
    total = sum(len(g.keys) for g in groups)
    count = Counter()
    demand = Counter()
    for g in groups:
        count[g.earliest] += len(g.keys)
        demand[g.earliest] += g.anchored + len(g.keys) * int(g.address)
    for top in range(low, low + max_extra + 1, 2):
        for n in range(1 if top_only else 5):
            for earlier in combinations(range(4, top - separation + 1, 2), n):
                ages = (*earlier, top)
                if any(b - a < separation for a, b in zip(ages, ages[1:])):
                    continue
                placements = {d: next(x for x in ages if d <= x) for d in count}
                if top not in placements.values():
                    # Preserve one real upper clock tier even for a design
                    # whose last output-only cone dominates the D depths.
                    placements[max(count)] = top
                choices = set(placements.values())
                if choices != set(ages):
                    continue
                z = 4 * (ages[0] + 2)
                h = {ages[0]: z}
                for a, b in zip(ages, ages[1:]):
                    z += max(28, 4 * (b - a))
                    h[b] = z
                terminals = Counter()
                travel = 0
                for d, rank in placements.items():
                    terminals[rank] += count[d]
                    travel += (count[d] + 2 * demand[d]) * h[rank]
                # A landing carries its own H-tree and lock fanout. Penalize
                # a single, very full tier even if it has the smallest depth.
                density = sum(v*v for v in terminals.values()) / total
                cost = travel + total * (z * .14 + 2.5 * len(ages)) + density * 12
                yield (round(cost, 6), z, max(terminals.values()), ages), placements


def distribute(groups, shelves, floor, *, pressure=1.0):
    """Choose heights for indivisible capture groups, including late light tiers.

    A group with fewer possible elevations gets first choice. The incremental
    squared site load penalizes a crowded tier even when all D inputs would fit
    the first one. Charge actual extra travel more heavily for launches anchored
    to ingress, write pins or a socket. Ties follow the topology iteration order.
    """
    levels = tuple(shelves)
    if (not groups or not levels or levels[0] < 4 or any(v % 2 for v in levels)
            or any(b - a < 4 for a, b in zip(levels, levels[1:]))
            or levels[-1] < max(floor, max(g.earliest for g in groups))
            or not 0 < pressure <= 128):
        raise ValueError("invalid shelf envelope")
    height = {levels[0]: 4 * (levels[0] + 2)}
    for a, b in zip(levels, levels[1:]):
        height[b] = height[a] + max(28, 4 * (b - a))
    totals = Counter()
    result = {}
    ordered = sorted(groups, key=lambda g: (-g.earliest, not g.address, -g.anchored, -len(g.keys)))
    for group in ordered:
        size = len(group.keys)
        vertical = size + 2 * (group.anchored + size * int(group.address))
        def cost(h):
            return (height[h] * vertical + pressure * size * (2 * totals[h] + size), h)

        level = min((h for h in levels if h >= group.earliest), key=cost)
        totals[level] += size
        result.update(dict.fromkeys(group.keys, level))
    if set(totals) != set(levels):
        raise ValueError("unused capture shelf")
    if len(result) != sum(totals.values()):
        raise ValueError("multiply assigned physical capture")
    travel = sum((len(g.keys) * (1 + 2 * g.address) + 2 * g.anchored)
                 * height[result[g.keys[0]]] for g in groups)
    score = (travel + pressure * sum(x*x for x in totals.values()),
             height[levels[-1]], max(totals.values()), levels)
    return result, score


def schedule(c, *, max_extra=4, separation=6, selection=0, lift=.75,
             shelves=None, pressure=1.0):
    """Run the production connectivity and electrical landing passes on a new cut."""
    if not getattr(c, "partition", None) or c.cluster_cover != "native" or c.register_pitch != 6:
        raise ValueError("compact, distributed multi-bank layout required")
    earliest, uses = clustered.dependencies(c)
    groups = bundles(c, earliest)
    limit = max((earliest[n] for n in c.outputs.values()), default=0)
    if shelves is not None:
        heights, score = distribute(groups, shelves, limit, pressure=pressure)
        alternatives = 1
    else:
        options = sorted(candidates(groups, limit, max_extra=max_extra, separation=separation))
        if not 0 <= selection < len(options):
            raise ValueError("no such physically distinct capture candidate")
        score, chosen = options[selection]
        heights = {k: chosen[g.earliest] for g in groups for k in g.keys}
        alternatives = len(options)
    words = {g.keys[0]: list(g.keys) for g in groups}
    depth = max(heights.values())
    c.tiered_mesh = bool(len(set(heights.values())) >= 3 and getattr(c, "word_strips", None))
    clusters, owner, report = clustered._partition(c, uses, heights, words)
    c.clusters, c.gate_groups, c.cluster_report = clusters, owner, report
    returns = {k: h for k, h in heights.items() if h < depth}
    limits = {c.next[k]: h for k, h in heights.items()}
    limits.update({v: heights[k] for k, v in getattr(c, "write_enable", {}).items()})
    states = set(c.state.values())
    limits.update({n: depth for n in c.outputs.values() if n not in states})
    times = spread(c, earliest, uses, depth, deadlines=limits, proportional=True)
    times = clustered._balance(c, earliest, uses, limits, depth, times)
    times, movable = clustered._lift(c, earliest, uses, limits, heights, depth, times, lift)
    ranks = defaultdict(set)
    for n in c.gates:
        ranks[earliest[n]].add(times[n])
    report.update(
        heights=sorted(set(heights.values())), physical_planes=depth,
        saved_landing_stages=sum(depth - h for h in heights.values()),
        split_ranks=sum(len(s) > 1 for s in ranks.values()),
        max_rank_planes=max(map(len, ranks.values()), default=0),
        capture_cost=score, alternatives=alternatives,
        height_distribution=sorted(Counter(heights.values()).items()),
    )
    c.physical_groups = weave3._groups(c)
    logical = Plan(c, [{} for _ in range(depth+1)], times, uses, banked=True, compact=True,
                   returns=returns)
    logical.movable_states = movable
    return clustered.landings(logical)


def register_grid(c, grid, *, clearance=True, east=True):
    """Spread only array feeders at full memory pitch and cut empty front margin."""
    from rededa.pnr import near_place
    from rededa.pnr.program_rom import Shape
    from rededa.synth.word_gate import pitch

    nx, nz, nc = grid
    columns = nx - 4
    dx = pitch(c) // 2
    nr = ceil(len(c.state) / nc)
    if columns < (nc - 1) * dx or nr * 3 > nz:
        raise ValueError("no room for register lattice")
    left = (columns - (nc - 1) * dx) * 3 // 5
    xs = [left + dx * j for j in range(nc)]
    if east and (getattr(c, "program", {}) or {}).get("hex"):
        # One isolated tap beside complete, contiguous write strips.
        shape = Shape.circuit(c.program)
        target = (shape.lift_span + shape.turns) // 2 + 1
        if target > columns:
            raise ValueError("constant tile exceeds the address fringe")
        xs[-1] = max(target, xs[-1])
    rows = [3 + 3*i for i in range(nr)]
    if clearance:
        limit = 2 * ceil(near_place._north(c) / 12)
        rows = [z + max(0, i-limit) for i,z in enumerate(rows)]
    if rows[-1] + 2 >= nz:
        raise ValueError("register rows exceed the available depth")
    return xs, rows


def bound(plan):
    """Count real tree support and primary descent minima, with no X/Z credit."""
    from rededa.pnr.negotiated import prepare_plan
    from rededa.pnr.voxel import deck_levels

    plan = prepare_plan(plan, padding=1)
    c = plan.c
    levels = [s["y"] for s in deck_levels(plan, 0, clustered.clearances(plan))]
    launches = getattr(plan, "state_layers", {})
    delay = []
    for k, source in c.state.items():
        top = levels[plan.end(k)]
        low = levels[launches.get(source, 0)]
        delay.append(top - low)
    latest = {}
    last = {}
    for d, row in enumerate(plan.rows):
        for n, g in row.items():
            if not g:
                continue
            for arg in g.args:
                a = last[arg]
                length = levels[d] - levels[a] - 2
                if length < 0:
                    raise ValueError("negative drive-to-collect height")
                latest[a, arg] = max(latest.get((a, arg), 0), length)
        for n in row:
            last[n] = d
    # The last incoming collector of a multi-input gate can be shared
    # already. Return this as a pressure estimate, never a gate count.
    lift = sum(latest.values())
    return dict(
        depth=plan.depth, heights=sorted(Counter(plan.end(k) for k in c.state).items()),
        highest_level=levels[-1], primary_descent=sum(delay), longest_descent=max(delay),
        rise_pressure=lift, worst_launch=max(map(len, plan.rows)),
        peak_compute=max(map(len, plan.rows[1:])), elevated=len(launches),
    )


def screen(files, top, target, *, replay=False):
    from pathlib import Path
    from minechip.paths import PROCESS
    from rededa.synth import near_flow, storage_cut, weave, hybrid_domains
    from tools.weave3_micro.meter import digest, require
    from . import lab_io as io

    target = Path(target)
    if not replay:
        target.mkdir(parents=True, exist_ok=False)
    files = [Path(p).resolve() for p in files]
    original, g = near_flow.infer(files, top, adder="auto", case_style="parallel",
                                 parameters={}, include_dirs=(), defines=())
    require(g is not None and hybrid_domains.partition(g)["mode"] == "mixed",
            "requires a priced, independently registered table and live write deck")
    g.program_rom.update(hex=True, balanced=True)
    cut = storage_cut.split(g, toggles=True, toggle_count=None)
    process = weave.load_process(PROCESS)
    rows = []
    variants = [None] + [
        dict(separation=gap, selection=which, lift=fraction)
        for gap in (6, 8) for which in range(3) for fraction in (.5, .85)
    ]
    for i, kwargs in enumerate(variants):
        c = storage_cut.map_partition(cut, process["fanin"], cover="native",
                                      write_gating=True, register_pitch=6)
        result = dict(id=i, settings=kwargs)
        try:
            plan = clustered.schedule(c) if kwargs is None else schedule(c, **kwargs)
            result.update(status="SCREENED", lower=bound(plan), real_gates=len(c.gates),
                          cuts=c.cluster_report["heights"], write_bits=len(c.write_enable))
        except ValueError as exc:
            result.update(status="REJECT", reason=str(exc))
        rows.append(result)
        print(i, result.get("lower", result.get("reason")), flush=True)
    require(rows[0]["status"] == "SCREENED", "control schedule unavailable")
    record = dict(format="minechip/capture-height-screen-1", sources=[digest(f) for f in files],
                  topology=[len(original.nodes), len(original.state_bits)], rows=rows)
    return io.freeze(target / "screen.json", record, replay)


def main(argv=None):
    import argparse
    from pathlib import Path
    from rededa.frontend.source_set import resolve

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    files, top = resolve([args.entry.resolve()])
    screen(files, top, args.target, replay=args.replay)


if __name__ == "__main__":
    main()
