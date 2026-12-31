"""Physical and independently addressed 8x4 state-transition graphs.

The asynchronous output before a write is an explicit second observation
of the same physical graph with the strobe inactive. The live observation
and all next-state endpoints use the actual strobe input. No initialization
constraint is placed on the 32 formal state variables.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from rededa import logic, redproof, rtl
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import require

from . import lab_io as io
from .mem_proof import _join, _mask, _match
from .proof import _entry, _blast, _positive, _tap_ports

_CLOCK = "settled_phase"
_PINS = tuple(
    f"{key}{i}" for key, width in (("din", 4), ("wa", 3), ("ra", 3)) for i in range(width)
) + ("we", "strobe")
_Q = tuple(f"q{row}_{bit}" for row in range(8) for bit in range(4))


def _gold():
    g = rtl.Graph()
    g.clock = _CLOCK
    g.inputs = {name: g.make("IN", name) for name in _PINS}
    g.state_bits = {name: g.make("IN", name) for name in _Q}
    g.initial_state = dict.fromkeys(_Q, 0)
    pins = tuple(g.inputs.values())
    q = tuple(g.state_bits.values())
    data, wa, ra, we, clock = pins[:4], pins[4:7], pins[7:10], pins[-2], pins[-1]
    op = logic.Logic(g, "ripple")
    next_words = []
    before = []
    after = []
    terms = {}
    for i in range(4):
        terms["weight", "d", i] = tuple(-data[i] if i == j else -1 for j in range(4))
    for r in range(8):
        selected = g.make("AND", we, clock, _match(g, wa, r))
        read = _match(g, ra, r)
        old = q[4 * r : 4 * r + 4]
        updated = op.choose(selected, data, old)
        next_words.extend(updated)
        before.append(_mask(g, old, read))
        after.append(_mask(g, updated, read))
        terms["q", r] = terms["retained", r] = updated
        terms["din", r] = data
        terms["word", r] = terms["feedback_gate", r] = (selected,) * 4
        terms["write_gate", r] = (-selected,) * 4
        terms["sense_gate", r] = (-read,) * 4
        terms["read", r] = after[-1]
        terms["write", r] = _mask(g, data, selected)
        terms["feedback", r] = _mask(g, old, -selected)
    previous = _join(g, before)
    live = terms["bus"] = _join(g, after)
    for i in (1, 2, 3):
        k = 1 << i
        prior = live[: i + 1] + (-1,) * (3 - i)
        terms["threshold", k] = _positive(g, logic.const(k, 4), prior)
        terms["correction", k] = tuple(live[i] if j == i else -1 for j in range(4))
        terms["residual", k] = live[:i] + (-1,) * (4 - i)
    for i in range(4):
        terms["before", i] = (previous[i],) * 4
        terms["live", i] = (live[i],) * 4
    g.next_bits = dict(zip(_Q, next_words, strict=True))
    g.outputs = _tap_ports(terms)
    return cluster_logic._reference(g), terms


def miter(e):
    g = rtl.Graph()
    arith = logic.Logic(g, "ripple")
    inputs = _entry(g, "IN", _PINS)
    states = _entry(g, "STATE", _Q)
    old = tuple(states.values())

    def lower(strobe):
        values = {p: (bit,) * 4 for p, bit in zip(e.inputs, inputs.values(), strict=True)}
        values[e.clock] = (strobe,) * 4
        for p in e.order:
            if p in values:
                continue
            op, _, arg, _ = e.eq[p]
            rows = [values[v] for v in e.deps[p]]
            if p in e.cuts:
                j = 4 * e.cuts[p]
                rows.insert(0, old[j : j + 4])
            values[p] = _blast(g, arith, op, rows, arg)
        return values

    now = lower(inputs["strobe"])
    before = lower(-1)
    actual = {k: now[p] for k, p in e.taps.items()}
    for i, p in enumerate(e.outputs):
        actual["before", i] = before[p]
        actual["live", i] = now[p]
    after = [bit for cell in e.cells for bit in now[cell.retained]]
    physical = dict(
        inputs=inputs,
        outputs=_tap_ports(actual),
        nodes=g.nodes,
        clock=_CLOCK,
        state=states,
        next=dict(zip(_Q, after, strict=True)),
        initial_state=dict.fromkeys(_Q, 0),
    )
    gold, terms = _gold()
    require(terms.keys() == actual.keys(), "unregistered storage or converter endpoint")
    return gold, physical, len(after) + 4 * len(actual)


def certify(e, folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    gold, physical, bits = miter(e)
    io.freeze(folder / "reference.json", asdict(gold), replay)
    io.freeze(folder / "physical.json", physical, replay)
    taps = [(key, p) for key, p in sorted(e.taps.items(), key=lambda pair: repr(pair[0]))]
    io.freeze(folder / "endpoints.json", taps, replay)
    if not replay:
        result = redproof.prove(gold, physical, folder, timeout_ms=120_000, lemmas=True)
        require(result["status"] == "PROVED", f"retention macro proof {result['status']}")
    checked = redproof.replay(gold, physical, folder, timeout_ms=120_000)
    require(
        checked["status"] == "PROVED" and checked["checked_bits"] == bits,
        "retention proof replay rejected",
    )
    return dict(
        status="PROVED",
        checked_bits=bits,
        state_bits=32,
        input_bits=len(physical["inputs"]),
        output_goals=len(physical["outputs"]),
    )
