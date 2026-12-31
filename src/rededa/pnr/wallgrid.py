"""Fit a downward Java wall line inside a routed register tile.

A straight fixed-axis wall would obstruct the alternating X and Z planes.
The solver chooses a pair of side supports for every height, with a
four-arm junction at an axis change. Successive levels must share a full
opposing pair, so the lower level has two tall arms when the post is low.
The post is the transported bit. This pass may only replace a complete
clocked observer column; combinational data is never a permissible input.
"""

from __future__ import annotations

from collections import Counter
from .. import lvs

# Each bit represents two opposite arms. No asymmetric mask is legal.
PAIRS = ((1, ("east", "west")), (2, ("south", "north")))
ARMS = {
    1: ("east", "west"),
    2: ("south", "north"),
    3: ("east", "west", "south", "north"),
}
POST = "deepslate_brick_wall"
BRACE = "gray_stained_glass"


def _kind(blocks, q):
    return blocks.get(q, "air").partition("[")[0]


def _support(kind):
    return lvs.conductor(kind) or lvs.glass(kind)


def path(blocks, base, cap_y, *, actuator="north"):
    """Return the minimum number of new braces, with deterministic tie breaks."""
    x, y0, z = base
    vector = lvs.SIDE[actuator]
    top = (x, cap_y + 1, z)
    anchor = lvs.shift(top, vector)
    axis_mask = 2 if vector[0] else 1
    # The intended electrode is immediately below the raised trapdoor.
    # Check above it too. A wall torch on a passing inverter can weakly
    # power the hinge from above even with both horizontal sides empty.
    for direction in (*lvs.SIDE.values(), lvs.UP):
        neighbor = lvs.shift(anchor, direction)
        kind, props = lvs.parse(blocks.get(neighbor, "air"))
        if kind in lvs.TORCH or kind == "lever" or lvs.conductor(kind):
            return None
        if (kind in lvs.DIODES | {"observer"}
                and lvs.FACING.get(props.get("facing", "north")) == direction):
            return None
    if cap_y + 1 > 319 or any(
        q in blocks
        for q in [anchor, top, (x, cap_y + 2, z), lvs.shift(top, vector, -1)]
    ):
        return None
    choices = {0: (0, 0, ())}
    for h in range(cap_y + 1, y0 + 1, -1):
        pos = x, h, z
        allowed = []
        for mask in (axis_mask,) if h == cap_y + 1 else (1, 2, 3):
            missing = 0
            for axis, pair in PAIRS:
                for direction in pair:
                    q = lvs.shift(pos, lvs.SIDE[direction])
                    kind = _kind(blocks, q)
                    if mask & axis:
                        if kind == "air":
                            missing += 1
                        elif not _support(kind):
                            break
                    elif kind not in (
                        "air",
                        "redstone_torch",
                        "redstone_wall_torch",
                        "repeater",
                    ):
                        break
                else:
                    continue
                break
            else:
                allowed.append((mask, missing))
        old = choices
        choices = {}
        for mask, missing in allowed:
            for prev, (cost, bends, plan) in old.items():
                if prev and not prev & mask:
                    continue
                candidate = cost + missing, bends + int(prev != mask), plan + (mask,)
                if mask not in choices or candidate < choices[mask]:
                    choices[mask] = candidate
        if not choices:
            return None
    return min(choices.values())[-1]


def retrofit(chip, include=None):
    """Replace routable columns in place, preserving all existing FF pins and routing."""
    changes = Counter()
    b = chip.blocks
    for event in chip.events:
        if event["kind"] != "column" or event.get("auxiliary"):
            continue
        x, h, z = event["source"]
        _, lo, _ = base = event["receiver"]
        if (x, z) != (base[0], base[2]) or h - lo < 5:
            raise ValueError("unexpected register column geometry")
        if include is not None and tuple(base) not in include:
            changes["retained"] += 1
            continue
        plan = path(b, base, h)
        if plan is None:
            changes["retained"] += 1
            continue
        door = (x, h + 1, z - 1)
        tag = chip.tags[x, h, z]
        braces = {}
        for j, mask in enumerate(plan):
            v = (x, h + 1 - j, z)
            for direction in ARMS[mask]:
                dest = lvs.shift(v, lvs.SIDE[direction])
                if dest not in b:
                    braces[dest] = BRACE
            # Low is the schematic direction. During placement Java forms
            # the tall connections from the geometry of the upper block.
            spec = ",".join(side + "=low" for side in ARMS[mask])
            b[v] = POST + "[" + spec + ",up=false]"
            chip.tags[v] = tag
            chip.classes[v] = "return"
        for loc, mat in [
            *braces.items(),
            (door, "iron_trapdoor[half=bottom,facing=north]"),
        ]:
            if loc in b:
                raise ValueError("wall brace collision")
            b[loc] = mat
            chip.tags[loc] = tag
            chip.classes[loc] = "return"
        event.update(kind="wall", source=door, folded=True)
        changes.update(
            converted=1,
            removed_observers=h - lo - 2,
            braces=len(braces),
            junctions=sum(q == 3 for q in plan),
            walls=len(plan),
        )
    chip.refresh()
    return dict(changes)


