"""Interior register shelves for a folded H-tree.

Two pruned copies of the same tree share the inlet. The lower approach
adds exactly the delay of the missing vertical stem. No clock is gated and
no rising edge moves. Each crossing through the shelf uses a pair of DC
inverters, never a pulse detector on combinational logic.
"""

from __future__ import annotations

from . import forest, htree
from .clocktree import ring, straight


def keepouts(pack):
    """Return the real column keep-outs of each buried master/slave tile."""
    if not pack.plan.returns:
        return {}
    blocked = {level: set() for level in pack.plan.returns.values()}
    for name, level in pack.plan.returns.items():
        x, z = pack.sites[name]
        # Only even/even locations can carry a vertical level between
        # adjacent data planes. The interleaved clock tree stays on odd
        # lanes, except for the phase splitter on the following row.
        width = 5 if getattr(pack, "guard_caps", False) else 4
        blocked[level].update((x // 2 + j, z // 2) for j in range(width))
        blocked[level].update((x // 2 + j, z // 2 + 1) for j in (1, 2))
        if name in getattr(getattr(pack.plan, "c", None), "write_enable", {}):
            blocked[level].add((x // 2 + 3, z // 2 + 1))
            blocked[level].add((x // 2 + 2, z // 2 + 2))
    return blocked


def crossings(pack):
    blocked = keepouts(pack)
    return {(k, t): blocked[k[0]] for k in pack.keys if k[0] in blocked for t in pack.sinks[k]}


def clear(pack, *, replay=False):
    """Jointly move both ends of an obstructed via. A replay may never move."""
    from .negotiated import Congested
    from .sat_route import legalize

    vias = crossings(pack)

    def blocked():
        return sum((pack.coord[b], pack.coord[a]) in mask for (a, b), mask in vias.items())

    count = blocked()
    if count:
        if replay:
            raise ValueError("checkpoint crosses a register shelf")
        for radius in (2, 4, 7):
            try:
                legalize(pack, radius, budget_s=45, window=(radius + 2, 1), blocked_vias=vias)
                break
            except (Congested, TimeoutError):
                if radius == 7:
                    raise
    if blocked():
        raise Congested("unresolved interior register clearance")
    pack.clearance = dict(crossings=len(vias), repaired=count)
    return pack


def _trees(plan, sites):
    heights = sorted(set(plan.returns.values()) | {plan.depth})
    if len(heights) > 2 or any(d <= 0 or d % 2 for d in heights):
        raise ValueError("expected one or two even register landings")
    raw = tuple(sites.values())
    pins = [(x + 1, z + 2) for x, z in raw]
    ax = htree.plan_axis((x for x, _ in pins), {x + 7 for x, _ in raw})
    az = htree.plan_axis((z for _, z in pins), {z + 1 for _, z in raw}, surface=True)
    available = min(b - a for a, b in zip([0, *heights], heights))
    order, plane = htree.schedule(ax, az, pins, available)
    return heights, ax, az, order, plane


def _branch(p, sites, ax, az, order, top, plane, north, delay):
    """Route one tier. Horizontal wire and inversion depth are identical
    for all connected leaves, even when an empty subtree is pruned.
    """
    center = ax.location, top + plane, az.location
    start = ax.location, top + plane, north
    if az.location - north < 2:
        raise ValueError("H-tree centre too close to the clock rail")
    stages = htree.stages(az.location - north)
    if delay > 3 * stages:
        raise ValueError(
            f"register shelf needs {delay} RT of clock compensation, "
            f"the H-tree approach has {3 * stages} RT available"
        )
    htree._line(p, start, center, stages + delay)
    pins = [(x + 1, z + 2) for x, z in sites]
    taps = htree.branches(p, center, ax, az, order, pins, top)
    forest.phases(p, taps, top=top + 4, sites=sites)


def distribute(p):
    """Emit the matched master/slave network for all physical heights."""
    if not p.pack.htree or p.front:
        raise ValueError("interior register shelves require a folded H-tree")
    plan, sites = p.plan, getattr(p, "clock_sites", p.pack.sites)
    heights, ax, az, order, plane = _trees(plan, p.pack.sites)
    north = -4 if p.pack.console and p.pack.console_depth in (6, 8) else -6
    inlet = forest.plan(ax.leaves).location if p.pack.lamp_panel else ax.location
    p.tag, p.role = "CLK.H", "clock"
    p.bank_top = p.top + 4
    if p.pack.ring:
        from .pixel_panel import DEEP

        y = p.base - (40 if p.pack.lamp_panel in DEEP else 8)
        if (p.top + 2 - y) % 4 == 0:
            y -= 2
        p.pad_x = min(-3, inlet - 5)
        ring(
            p,
            inlet,
            y,
            north,
            p.pad_x,
            p.half_rt,
            north=p.pack.console,
            direct_enable=p.pack.console_depth == 6,
        )
    else:
        y = p.stages[heights[0]]["y"] + plane
        y -= 2 * (((p.top + 2 - y) // 2 + 1) % 2)
        switch = inlet, y, north - 1
        p.inputs[p.clock] = switch
        p.put(switch, "lever[face=wall,facing=north]")
        p.solid((inlet, y, north), "clock")
    summary = []
    stem = inlet, y, north
    for layer in heights:
        top = p.stages[layer]["y"]
        selected = [pt for name, pt in sites.items() if plan.end(name) == layer]
        if not selected:
            raise ValueError("unused clock tier")
        delay = (p.top - top) // 2
        if top != p.top and getattr(p, "strip_roots", None):
            from .gated_word import EXTRA_RT
            delay += EXTRA_RT
        p.tag, p.role = "CLK.H", "clock"
        steps = (top + plane - stem[1]) // 2
        if steps < 0:
            raise ValueError("H-tree lies below the clock inlet")
        stem = forest.rise(p, stem, steps)
        if inlet != ax.location:
            bend = (ax.location, top + plane, north)
            p.solid(bend, "clock")
            straight(p, stem, bend)
        _branch(p, selected, ax, az, order, top, plane, north, delay)
        summary.append(dict(layer=layer, registers=len(selected), balance_rt=delay))
    p.clock_schedule = dict(
        axes="".join(a for a, _ in order),
        planes=[y for _, y in order],
        trunk=plane,
        center=[ax.location, az.location],
        wire_rt=ax.cost + az.cost,
        tiers=summary,
    )


def clock_voxels(plan, sites, palette, names, base=78):
    """Recover the part of a taped-out tree needed by a state subset.

    In local routing coordinates, excluding the negative-Z board clock
    inlet. Includes supports, hinges and the per-register phase split.
    """
    from .voxel import Chip

    chosen = set(names)
    if not chosen <= sites.keys():
        raise ValueError("unrecognized clock leaf")
    heights, ax, az, order, plane = _trees(plan, sites)
    p = Chip.__new__(Chip)
    p.blocks, p.tags, p.classes, p.palette = {}, {}, {}, palette
    full_top = base + 4 * plan.depth + 4 * bool(plan.returns)
    for i, d in enumerate(heights):
        subset = [xy for name, xy in sites.items() if name in chosen and plan.end(name) == d]
        if subset:
            p.tag, p.role = "CLK.H", "clock"
            top = base + 4 * d + 4 * i
            _branch(p, subset, ax, az, order, top, plane, -6, (full_top - top) // 2)
    return {pt for pt in p.blocks if pt[2] >= 0}
