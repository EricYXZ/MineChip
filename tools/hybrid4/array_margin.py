"""Trial of a tighter storage approach and a bounded number of copper controls.

A compact input strip is admissible only when every real feedback copy,
switch, read lift, clock and dedicated controller fits. Occupancy is left
entirely to the existing physical constructors and independent extractors.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from rededa.pnr import near_place
from rededa.synth import storage_cut


@contextmanager
def trial(*, north=None, copper=None):
    if north is not None and (type(north) is not int or north < 16 or north % 4):
        raise ValueError("storage strip needs positive four-block alignment")
    if copper is not None and (type(copper) is not int or not 0 <= copper <= 128):
        raise ValueError("invalid control split")
    divide = storage_cut.split
    size = near_place._north
    trace = dict(limit=copper, strip=north, cuts=[], inlets=[])

    def split(original, *, toggles=True, toggle_count=1):
        if toggle_count is not None:
            raise ValueError("control reconsideration requires an original cold netlist")
        result = divide(original, toggles=toggles and copper != 0, toggle_count=copper or None)
        trace["cuts"].append(dict(compute=len(result.main.state_bits),
                                   copper=len(result.toggles), banks=len(result.banks)))
        return result

    def margin(c):
        initial = size(c)
        count = len(c.partition.toggles)
        if count:
            (width, _, depth), _ = near_place._toggle_shape()
            if width + depth + 12 > north:
                raise ValueError("new approach cannot contain even one reserved controller")
        row = [count, initial, north]
        if row not in trace["inlets"]:
            trace["inlets"].append(row)
        return north

    with ExitStack() as stack:
        if copper is not None:
            stack.enter_context(patch.object(storage_cut, "split", split))
        if north is not None:
            stack.enter_context(patch.object(near_place, "_north", margin))
        yield trace