def recover(e, v, *, actuator="north"):
    """Independently reconstruct the braced shaft from unlabelled voxels.

    Return the trapdoor, its driving cap and the number of intermediate walls.
    The incoming edge is a single brief observer pulse, regardless of height.
    """
    from ..lvs import expect, shift, SIDE, UP, DOWN

    mask_below = 0
    count = 0
    while e.kind(v) == POST:
        expect(v not in e.wall_uses, "EDGE.SHARE", v, "duplicate wall")
        e.wall_uses.add(v)
        mask = 0
        above = shift(v, UP)
        top = e.kind(above) != POST
        for axis, pair in PAIRS:
            occupied = 0
            for side in pair:
                q = shift(v, SIDE[side])
                kind = e.kind(q)
                prop = e.prop(v, side, "none")
                if top and side == actuator:
                    e.require(q, lvs.TRAP)
                    expect(
                        prop in ("none", "low"), "EDGE.ACTUATOR", v, "wrong moving arm"
                    )
                    continue
                if _support(kind):
                    expect(
                        prop in ("low", "tall"), "EDGE.ARM", v, "missing physical arm"
                    )
                    occupied += 1
                else:
                    expect(
                        kind
                        in ("air", "repeater", "redstone_torch", "redstone_wall_torch")
                        and prop == "none",
                        "EDGE.BRACE",
                        q,
                        "unexpected post connection",
                    )
            expect(occupied in (0, 2), "EDGE.PAIR", v, "asymmetric lateral support")
            if occupied:
                mask |= axis
        expect(
            mask and (not mask_below or mask & mask_below),
            "EDGE.BEND",
            v,
            "adjacent levels must share two opposing arms",
        )
        count += 1
        if top:
            expect(
                mask == (2 if SIDE[actuator][0] else 1) and e.kind(above) == "air",
                "EDGE.CAP",
                v,
                "invalid top wall or obstruction",
            )
            door = shift(v, SIDE[actuator])
            expect(
                e.facing(door) == SIDE[actuator]
                and e.prop(door, "half", "bottom") == "bottom",
                "EDGE.TRAP",
                door,
                "bad folded-wall actuator",
            )
            return door, shift(door, DOWN), count
        mask_below = mask
        v = above
    raise lvs.RuleError("EDGE.POST", v, "missing wall shaft")


def _bundle_addresses(info, e, demands, floor):
    """A balanced decoder can only compensate short within-bundle skews.

    Price each member at the worst unconverted contribution of the bundle.
    The ordinary order statistic then accounts for the full number of posts.
    If a shaft is physically blocked, keep the whole column bank together.
    """
    if info.get("hex", {}).get("receiver") not in ("balanced", "balanced22"):
        return floor
    bases = set()
    for name in info["address_q"]:
        r = e.reg[name]
        contact = r.get("receiver", r["q"])
        if contact in e.rec:
            bases.add(e.rec[contact][0])
    demand = max((demands.get(b, 0) for b in bases), default=0)
    if len(bases) == len(info["address_q"]) and bases <= demands.keys():
        for base in bases:
            demands[base] = demand
        return floor
    return max(floor, demand)


