"""Protect the CPU and memory boundary across the full compact front end."""

import json
from random import Random

import pytest

from examples.picorv32 import build, firmware, simulate
from rededa import fabric, negotiated, optimize


def test_compact_project_matches_the_same_rtl_and_switch_traffic():
    project = (firmware.HERE / "pico_board_compact.minechip").read_text(encoding="utf8")
    assert project == build.project(compact=True)
    old, new = map(json.loads, (build.project(), project))
    assert {k: v for k, v in old.items() if k != "options"} == {
        k: v for k, v in new.items() if k != "options"
    }
    opt = new["options"]
    assert opt["--mapper"] == opt["--schedule"] == "compact"
    assert opt["--objective"] == "wallclock" and opt["--return-path"] == "critical"
    assert tuple(map(int, opt["--grid"].split("x"))) == build.COMPACT_GRID


@pytest.fixture(scope="module")
def design():
    g = simulate.graph()
    c = fabric.cover(g, "compact", 6)
    plan = fabric.plan(c, "compact")
    return g, plan, negotiated.prepare_plan(plan, 1, "4x6")


def test_word_banks_and_height_savings_are_real(design):
    g, plan, routed = design
    c = plan.c
    assert len(c.state) == 1779 and len(c.outputs) == 24
    assert len(c.gates) < 12500
    assert fabric.plan(c).depth <= 16
    assert len([k for k in c.state if k.startswith("ram[")]) == 256
    assert len(routed.returns) == 992
    assert set(routed.returns) == {n for n in g.state_bits if n.startswith("cpu.cpuregs[")}
    assert set(routed.returns.values()) == {16} and routed.depth == 24
    assert sum(map(len, routed.rows)) < 56000
    assert routed.distribution["initial_peak"] > routed.distribution["final_peak"]
    default = optimize.Options(**build.COMPACT)
    assert next(optimize.grids(plan, default))[2] == 32
    assert all(c.next[k] in routed.rows[routed.end(k)] for k in c.state)
    assert all(c.next[k] not in routed.rows[-1] for k in routed.returns)


def test_compact_proof_uses_internal_cuts_only_on_large_banks():
    from rededa import formal

    assert formal.compact_cuts(build.COMPACT, 1779)
    assert not formal.compact_cuts(build.PHYSICAL, 1779)
    assert not formal.compact_cuts(build.COMPACT, 127)
    assert formal.compact_cuts({"schedule": "compact"}, 128)
    assert not formal.compact_cuts(None, 2000)


def test_256_arbitrary_complete_transitions_include_all_d_and_all_outputs(design):
    """Sample independent bit vectors, including unreachable and stalled states."""
    g, _, p = design
    rng = Random(321)
    ones = (1 << 256) - 1
    values = {v: rng.getrandbits(256) for v in (*g.inputs.values(), *g.state_bits.values())}
    inputs = values.copy()
    values[1] = ones

    def bit(v):
        return values[abs(v)] ^ (ones if v < 0 else 0)

    for n, (kind, args) in g.nodes.items():
        if kind == "OR":
            result = 0
            for v in args:
                result |= bit(v)
            values[n] = result
        elif kind == "XOR":
            values[n] = bit(args[0]) ^ bit(args[1])
    inputs.update({n: ones if flag else 0 for n, flag in p.c.ties.items()})
    result = {}
    prev = inputs
    for layer, row in enumerate(p.rows[1:], 1):
        current = {}
        for n, gate in row.items():
            value = ones
            for v in gate.args:
                value &= prev[v]
            current[n] = value ^ (ones if gate.inv else 0)
        for name, d in p.c.next.items():
            if p.end(name) == layer:
                result[name] = current[d]
        prev = current
    assert result == {name: bit(d) for name, d in g.next_bits.items()}
    assert {name: inputs[n] if n in inputs else prev[n] for name, n in p.c.outputs.items()} == {
        name: bit(v) for name, v in g.outputs.items()
    }


def test_results_pool_elapsed_time_and_keep_the_peak():
    from examples.picorv32.compare_compact import summarize

    sample = dict(
        period_gt=200,
        ticks=1800,
        elapsed_ns=2_000_000_000,
        edges=10,
        changes=400,
        neighbor_calls=1000,
        peak=20,
    )
    slower = dict(sample, elapsed_ns=4_000_000_000, peak=38, changes=500)
    stats = summarize([sample, slower])
    assert stats["gt_per_second"] == 600
    assert stats["hz"] == 3 and stats["seconds_per_cycle"] == pytest.approx(1 / 3)
    assert stats["changes_per_cycle"] == 45 and stats["peak_changes_per_gt"] == 38
    with pytest.raises(ValueError, match="unmatched"):
        summarize([sample, dict(slower, period_gt=180)])


def test_equal_iteration_comparison_rejects_a_mismatched_seed():
    from examples.picorv32.compare_routes import check

    a = dict(initial_grid=(24, 22, 4), seed=17, rounds=100, escape=1, profile_cycles=64, steps=200)
    b = dict(a, steps=120)
    assert check(a, b)["wire_reduction"] == pytest.approx(0.4)
    with pytest.raises(ValueError, match="seed"):
        check(a, dict(b, seed=11))
