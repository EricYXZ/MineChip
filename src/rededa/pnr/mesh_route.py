"""Place gate sites, route directional trees in XYZ and emit their actual blocks.

Coordinates in a path are (X block, signal plane, Z block). Plane 2d is a
drive and 2d-1 the collecting plane beneath it. An upward arc changes polarity.
A source may branch at any intermediate elevation. After its final fork,
a branch may join a shared collector only in negative phase.
"""

from __future__ import annotations

from array import array
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path
from math import sqrt
import re
import subprocess

from ..synth import refine
from ..synth.packing import Span
from . import mesh_place, negotiated, panel_distribution, terrace
from .layout import TORCH


def predecessors(plan):
    """Bind actual drivers, including same-number relaunches and physical copies."""
    last = {}
    edges = {}
    elevated = {}
    for field, pins in (("input_layers", plan.c.inputs), ("state_layers", plan.c.state)):
        levels = getattr(plan, field, {})
        real = set(pins.values())
        for n, d in levels.items():
            if (type(n) is not int or n not in real or n in elevated or type(d) is not int
                    or not 0 < d <= plan.depth or (field == "state_layers" and d % 2)
                    or plan.rows[d].get(n, False) is not None):
                raise ValueError("invalid elevated mesh input or state launch")
            elevated[n] = d
    for d, row in enumerate(plan.rows):
        for n, gate in row.items():
            if not d:
                if gate is not None or n in elevated:
                    raise ValueError("source rank contains a logic gate")
                edges[d, n] = ()
                continue
            if gate is None and elevated.get(n) == d and n not in last:
                edges[d, n] = ()
                continue
            if not gate or not gate.args:
                raise ValueError(f"missing folded driver at {(d, n)}")
            try:
                parents = tuple(last[v] for v in gate.args)
            except KeyError as exc:
                raise ValueError(f"missing folded source at {(d, n)}") from exc
            if len(set(parents)) != len(parents):
                raise ValueError(f"duplicate folded port at {(d, n)}")
            edges[d, n] = parents
        # A sink may only see an earlier physical row, never a sibling.
        last.update({n: (d, n) for n in row})
    return edges


def _point(key, lane, anchor):
    return (lane, anchor) if key[0] % 2 else (anchor, lane)


def contact(pack, key, *, receive=False):
    s = pack.spans[key]
    x, z = _point(key, pack.coord[key], s.collect if receive else s.launch)
    return 2*x, 2 * key[0] - int(receive), 2*z


def arcs(pack):
    return [(a, b) for b in pack.keys for a in pack.sources[b]]


def _volume(pack):
    nx, nz = (2*v-1 for v in pack.grid)
    volume = nx * nz * (2 * pack.plan.depth + 1)
    if nx < 3 or nz < 3 or volume > 8_000_000:
        raise ValueError("mesh exceeds the native routing workspace")
    return nx, nz, volume


def arc_rt(pack, a, b):
    """Delay to the next launch. The caller adds extra shelf elevations."""
    path = pack.mesh[a, b]
    return len(path) + abs(pack.spans[b].step) + sum(
        abs(p[0] - q[0]) + abs(p[2] - q[2]) == 3 for p, q in zip(path, path[1:])
    )


