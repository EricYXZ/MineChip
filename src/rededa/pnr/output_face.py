"""Assign independent, registered output contacts to one or two ordered rows."""

from __future__ import annotations

from . import near_place


def anchors(c, grid, rows):
    """Place the first output at the eastern edge and run each row west."""
    count = len(c.outputs)
    columns = grid[2]
    if type(rows) is not int or rows not in (1, 2) or not count or count % rows:
        raise ValueError("expected one or two complete output rows")
    width = count // rows
    if width > columns or rows * columns > len(c.state):
        raise ValueError("register lattice too small for the requested output face")
    state = {v: k for k, v in c.state.items()}
    if len(set(c.outputs.values())) != count or not state.keys() >= set(c.outputs.values()):
        raise ValueError("one independent registered endpoint required for each output")
    return {
        state[node]: (index // width + 1) * columns - 1 - index % width
        for index, node in enumerate(c.outputs.values())
    }


def permutation(c, grid, rows):
    """Constrain Q and D contacts together before optimizing the other registers."""
    return near_place.order(c, grid, distributed=True, fixed_sites=anchors(c, grid, rows))