def select_critical(chip, cycle="settled", budget=None, half_rt=0, *, margins=None):
    """Minimize peak path time with at most K independently restorable shafts.

    Reverse longest paths from all timing endpoints. A state source has
    requirement arrival(q)+tail(q); shortening that one isolating receiver
    shifts every path it launches by its own column saving, and no other
    paths. Thus any old source strictly exceeding the target must be changed.
    The K+1-th old contribution and the all-fast bound give the exact optimum
    of this fixed-placement model. Re-extraction still checks the real chip.
    """
    if budget is not None and (type(budget) != int or budget < 0):
        raise ValueError("wall budget must be a nonnegative integer")
    if cycle not in ("capture", "settled"):
        raise ValueError("unknown cycle basis")
    e = lvs.Extractor(vars(chip), chip.blocks)
    info = e.extract().stats
    tree = info["cts"]
    oscillator = bool(e.oscillator)
    use_settle = not oscillator or cycle == "settled"
    # Every arrival can constrain total settling. In free running capture
    # mode, only the individual D/next-clock pairs and readout matter.
    # The forward solver uses half=(delay+16)//2. Before even rounding
    # that is a 15 RT guard, since late arrivals may be odd.
    default = (15 if oscillator else 0) if use_settle else -(10**9)
    tail = dict.fromkeys(e.order, default)
    fixed = 0
    if oscillator:
        guard = tree["guard_rt"]
        fixed = max(36, 2 * (tree["insertion_rt"] + 6))
        insertion = e.arr[tuple(e.oscillator["root"])]
        for r in e.reg.values():
            if "master" in r:
                tail[r["d"]] = max(tail[r["d"]], guard + 2 - r["master_rt"])
            else:
                # A conditional write must settle both the stored data
                # and the enable cone before the common aperture opens.
                gate = r["lock"] if "lock" in r else r["gate"]
                tail[gate] = max(tail[gate], guard - r["open_rt"])
                if "d" in r:
                    tail[r["d"]] = max(tail[r["d"]], guard + 1 - r["open_rt"])
        for endpoint in [*e.outputs.values(), *[r["q"] for r in e.reg.values()],
                         *[link["relay"] for link in e.toggle_copies.values()]]:
            tail[endpoint] = max(tail[endpoint], guard - insertion)
    starts = {r["q"]: r for r in e.reg.values()}
    # A shared word is cut at its real storage repeater. The downstream
    # comparator is a separate timing origin for its return leg. Preserve
    # direct reads of the slave at their original (unshortened) arrival.
    for reg in e.reg.values():
        if "receiver" in reg and "column_height" in reg:
            starts[reg["receiver"]] = reg
    for q in reversed(e.order):
        if q in starts:
            continue
        if not e.inputs_by_device[q]:
            fixed = max(fixed, e.arr[q] + tail[q])
        for u in e.inputs_by_device[q]:
            tail[u] = max(tail[u], tail[q] + e.delay.get(q, 0))
    demands = {}
    fast = {}
    floor = fixed
    for q, r in starts.items():
        need = e.arr[q] + tail[q]
        saving = r.get("column_height", 1) - 1
        if saving and q in e.rec and "wall_height" not in r:
            base = e.rec[q][0]
            x, height, z = r["tap"]
            hinge = x, height + 1, z - 1
            if (e.power(hinge) == ((x - 1, height, z - 1),)
                    and path(chip.blocks, base, height) is not None):
                demands[base] = need
                fast[base] = need - saving
                floor = max(floor, need - saving)
                continue
        floor = max(floor, need)
    floor = _bundle_addresses(getattr(chip, "program_rom", None) or {}, e, demands, floor)
    before = max([fixed, floor, *demands.values()])
    if oscillator:
        expected = 2 * max(
            tree["min_half_rt"], (info["delay_rt"] + 16) // 2 if use_settle else 0
        )
        if before + (before & 1) != expected:
            raise ValueError(
                f"reverse demand {before} disagrees with {expected} RT forward timing"
            )
    elif before != info["delay_rt"]:
        raise ValueError("reverse paths disagree with forward data timing")
    target = floor
    if budget is not None and budget < len(demands):
        target = max(target, sorted(demands.values(), reverse=True)[budget])
    if oscillator:
        target = max(target + (target & 1), half_rt * 2)
    if margins is not None:
        # A post-slave repeater has up to three spare ticks. Spending
        # slack here changes neither the lock wave nor a latch aperture.
        margins.update({base: target - need for base, need in fast.items()})
    take = {pos for pos, need in demands.items() if need > target}
    return take, dict(
        source_count=len(starts),
        legal=len(demands),
        fixed_rt=fixed,
        before_rt=before + (before & 1) if oscillator else before,
        best_rt=floor + (floor & 1) if oscillator else floor,
        target_rt=target,
        needed=len(take),
        budget=budget,
        metric="cycle" if oscillator else "settle",
    )
