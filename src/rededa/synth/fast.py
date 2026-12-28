"""Screen bounded joint covers before spending a fast run's placement budget."""

from __future__ import annotations


def compact_feedback(graph, fanin, objective):
    """Use a new cover only when it shrinks both scheduled projections.

    There are no samples here. Native refinement compares the complete truth
    table of the combinational cut including each current-state input. Actual
    legalization, timing and equivalence checks remain mandatory downstream.
    """
    from .. import fabric, native_refine

    if not graph.clock or len(graph.nodes) > 128 or len(graph.inputs) + len(graph.state_bits) > 12:
        return None
    alternatives = native_refine.candidates(graph, fanin, limit=1, objective=objective)
    if not alternatives:
        return None
    old = fabric.cover(graph, "cut4d", fanin=fanin)
    name, new = next(iter(alternatives.items()))
    if len(new.gates) >= len(old.gates):
        return None

    def projections(c):
        return [native_refine._estimate(fabric.plan(c, late)) for late in (False, True)]

    base, trial = projections(old), projections(new)
    for before, after in zip(base, trial, strict=True):
        if any(after[key] > before[key] for key in ("area", "volume", "delay_rt")):
            return None
        # Wiring is only an estimate until placement. Reserve a quarter of
        # the proxy cost for detours and duplicated feedback taps.
        if 4 * after["blocks"] > 3 * before["blocks"]:
            return None
    return (
        name,
        new,
        dict(
            method="joint-feedback-cover",
            baseline="cut4d",
            gates_before=len(old.gates),
            gates_after=len(new.gates),
            estimated_before=base,
            estimated_after=trial,
        ),
    )
