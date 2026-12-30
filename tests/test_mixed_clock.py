"""Small synthetic audit records backed by a real, re-extracted ring fixture."""

from __future__ import annotations

import csv
import hashlib
import json

import pytest

from rededa import lvs
from rededa.pnr.clocktree import ring
from rededa.verify import bankaudit, clock_preflight, clockaudit, mixed_clock
from test_near_bank import _mixed


def _write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def _load(path):
    return json.loads(path.read_bytes())


def _csv(path, header, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        csv.writer(f).writerows([header.split(","), *rows])


@pytest.fixture()
def trial(tmp_path):
    chip, _, _ = _mixed()
    old = chip.inputs["clk"]
    for field in (chip.blocks, chip.classes, chip.tags):
        del field[old]
    ring(chip, 20, 20, -4, 1, 110)
    chip.put((20, 21, -4), "redstone_torch")
    chip.solid((20, 22, -4), "clock")
    chip.put((20, 23, -4), "redstone_torch")
    chip.registers = {"ff": chip.registers["ff"], **chip.registers}
    e = lvs.Extractor(vars(chip), chip.blocks)
    phy = e.extract()
    tree = phy.stats["cts"]
    pair = e.reg["ff"]
    feedback = e.rec[pair["q"]][0]
    chip.events.append(
        dict(
            kind="wall",
            destination=chip.registers["ff"]["q"],
            source=pair["tap"],
            receiver=feedback,
        )
    )
    data = chip.layout("mixed_trial")
    data.update(
        near_banks={"array": {}, "toggle": {}},
        oscillator=chip.oscillator,
        bank_clock={k: tree[k] for k in ("insertion_rt", "bank_pulses")},
    )
    pins = {
        "in": chip.inputs.values(),
        "out": chip.outputs.values(),
        "clock": [chip.inputs["clk"]],
        "state": [feedback if name == "ff" else r["q"] for name, r in chip.registers.items()],
    }
    lines = [f"{role} {x} {y} {z}" for role, points in pins.items() for x, y, z in points]
    (tmp_path / "test.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    digest = hashlib.sha256(
        json.dumps(
            [phy.graph[k] for k in ("inputs", "outputs", "state", "next", "clock", "nodes")],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    q0 = dict.fromkeys(chip.registers, 0)
    high = dict.fromkeys(phy.graph["inputs"], 1)
    plan = []
    for _ in range(4):
        q0 = phy.values(high, q0)["next"]
        y = phy.values(high, q0)["outputs"]
        plan.append(
            dict(
                q="".join(str(q0[n]) for n in chip.registers),
                out="".join(str(y[n]) for n in chip.outputs),
            )
        )
    osc = dict(
        chip.oscillator,
        **mixed_clock.probes(data),
        expected=plan,
        maxSkew=0,
        minPeriod=440,
        maxPeriod=440,
        sampleDelay=432,
        pauseAfter=2,
        pauseTicks=440,
        inputs="1111110",
    )
    report = dict(
        **phy.stats,
        clock="clk",
        top=data["top"],
        registers=6,
        autonomous=dict(status="NOT_RUN", period_gt=440),
        game=dict(status="RUNNING"),
        formal=dict(
            status="PROVED",
            clock="clk",
            top=data["top"],
            physical_graph_sha256=digest,
            data_bits=6,
            state_bits=6,
            output_bits=4,
        ),
    )
    status = dict(
        status="PASS",
        phase="FINISHED",
        detail="complete",
        osc=True,
        osc_stage="DRAIN",
        reload=True,
        build_only=False,
        commands_placed=0,
        errors=0,
        vector=3,
        total_vectors=4,
        root_rises=4,
        qualified_edges=4,
        lock_waves=8,
        q_bits=6,
        min_period_gt=440,
        max_period_gt=440,
        max_lock_spread_gt=0,
        max_pair_skew_gt=0,
        paused_hold_gt=440,
        quiet_ticks=12,
        min_ticks=12,
        settle_ticks=512,
        tick=2370,
        mode="mixed",
        gated_bits=5,
        gated_waves=4,
        gated_openings=12,
        gated_changes=6,
        max_gate_skew_gt=0,
        pulse_sources=2,
        pulse_waves=4,
        qualified_pulses=8,
    )
    for name, obj in (
        ("layout", data),
        ("physical", phy.graph),
        ("report", report),
        ("osc", osc),
        ("osc-status", status),
        ("status", status),
    ):
        _write(tmp_path / f"{name}.json", obj)
    trace, locks, pulses, gates = [], [], [], []
    for edge, rise in enumerate((100, 540, 1480, 1920)):
        segment = "run" if edge < 2 else "resume"
        q, y = plan[edge]["q"], plan[edge]["out"]
        old = plan[edge - 1]["q"] if edge else "0" * 6
        trace.append(
            [
                edge,
                segment,
                rise,
                rise + 220,
                440 if edge % 2 else "",
                220,
                220 if edge % 2 else "",
                rise + 432,
                1 - edge % 2,
                0,
                0,
                osc["inputs"],
                q,
                q,
                y,
                y,
                "PASS",
            ]
        )
        for fall, phase in enumerate(("rise", "fall")):
            root = rise + 220 * fall
            locks.append(
                [
                    edge,
                    segment,
                    phase,
                    root,
                    0,
                    "ff",
                    root + 58,
                    root + 58,
                    58,
                    58,
                    0,
                    1 - fall,
                    fall,
                    "PASS",
                ]
            )
        for i, pulse in enumerate(osc["pulses"]):
            delay = pulse["delay_gt"]
            pulses.append(
                [
                    edge,
                    segment,
                    rise,
                    i,
                    pulse["name"],
                    rise + delay,
                    rise + delay + 8,
                    delay,
                    8,
                    delay,
                    8,
                    "PASS",
                ]
            )
        for i, name in enumerate(chip.registers):
            if name == "ff":
                continue
            enabled = name in ("mem[1][0]", "mem[1][1]", "q")
            limits = (rise + 58, rise + 66, 58, 8) if enabled else ("",) * 4
            changed = "" if q[i] == old[i] else rise + (58 if name == "q" else 60)
            gates.append([edge, segment, rise, i, name, *limits, old[i], q[i], changed, "PASS"])
    hold = [[990 + t, t, 0, 0, 0, plan[1]["q"], plan[1]["out"], "PASS"] for t in range(441)]
    for name, header, values in (
        ("run-trace", clockaudit._TRACE, trace),
        ("clock-skew", clockaudit._LOCKS, locks),
        ("clock-hold", clockaudit._HOLD, hold),
        ("bank-pulses", bankaudit._HEADER, pulses),
        ("gated-windows", mixed_clock._GATES, gates),
    ):
        _csv(tmp_path / f"{name}.csv", header, values)
    return tmp_path


def test_mixed_preflight_and_long_run_verify_every_state(trial):
    layout = _load(trial / "layout.json")
    checker = lvs.Extractor(layout)
    phy = checker.extract()
    report = _load(trial / "report.json")
    spec = _load(trial / "osc.json")
    recipe = dict(auto_inputs=spec["inputs"][:-1], reset_input=None)
    clock_preflight.verify(trial, layout, report, recipe, checker, json.loads(json.dumps(phy.stats)))
    actual = clockaudit.verify(trial)
    assert actual["lock_pairs"] == 8 and actual["gated_observations"] == 20
    assert actual["gated_openings"] == 12 and actual["gated_changes"] == 6
    assert actual["qualified_pulses"] == 8
    assert actual["insertion_gt"] == 58
    assert actual["skew_gt"] == actual["max_gate_skew_gt"] == 0
    assert actual["source_spread_gt"] > 0
    assert actual["physical_replay"] and actual["pause_gt"] == 440
    longer = mixed_clock.sustained(trial, trial, expected=_load(trial / "osc.json"))
    assert longer["gated_openings"] == 12 and longer["register_bits"] == 6
    assert longer["skew_gt"] == 0


@pytest.mark.parametrize(
    "file,row,field",
    [
        ("clock-skew", 3, "slave_gt"),
        ("bank-pulses", 4, "fall_gt"),
        ("gated-windows", 0, "open_gt"),  # Unselected word.
        ("gated-windows", 2, "open_gt"),  # Enabled even though data is unchanged.
        ("gated-windows", 4, "change_gt"),
        ("gated-windows", 5, "bit"),
        ("gated-windows", 6, "before"),
        ("clock-hold", 52, "observed_q"),
    ],
)
def test_displaced_or_missing_gate_transition_is_rejected(trial, file, row, field):
    path = trial / f"{file}.csv"
    with path.open(encoding="utf8", newline="") as stream:
        rows = list(csv.reader(stream))
    i = rows[0].index(field)
    rows[row + 1][i] = "" if rows[row + 1][i] else "158"
    _csv(path, ",".join(rows[0]), rows[1:])
    with pytest.raises(ValueError):
        clockaudit.verify(trial)


def test_enable_id_cannot_move_independently_from_formally_hashed_d_cone(trial):
    physical = _load(trial / "physical.json")
    enable = physical["write_enable"]
    enable["mem[0][0]"] = enable["mem[1][0]"]
    _write(trial / "physical.json", physical)
    with pytest.raises(ValueError, match="unbound physical write enable"):
        clockaudit.verify(trial)


def test_clock_plan_cannot_alias_a_state_or_change_the_capture_window(trial):
    plan = _load(trial / "osc.json")
    plan["capture_gt"] += 2
    _write(trial / "osc.json", plan)
    with pytest.raises(ValueError, match="capture_gt"):
        clockaudit.verify(trial)
