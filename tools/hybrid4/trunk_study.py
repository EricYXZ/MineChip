"""Explore true clock locations around a stacked seven-layer read port.

Only the inlet height and memory plane offset can change. The oscillator,
H-tree, lower wall, phase-restoring taps, gate lengths, acquisition and
hold checks all remain physical. Failed placements are recorded by the
calling screen. This module does not install any production hooks.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import replace
from unittest.mock import patch

from rededa.pnr import fast_trunk, near_place


@contextmanager
def position(*, lead=-30, lift=0):
    if (type(lead) is not int or lead not in (-30, -26, -10, -6)
            or type(lift) is not int or lift not in (0, 4, 8, 12)):
        raise ValueError("incompatible tier or inlet phase")
    source = fast_trunk.distribute
    stacked = near_place._stacked_regions

    def launch(chip, *, floor=None, root=None, balance_rt=0):
        if (floor == chip.base - 30 and root is None and
                (getattr(chip.plan.c, "program", None) or {}).get("hex")):
            floor = chip.base + lead
        return source(chip, floor=floor, root=root, balance_rt=balance_rt)

    def shelves(c, grid):
        areas = stacked(c, grid)
        if not (getattr(c, "program", None) or {}).get("hex"):
            return areas
        # Keep the master immutable. The plane delta is accounted for by
        # macro_lift and the physical clock, so every inlet must move with it.
        return {k: replace(a, plane=a.plane + lift) for k, a in areas.items()}

    with ExitStack() as stack:
        if lead != -30:
            stack.enter_context(patch.object(fast_trunk, "distribute", launch))
        if lift:
            stack.enter_context(patch.object(near_place, "_stacked_regions", shelves))
        yield
