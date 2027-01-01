"""Compare complete escapes when the original distributed face is blocked.

An intact two-diode takeoff can operate the wall hinge directly from the
lever. Moving this column also changes which output routes fit. Rebuild
all terminals on the untouched substrate before comparing the two plans.
"""

from __future__ import annotations

from .. import lvs
from .io_package_route import Routing, chunk, move

ACTIVE = lvs.DIODES | lvs.TORCH | {
    "observer", "lever", lvs.BULB, lvs.TRAP, lvs.LAMP, lvs.RAIL,
}


def _counts(plan, removed):
    """Count changed devices and axial chunk crossings, net of removed devices."""
    active = crossings = 0
    for sign, rows in ((-1, ((p, removed[p]) for p in plan.removed)),
                       (1, ((p, row[3]) for p, row in plan.changed.items()))):
        for p, raw in rows:
            kind, attrs = lvs.parse(raw)
            if kind in lvs.DIODES:
                d = lvs.SIDE[attrs.get("facing", "north")]
                crossings += sign * sum(chunk(p) != chunk(move(p, d, k)) for k in (-1, 1))
            if kind in ACTIVE:
                active += sign
    return active, crossings, len(plan.changed) - len(plan.removed)


def dominates(before, after):
    """A saving on one wire cannot pay for a late terminal or a wider box."""
    def delays(plan):
        return {(p["kind"], tuple(p["old_contact"])): p["delta_rt"] for p in plan.routes}

    a, b = delays(before), delays(after)
    if (a.keys() != b.keys() or len(a) != len(before.pads) or len(b) != len(after.pads)
            or len(a) != len(before.routes) or len(b) != len(after.routes) or before.y != after.y
            or any(b[p] > a[p] for p in a)):
        return False
    limits = [(min(lo, min((p[i] for p in before.changed), default=lo)),
               max(hi, max((p[i] for p in before.changed), default=hi)))
              for i, (lo, hi) in enumerate(zip(before.low, before.high, strict=True))]
    if any(not (lo <= p[i] <= hi) for i, (lo, hi) in enumerate(limits) for p in after.changed):
        return False
    gone = before.removed | after.removed
    removed = {p: r[3] for r in before.layout["blocks"] if (p := tuple(r[:3])) in gone}
    old, new = (_counts(plan, removed) for plan in (before, after))
    return new[0] < old[0] and all(v <= u for u, v in zip(old, new, strict=True))


def improve(incumbent):
    """Try a fresh complete plan before framing the less costly route."""
    candidate = Routing(incumbent.layout, incumbent.protected, height=incumbent.y)
    try:
        candidate.run(direct=True)
    except ValueError:
        candidate = candidate.turn_bank(direct=True)
    if candidate is not None and dominates(incumbent, candidate):
        candidate.occupied_sections = {(x // 16, y // 16, z // 16) for x, y, z in candidate.b}
        return candidate
    return incumbent