def steps(pack):
    """Count physical horizontal repeaters once, even on shared tree limbs."""
    nx, nz, volume = _volume(pack)
    seen = bytearray(volume)
    count = 0
    for path in pack.mesh.values():
        for (x, h, z), (u, t, v) in zip(path, path[1:]):
            if h != t:
                continue
            span = abs(u-x) + abs(v-z)
            index = (h*nz + z + (v-z)//span)*nx + x + (u-x)//span
            if not seen[index]:
                seen[index] = 1
                count += span - 1
    return count


def _obstacles(pack):
    """Map real supports and clock arms to nodes, rises and undirected edges."""
    from .clock_blockages import clock_blockages
    from .clustered import clearances
    from .voxel import deck_levels

    nx, nz = pack.grid
    gaps = (clearances(pack.plan) if hasattr(pack.plan.c, "partition")
            else dict.fromkeys(pack.plan.returns.values(), 4))
    drives = [stage["y"] for stage in deck_levels(pack.plan, 0, gaps)]
    levels = [drives[(h+1)//2] - 2 * (h % 2) for h in range(2 * pack.plan.depth + 1)]
    index = {y: i for i, y in enumerate(levels)}
    masks = {(2*x, 2 * d, 2*z, 1) for d, mask in terrace.keepouts(pack).items()
             for x, z in mask if 0 <= x < nx and 0 <= z < nz}
    blocked = clock_blockages(pack)
    if getattr(pack, "memory_blocks", None):
        blocked = blocked | pack.memory_blocks
    if getattr(pack, "memory_guards", None):
        blocked = blocked | frozenset((x, y, z) for x, z in pack.memory_guards
                                      for y in range(-1, levels[-1] + 1))
    for x, y, z in blocked:
        if not (0 <= x <= 2 * nx - 2 and 0 <= z <= 2 * nz - 2):
            continue
        if y in index:
            masks.add((x, index[y], z, 0))
        elif 0 < y < levels[-1]:
            masks.add((x, bisect_right(levels, y) - 1, z, 1))
        if y + 1 in index:
            masks.add((x, index[y+1], z, 2))
    return levels, blocked, masks


def _gate_free(key, point, back, levels, blocked):
    if not key[0]:
        return True
    x, z = point
    u, v = back
    y = levels[2 * key[0]]
    if (2*x, y-1, 2*z) in blocked:
        return False
    return point == back or ((x+u, y-2, z+v) not in blocked and (x+u, y-1, z+v) not in blocked)


def _prices(pack):
    """Per-driver switching cost for the final multi-terminal tree search."""
    from .switching import estimate

    if (not any(len(pack.sinks[k]) > 1 for k in pack.keys)
            or not any(len(pack.sources[k]) > 1 for k in pack.keys)):
        return ()
    rates = estimate(pack.plan.c)
    if not any(rates.values()):
        return ()
    # A torch issues 42 neighbor calls per transition. A small structural
    # floor still prices quiet lifts. Limit one estimate's influence on
    # layout when a signal changes on nearly every sample.
    return tuple(2 + round(42 * min(.5, rates.get(n, 0.))) for _, n in pack.keys)


def _seed(pack):
    from .mesh_registers import optimize
    from .weave3 import guides

    pack.switching_prices = _prices(pack)
    pack.moved_registers = optimize(pack)
    initial = panel_distribution.bank_seed(pack, dict.fromkeys(pack.keys, 0))
    pack.coord = {k: round(x) for k, x in initial.items()}
    pack.coord.update(pack.fixed)
    if hasattr(pack.plan.c, "physical_groups"):
        pack.coord = guides(pack, pack.coord)
    pack.mesh_seed = mesh_place.place(pack, pressure=.18)


def _assign(pack, avoid=None):
    """Legalize two-dimensional anchors. A fixed pin is its own launch."""
    nx, nz = pack.grid
    pack.mesh_pitch = 1
    pack.coord, pack.spans, pack.turn = {}, {}, {}
    occupied = defaultdict(set)
    around = defaultdict(Counter)
    levels, blocked, masks = _obstacles(pack)
    closed = {(x, h, z) for x, h, z, kind in masks if kind in (0, 2)}
    for x, h, z, kind in masks:
        if kind == 0 and x % 2 == z % 2 == 0:
            occupied[h].add((x // 2, z // 2))

    def place(k):
        d, n = k
        gate = pack.plan.rows[d][n]
        inv = bool(gate and gate.inv)
        fixed = k in pack.fixed
        if d and gate is None and not fixed:
            raise ValueError("elevated mesh inputs need fixed physical contacts")
        x0, z0 = pack.mesh_seed[k]
        if fixed:
            if k not in pack.left:
                raise ValueError("fixed mesh contact has no orthogonal position")
            x0, z0 = _point(k, pack.fixed[k], pack.left[k])
        axis = d % 2
        plate = 2 * d
        refused = avoid.get(k, ()) if avoid else ()

        def ports(a, b, level, exclude):
            # Preserve a real diode and its landing, including the glass
            # underneath it. The opposite side of the folded inverter is
            # unavailable even when the centroid itself is free.
            free = 0
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                u, v = a+dx, b+dz
                if (0 <= u < nx and 0 <= v < nz and (u, v) != exclude
                        and (u, v) not in occupied[level] and (2*a+dx, level, 2*b+dz) not in closed):
                    free += 1
            return free

        best = None
        for radius in range(1 if fixed else max(nx, nz)):
            for dx in range(-radius, radius + 1):
                dz = radius - abs(dx)
                for off in ((dz, -dz) if dz else (0,)):
                    x, z = round(x0) + dx, round(z0) + off
                    if not (0 <= x < nx and 0 <= z < nz):
                        continue
                    if ((x, z) in occupied[plate] or (gate and (x, z) in occupied[plate - 1])
                            or (x, z) in refused):
                        continue
                    for step in ((1, -1) if inv else (0,)):
                        u, v = (x, z - step) if axis else (x - step, z)
                        if not (0 <= u < nx and 0 <= v < nz) or (gate and (u, v) in occupied[plate - 1]):
                            continue
                        if gate and not _gate_free(k, (x, z), (u, v), levels, blocked):
                            continue
                        fan = ports(x, z, plate, (u, v)) if pack.sinks[k] else 2
                        join = ports(u, v, plate - 1, (x, z)) if gate else 2
                        if not fixed and min(fan, join) == 0:
                            continue
                        crowd = around[plate][x, z] + (around[plate - 1][u, v] if gate else 0)
                        # An isolated port leaves room for a branch on any of
                        # its four sides. Keep all immutable pins exact.
                        cost = (abs(x - x0) + abs(z - z0) + 2 * crowd
                                + 2 * max(0, 2 - min(fan, join)))
                        item = cost, x, z, step
                        if best is None or item < best:
                            best = item
            if best is not None and best[0] <= radius + 1:
                break
        if best is None:
            raise negotiated.Congested(f"no legal mesh contact at {k}")
        _, x, z, step = best
        lane, s = (x, z) if axis else (z, x)
        c = s - step
        pack.coord[k] = lane
        pack.spans[k] = Span(min(s, c), max(s, c), c, s)
        if step:
            pack.turn[k] = step
        sites = [(x, plate, z)]
        if gate is not None:
            u, v = _point(k, lane, c)
            sites.append((u, plate-1, v))
        if step:
            sites.append((x, plate - 1, z))
        for a, h, b in sites:
            occupied[h].add((a, b))
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    if dx or dz:
                        around[h][a + dx, b + dz] += 1 + int(not dx or not dz)

    for k in sorted(pack.keys, key=lambda k: (k not in pack.fixed, -len(pack.neighbors(k)))):
        place(k)


def _overflow(pack):
    """Estimate sustained local oversubscription on two consecutive faces.

    Spread an arc's horizontal and vertical resources along its projected
    flight, discounting a common source trunk. Charge the actual collector
    footprint too. A large fraction above physical capacity calls for more
    spacing before searching, even if the overall frame is nearly empty.
    """
    width = 16
    load = Counter()
    for k in pack.keys:
        x, h, z = contact(pack, k)
        load[x//width, h//2, z//width] += 1
        if pack.sources[k]:
            u, t, v = contact(pack, k, receive=True)
            load[u//width, t//2, v//width] += 3 if pack.spans[k].step else 1
        if not pack.sinks[k]:
            continue
        siblings = sqrt(len(pack.sinks[k])-1)
        for target in pack.sinks[k]:
            u, t, v = contact(pack, target, receive=True)
            levels = t-h+1
            mass = 1 + (abs(x-u)+abs(z-v))/levels
            for j in range(levels):
                fraction = (j+.5)/levels
                a = int((x+(u-x)*fraction)//width)
                b = int((z+(v-z)*fraction)//width)
                load[a, (h+j)//2, b] += mass / (1+(1-fraction)*siblings)
    capacity = 2*width**2
    excess = sum(max(0, v-capacity) for v in load.values())
    return excess / max(1, sum(load.values()))


def _mobile(pack):
    """Only interior cells are free to move after the initial legalization."""
    return (k for k in pack.keys if k not in pack.fixed and k not in pack.left
            and pack.sources[k] and pack.sinks[k])


def encode(pack, rounds):
    paths = arcs(pack)
    levels, _, masks = _obstacles(pack)
    nx, nz, _ = _volume(pack)
    rows = [f"MESH {nx} {nz} {pack.plan.depth} {len(pack.keys)} {len(paths)} "
            f"{len(masks)} {rounds} {pack.seed}"]
    for k in pack.keys:
        x, _, z = contact(pack, k)
        u, _, v = contact(pack, k, receive=True)
        if k[0] and pack.plan.rows[k[0]][k[1]] is None:
            u = v = -1  # An elevated input has no gate or collecting contact.
        rows.append(f"{k[0]} {x} {z} {u} {v}")
    rows.extend(f"{pack.table[a]} {pack.table[b]}" for a, b in paths)
    rows.extend(f"{x} {h} {z} {kind}" for x, h, z, kind in sorted(masks))
    rows.append("SHELVES " + " ".join(str(v-u-2) for u, v in zip(levels, levels[1:])))
    movable = [str(pack.table[k]) for k in _mobile(pack)]
    if movable:
        rows.append(f"MOBILE {len(movable)} " + " ".join(movable))
    if prices := getattr(pack, "switching_prices", ()):
        rows.append(f"SWITCHING {len(prices)} " + " ".join(map(str, prices)))
    return ("\n".join(rows) + "\n").encode("ascii")


def _read_sites(pack):
    """Infer poses from both ends of the native paths, then validate every limb."""
    moved = 0
    for k in _mobile(pack):
        entering = pack.mesh[pack.sources[k][0], k]
        leaving = pack.mesh[k, pack.sinks[k][0]]
        if not entering or not leaving:
            raise ValueError("missing routed gate terminal")
        x, h, z = leaving[0]
        u, t, v = entering[-1]
        dx, dz = x-u, z-v
        if (h != 2*k[0] or t != h-1 or any(p % 2 for p in (x, z, u, v))
                or (dx if k[0] % 2 else dz)):
            raise ValueError(f"invalid mobile gate orientation at {k}")
        step = (dx+dz)//2
        if abs(step) != abs(pack.spans[k].step):
            raise ValueError(f"changed mobile gate polarity at {k}")
        lane, launch = (x//2, z//2) if k[0] % 2 else (z//2, x//2)
        c = launch-step
        if not 0 <= c < pack.grid[k[0] % 2]:
            raise ValueError(f"invalid mobile gate projection at {k}")
        if (leaving[0] != contact(pack, k)
                or entering[-1] != contact(pack, k, receive=True)):
            moved += 1
        pack.coord[k] = lane
        pack.spans[k] = Span(min(c, launch), max(c, launch), c, launch)
        if step:
            pack.turn[k] = step
    return moved


def decode(pack, data):
    nx, nz, _ = _volume(pack)
    area = nx * nz
    lines = iter(data.splitlines())
    conflicts, rounds, count = map(int, next(lines).split())
    keys = arcs(pack)
    if count != len(keys) or conflicts < 0 or rounds < 1:
        raise ValueError("invalid mesh response")

    def node(raw):
        d, w = divmod(int(raw), area)
        z, x = divmod(w, nx)
        return x, d, z

    pack.mesh = {arc: tuple(map(node, line.split())) for arc, line in zip(keys, lines, strict=True)}
    pack.collisions = conflicts
    pack.history.append(dict(operation="mesh", grid=pack.grid, rounds=rounds,
                             seed=pack.seed, incidences=conflicts))
    if not conflicts:
        pack.history[-1]["relocated"] = _read_sites(pack)
        validate(pack)
    pack.length = steps(pack)
    pack.history[-1]["length"] = pack.length


def _search(pack, rounds, command, home, proposal=b""):
    """A running process may still own a helper built before cost records."""
    def invoke():
        return subprocess.run(command, cwd=home, input=encode(pack, rounds)+proposal,
                              capture_output=True, timeout=1800)

    child = invoke()
    if (child.returncode and getattr(pack, "switching_prices", ())
            and b"unknown mesh continuation" in child.stderr):
        pack.switching_prices = ()
        pack.history.append(dict(operation="mesh_legacy_prices"))
        return invoke()
    return child


def _detail(pack, iters, command, home):
    """Keep a single cold search alive across a few obstructed gate moves."""
    from .mesh_detail import Sites

    if iters < 16 or not any(k[0] and k not in pack.fixed for k in pack.keys):
        return False
    sites = Sites(pack)
    moved = sites.tighten()
    if not moved:
        return False
    refused = defaultdict(set)
    proposal = b""
    budget = iters
    best, stale = None, 0
    for attempt in range(9):
        pack.history.append(dict(operation="mesh_sites", moved=moved))
        rounds = min(budget, 64 if attempt else 85)
        child = _search(pack, rounds, command, home, proposal)
        if child.returncode:
            isolated = re.search(rb"isolated mesh (?:contact|branch) (\d+)", child.stderr)
            if not isolated:
                raise _failure(child)
            # A funnel closed by a moved inverter can disconnect one port
            # entirely. Preserve the other site choices and reopen this arc.
            budget -= rounds
            if budget < 1 or attempt == 8:
                return False
            a, b = arcs(pack)[int(isolated[1])]
            moved = sites.escape((a, b), refused)
            if not moved:
                return False
            pack.history.append(dict(operation="mesh_escape", source=a, sink=b, moved=moved))
            continue
        decode(pack, child.stdout)
        if not pack.collisions:
            return True
        budget -= pack.history[-1]["rounds"]
        if best is None or pack.collisions < best:
            best, stale = pack.collisions, 0
        else:
            stale += 1
        if budget < 1 or attempt == 8 or stale >= 3:
            break
        moved = sites.rehome(refused)
        if not moved:
            break
        # Only the candidate returned for THIS placement is eligible.
        # The native solver rechecks every resource after moving a contact.
        proposal = b"REWIRE\n" + child.stdout.partition(b"\n")[2]
    return False


def _failure(child):
    message = child.stderr.splitlines()[-1].strip(b"\x00") if child.stderr else b""
    reason = message.decode(errors="replace") or "no diagnostic"
    return negotiated.Congested(f"native mesh exit {child.returncode} ({reason})")


def route(pack, iters, *, directory):
    """Use a full XYZ search for all arcs on the folded physical plan."""
    _seed(pack)
    pack.history = []
    pack.cut_rounds = 0
    home = Path(directory).resolve()
    command = refine.build_native(home)
    _assign(pack)
    excess = _overflow(pack)
    if excess > .01:
        # A narrow pin band can saturate many planes despite ample space
        # elsewhere. Let the hard-reservation pass compact the legal trees.
        pack.history.append(dict(operation="mesh_spread", overflow=excess))
        pack.mesh_seed = mesh_place.place(pack, pressure=.86)
        _assign(pack)
        if _overflow(pack) > .01:
            pack.mesh_seed = mesh_place.place(pack, pressure=1.1, capacity=.25)
    elif _detail(pack, iters, command, home):
        return
    # Tightening can close a narrow approach. Retry the same XYZ router
    # with the untouched analytical anchors and no candidate from above.
    avoid = defaultdict(set)
    for attempt in range(9):
        _assign(pack, avoid)
        child = _search(pack, iters, command, home)
        if not child.returncode:
            break
        isolated = re.search(rb"isolated mesh (?:contact|branch) (\d+)", child.stderr)
        if not isolated or attempt == 8:
            raise _failure(child)
        # Move only free anchors of the failed arc. Immutable launch and
        # capture contacts can require a neighboring obstruction to move.
        a, b = arcs(pack)[int(isolated[1])]
        move = [k for k in (a, b) if k not in pack.fixed]
        if not move:
            ends = (contact(pack, a), contact(pack, b, receive=True))
            for k in pack.keys:
                if k in pack.fixed or k[0] not in (a[0], b[0]):
                    continue
                x, _, z = contact(pack, k)
                if any(abs(x-u) + abs(z-v) <= 4 for u, _, v in ends):
                    move.append(k)
        if not move:
            raise negotiated.Congested(f"no open mesh escape between fixed contacts {a} and {b}")
        for k in move:
            x, _, z = contact(pack, k)
            avoid[k].add((x//2, z//2))
        pack.history.append(dict(operation="mesh_escape", source=a, sink=b, moved=len(move)))
    decode(pack, child.stdout)
    if pack.collisions:
        raise negotiated.Congested(f"{pack.collisions} contested mesh junctions")


def _merges(pack):
    """Recover the first common point from each receiver's actual branches.

    Native sharing decisions are absent from the checkpoint. An intermediate
    positive wire is legal only after an earlier, negative-phase merge.
    """
    cuts = {}
    for b in pack.keys:
        if len(pack.sources[b]) < 2:
            continue
        paths = [(a, pack.mesh[a, b]) for a in pack.sources[b]]
        common = Counter(p for _, path in paths for p in path)
        for a, path in paths:
            for p in path:
                if common[p] < 2:
                    continue
                if not p[1] % 2:
                    raise ValueError(f"positive-phase mesh merge at {p}")
                cuts[a, b] = p[1]
                break
    return cuts


def validate(pack):
    """Certify every arc and its tree orientation without trusting native prices."""
    nx, nz, volume = _volume(pack)
    if getattr(pack, "mesh_pitch", None) != 1:
        raise ValueError("mesh paths must use physical block units")
    if pack.sources != predecessors(pack.plan) or set(pack.mesh) != set(arcs(pack)):
        raise ValueError("mesh connectivity differs from scheduled gates")
    if getattr(pack, "jogs", None):
        raise ValueError("unexpected planar jog on mesh")
    # A 64-bit claim contains an independent tree number and directed
    # parent. The lower half also has a disjoint range for diode passages.
    # This keeps a full-die replay bounded without retaining a tuple per
    # occupied voxel alongside the incoming route and physical dictionaries.
    used = array("Q", [0]) * volume
    levels, blocked, masks = _obstacles(pack)

    def address(point):
        return (point[1]*nz + point[2])*nx + point[0]

    def claim(point, tree, parent=0):
        if not isinstance(point, tuple) or len(point) != 3 or any(type(x) is not int for x in point):
            raise ValueError("invalid mesh coordinate")
        x, h, z = point
        if not (0 <= x < nx and 0 <= z < nz and 0 <= h <= 2 * pack.plan.depth):
            raise ValueError(f"mesh contact outside frame at {point}")
        if (x, h, z, 0) in masks:
            raise ValueError(f"mesh contact obstructed at {point}")
        pos = address(point)
        value = (tree << 32) | parent
        if used[pos] and used[pos] != value:
            raise ValueError(f"mesh overlap or inconsistent branching at {point}")
        used[pos] = value

    for k in pack.keys:
        d, n = k
        gate = pack.plan.rows[d][n]
        s = pack.spans[k]
        if (s.launch != pack.left.get(k, s.launch) or pack.coord[k] != pack.fixed.get(k, pack.coord[k])
                or abs(s.step) != int(bool(gate and gate.inv))):
            raise ValueError(f"moved mesh port or incorrect polarity at {k}")
        x, h, z = contact(pack, k)
        number = pack.table[k]
        claim((x, h, z), 2*number+1)
        if d and gate is None and (k not in pack.left or k not in pack.fixed):
            raise ValueError("unbound elevated mesh input")
        if gate is not None:
            u, t, v = contact(pack, k, receive=True)
            claim((u, t, v), 2*number+2)
            if not _gate_free(k, (x//2, z//2), (u//2, v//2), levels, blocked):
                raise ValueError(f"gate touches the clock distribution at {k}")
        if s.step:
            guard = 2*len(pack.keys) + number + 1
            claim((x, h - 1, z), guard)
            claim(((x+u)//2, h - 1, (z+v)//2), guard)
            masks.add(((x+u)//2, h, (z+v)//2, 2))
    columns = {}
    positive_parents = {}
    cuts = _merges(pack)
    for (a, b), path in pack.mesh.items():
        if (len(path) < 2 or path[0] != contact(pack, a)
                or path[-1] != contact(pack, b, receive=True) or len(set(path)) != len(path)):
            raise ValueError(f"bad mesh endpoints or loop on {a} to {b}")
        rise = None
        straight = True
        source, sink = 2*pack.table[a]+1, 2*pack.table[b]+2
        cutoff = cuts.get((a, b), path[-1][1])
        for i, q in enumerate(path):
            if q[1] < cutoff:
                claim(q, source, address(path[i-1])+1 if i else 0)
            else:
                claim(q, sink, address(path[i+1])+1 if i+1 < len(path) else 0)
                # Different inputs may merge only when their levels are
                # inverted. A common positive leg cannot acquire a new load.
                if not q[1] % 2 and positive_parents.setdefault(q, path[i-1]) != path[i-1]:
                    raise ValueError(f"positive-phase mesh merge at {q}")
            if i:
                p = path[i - 1]
                dx, h, dz = (q[j] - p[j] for j in range(3))
                span = abs(dx) + abs(dz)
                if not ((h == 1 and span == 0) or
                        (h == 0 and not dx*dz and span in (2, 3))):
                    raise ValueError(f"invalid directed mesh step {p} to {q}")
                if h:
                    if (*p, 1) in masks:
                        raise ValueError(f"mesh crosses a buried capture at {p}")
                    site = p[0], p[2]
                    if rise is None:
                        rise = site
                    straight &= site == rise
                else:
                    direction = 4*int(dz != 0) + 2*int(dx+dz < 0) + span-2
                    wire = (1 << 31) | (address(p) << 3) | direction
                    for j in range(1, span):
                        mid = p[0] + j*dx//span, p[1], p[2] + j*dz//span
                        if (*mid, 2) in masks:
                            raise ValueError(f"mesh support obstructed at {mid}")
                        claim(mid, source if q[1] < cutoff else sink, wire)
        if b[0] > a[0] + 1 and straight:
            columns[a, b] = rise
    pack.shafts = columns


def emit(chip):
    """Commit junctions, gate drivers, exclusive risers and shared repeaters."""
    from .voxel import Track

    pack = chip.pack
    validate(pack)
    outputs = set(pack.plan.c.outputs.values())
    levels = [chip.stages[(h + 1) // 2]["y"] - 2 * (h % 2)
              for h in range(2 * pack.plan.depth + 1)]
    nx, nz, volume = _volume(pack)
    seen = bytearray(volume)

    def address(point):
        return (point[1]*nz + point[2])*nx + point[0]

    for k in pack.keys:
        d, n = k
        seen[address(contact(pack, k))] = 1
        if d and pack.plan.rows[d][n] is None:
            x, h, z = contact(pack, k)
            if (x, levels[h], z) not in chip.blocks:
                raise ValueError(f"missing elevated mesh contact at {k}")
        elif d:
            seen[address(contact(pack, k, receive=True))] = 1
            track = Track(2 * pack.coord[k], levels[2 * d], bool(d % 2))
            chip.tag = f"L{d}.{n}"
            chip._collector(k, track, pack.plan.rows[d][n], (), d == chip.depth and n in outputs)
    for (a, b), path in pack.mesh.items():
        chip.tag = f"L{b[0]}.{b[1]}"
        chip.role = "join"
        for q in path:
            location = address(q)
            if not seen[location]:
                x, h, z = q
                chip.solid((x, levels[h], z), "join")
                seen[location] = 1
        for p, q in zip(path, path[1:]):
            x, h, z = p
            u, t, v = q
            y = levels[h]
            if h == t:
                chip.role = "x" if x != u else "z"
                span = abs(x - u) + abs(z - v)
                dx, dz = (u-x)//span, (v-z)//span
                start = address((x+dx, h, z+dz))
                if seen[start]:
                    continue
                seen[start] = 1
                for i in range(1, span):
                    chip.diode((x+i*dx, y, z+i*dz), (dx, dz))
                continue
            lower = address(p)
            if seen[lower] & 2:
                continue
            seen[lower] |= 2
            chip.role = "join"
            end = levels[t]
            if end <= y or (end - y) % 4 != 2:
                raise ValueError("mesh vertical arc must invert once modulo two")
            for pos in range(y + 1, end, 2):
                chip.put((x, pos, z), TORCH)
                if pos + 1 < end:
                    chip.solid((x, pos + 1, z), "join")
            chip.vias.append(dict(stage=b[0], source_stage=a[0], src=a[1], dst=b[1],
                                  kind="mesh_rise", start=(x, y, z), end=(x, end, z),
                                  inverters=(end-y)//2))
