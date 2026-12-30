"""Fold parallel tails of ordinary routed AND/NAND cells into subtractors.

At an outer collector tap B, the adjacent inward tap A and B sometimes
travel the same last t untapped steps on the previous layer. Move B's
inverter to a wall torch at the beginning of that common distance and
feed a side repeater. Replacing A's first repeater by a subtract-mode
comparator puts A - !B = A & B on the remaining A wire. The original
collector still evaluates all its other inputs and drives its original
output. No observation point, state cut or clock line is moved.

The A path is delay-neutral. B takes one additional RT and never gets
earlier. Each rewrite removes 3*t + 1 blocks plus the discarded shelf
crossing, if any. Independent LVS and RedProof still operate on the final
voxels, with no compound-cell declarations or special equivalence rules.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import lvs
from .layout import TORCH
from .voxel import FACE, WALL


@dataclass(frozen=True)
class _Fold:
    stage: int
    gate: int
    a: tuple
    b: tuple
    sign: int
    common: int
    width: int


def _tail(pack, key, dest):
    """Number of untapped drive steps at the terminal, signed by direction."""
    v = pack.coord[dest]
    start = pack.spans[key].launch
    sign = 1 if v > start else -1
    taps = [pack.coord[q] for q in pack.sinks[key] if q != dest]
    if key in pack.left:
        taps.append(pack.left[key])
    distance = min(sign * (v - q) for q in (start, *taps))
    return sign * max(distance, 0)


def _options(pack, key, previous, limit, minimum, max_width):
    """The nearest inward tap must lie between B and the collection point."""
    d, n = key
    pins = sorted(pack.sources[key], key=pack.coord.__getitem__)
    center = pack.spans[key].collect
    options = []
    for end, inner in ((0, 1), (-1, -2)):
        b, a = pins[end], pins[inner]
        u, w = pack.coord[a], pack.coord[b]
        width = abs(u - w)
        if not 1 <= width <= max_width or (center - u) * (u - w) < 0:
            continue
        if previous.get(b, 0) >= limit:
            continue
        x, y = _tail(pack, a, key), _tail(pack, b, key)
        if x * y <= 0:
            continue
        common = min(abs(x), abs(y))
        if common >= minimum:
            options.append(_Fold(d, n, a, b, 1 if x > 0 else -1, common, width))
    return sorted(options, key=lambda item: (-item.common, item.width, item.b))


def _isolated(blocks, region, contacts):
    """An unscheduled consumer or a side lock invalidates an otherwise free lane."""
    for p in region:
        for direction in lvs.DIRECTIONS:
            q = lvs.shift(p, direction)
            if q in region or q in contacts or q not in blocks:
                continue
            kind, attrs = lvs.parse(blocks[q])
            if kind in lvs.DIODES:
                back = lvs.SIDE[attrs.get("facing", "north")]
                if p in (lvs.shift(q, back), lvs.shift(q, back, -1), lvs.shift(q, lvs.DOWN)):
                    return False
            elif kind in lvs.TORCH:
                mount = (
                    lvs.shift(q, lvs.DOWN)
                    if kind == TORCH
                    else lvs.shift(q, lvs.SIDE[attrs.get("facing", "north")], -1)
                )
                if p == mount or p == lvs.shift(q, lvs.UP):
                    return False
            elif not lvs.glass(kind) and (kind == lvs.LAMP or not lvs.conductor(kind)):
                return False
    return True


def _rewrite(p, fold, t, vias):
    """Validate the old shapes and the full replacement before changing a voxel."""
    d, n = fold.stage, fold.gate
    a, b = fold.a, fold.b
    coord = p.pack.coord
    u, v, outer = 2 * coord[a], 2 * coord[d, n], 2 * coord[b]
    bottom, top = p.stages[d - 1]["y"], p.stages[d]["y"]
    if top - bottom < 4 or (top - bottom) % 4:
        return None
    toward = 1 if u > outer else -1
    along = (fold.sign, 0) if d % 2 else (0, fold.sign)
    across = (0, toward) if d % 2 else (toward, 0)
    wire = "z" if d % 2 else "x"
    lower = "x" if d % 2 else "z"
    parent = f"L{d}.{n}"
    lower_tag = {u: f"L{d - 1}.{a[1]}", outer: f"L{d - 1}.{b[1]}"}
    palette, blocks = p.palette, p.blocks
    dx, dz = getattr(p, "chunk_fit", {}).get("offset", (0, 0))

    def at(i, j, y=bottom):
        return (j + dx, y, i + dz) if d % 2 else (i + dx, y, j + dz)

    via = at(outer, v)
    if via not in vias or vias[via] != (d, b[1], n, at(outer, v, top - 2)):
        return None
    anchor = v - 2 * fold.sign * t
    row = anchor + fold.sign
    active = set()
    remove = set()
    add = {}
    forward = f"repeater[delay=1,facing={FACE[along]}]"
    side = f"repeater[delay=1,facing={FACE[across]}]"
    for i in (u, outer):
        if not lvs.conductor(lvs.parse(blocks.get(at(i, anchor), "air"))[0]):
            return None
        for j in range(row, v + fold.sign, fold.sign):
            q = at(i, j)
            if p.tags.get(q) != lower_tag[i] or blocks.get(q) != (
                forward if j % 2 else palette[lower]
            ):
                return None
            active.add(q)
            if i == outer:
                remove.add(q)
                if j % 2:
                    support = at(i, j, bottom - 1)
                    if blocks.get(support) != palette["support_" + lower]:
                        return None
                    remove.add(support)
    # Remove the outside vertical crosspoint and its entire private arm.
    for y in range(bottom + 1, top - 2):
        q = at(outer, v, y)
        expected = TORCH if (y - bottom) % 2 else palette["join"]
        if p.tags.get(q) != parent or blocks.get(q) != expected:
            return None
        remove.add(q)
        active.add(q)
    for i in range(outer, u, toward):
        q = at(i, v, top - 2)
        expected = side if i % 2 else palette["join" if i == outer else wire]
        if p.tags.get(q) != parent or blocks.get(q) != expected:
            return None
        remove.add(q)
        active.add(q)
        if i % 2:
            support = at(i, v, top - 3)
            if blocks.get(support) != palette["support_" + wire]:
                return None
            remove.add(support)
    # The new wall torch has a strong upward output. Do not let it power
    # a second conductor or a vertical fixture on the adjacent plane.
    above = blocks.get(at(outer, row, bottom + 1))
    if above is not None and not lvs.glass(lvs.parse(above)[0]):
        return None
    add[at(outer, row)] = f"redstone_wall_torch[facing={WALL[along]}]"
    add[at(u, row)] = f"comparator[mode=subtract,facing={FACE[along]}]"
    for i in range(outer + toward, u, toward):
        q = at(i, row)
        if q in blocks:
            return None
        active.add(q)
        add[q] = side if i % 2 else palette[wire]
        if i % 2:
            support = at(i, row, bottom - 1)
            if support in blocks:
                return None
            add[support] = palette["support_" + wire]
    contacts = {
        at(u, anchor),
        at(outer, anchor),
        at(u, v, bottom + 1),
        at(u, v, top - 2),
    }
    if not _isolated(blocks, active, contacts):
        return None
    before = len(blocks)
    for q in remove:
        del blocks[q], p.tags[q], p.classes[q]
    for q, block in add.items():
        blocks[q], p.tags[q], p.classes[q] = block, parent, "gate"
    saved = before - len(blocks)
    if saved != 3 * t + 1 + (top - bottom - 4):
        raise ValueError("inconsistent compound block accounting")
    return via, saved


def reserve(pack, *, min_shared=1, max_width=8):
    """Offer L turns and shared vertical spans before allocating any blocks.

    Preserve both legal choices of the inverted collector. Preference goes to
    the largest removable conductor and then to private primitive contacts.
    The final device checks still reject occupied or electrically unsafe bends.
    """
    links = getattr(pack.plan.c, "native_links", ())
    turns = {}
    for stage, row in enumerate(pack.plan.rows):
        if stage < 2:
            continue
        for node, gate in row.items():
            key = stage, node
            if not gate or len(pack.sources.get(key, ())) < 2:
                continue
            eligible = _options(pack, key, {}, 1, min_shared, max_width)
            if eligible:
                turns[key] = tuple(
                    sorted(
                        eligible,
                        key=lambda f: (
                            -f.common,
                            (f.a[1], node) not in links,
                            f.width,
                            f.b,
                        ),
                    )
                )
    return turns


def apply(chip, *, min_shared=3, max_width=8, max_extra_rt=1):
    """Compact the routed main logic deck in place. Return exact physical deltas.

    The per-path limit accounts for every preceding rewrite, including
    aliases on later levels. The independent final timing pass still sees
    the actual comparator, side diode and all launch/capture paths.
    """
    if any(type(v) is not int or v < 1 for v in (min_shared, max_width, max_extra_rt)):
        raise ValueError("positive compound routing limits required")
    p, pack = chip, chip.pack
    vias = {
        tuple(v["start"]): (v["stage"], v["src"], v["dst"], tuple(v["end"]))
        for v in p.vias
        if v.get("kind") == "vertical_inverter" and not v.get("deck")
    }
    dropped = set()
    delays = {}
    prepared = getattr(pack, "native_turns", None)
    if prepared is not None:
        # A retained candidate may have undergone a later critical-path
        # move. Never replay a proposed tap at stale lane coordinates.
        prepared = reserve(pack, min_shared=min_shared, max_width=max_width)
    saved = steps = 0
    for d, row in enumerate(p.plan.rows):
        for n, gate in row.items():
            key = d, n
            if key not in pack.sources:
                continue
            penalty = max((delays.get(src, 0) for src in pack.sources[key]), default=0)
            if d >= 2 and gate and len(pack.sources[key]) > 1:
                proposals = (
                    prepared.get(key, ())
                    if prepared is not None
                    else _options(pack, key, delays, max_extra_rt, min_shared, max_width)
                )
                for fold in proposals:
                    if delays.get(fold.b, 0) >= max_extra_rt:
                        continue
                    for t in range(fold.common, min_shared - 1, -1):
                        applied = _rewrite(p, fold, t, vias)
                        if applied is not None:
                            break
                    if applied is not None:
                        via, delta = applied
                        dropped.add(via)
                        saved += delta
                        steps += t
                        penalty = max(penalty, delays.get(fold.b, 0) + 1)
                        break
            if penalty:
                delays[key] = penalty
    if dropped:
        p.vias = [v for v in p.vias if tuple(v["start"]) not in dropped]
        if getattr(p, "die", None) and "blocks" in p.die:
            p.die["blocks"] -= saved
    summary = {}
    if prepared is not None:
        from ..synth.native_cells import stats

        summary["mapped_primitives"] = stats(pack.plan.c.native_cells)
        summary["proposed_turns"] = sum(len(f) for f in prepared.values())
        if pack.plan.c.state:
            groups = getattr(pack.plan.c, "write_groups", {})
            summary["write_gating"] = dict(
                bits=sum(map(len, groups.values())),
                shared_enables=len(groups),
                widths=[len(names) for names in groups.values()],
            )
    return dict(
        **summary,
        model="shared-tail-subtract-1",
        comparators=len(dropped),
        saved_blocks=saved,
        removed_vias=len(dropped),
        shared_steps=steps,
        added_rt_bound=max(delays.values(), default=0),
    )
