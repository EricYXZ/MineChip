"""Offline holdout checks. No P&R or Minecraft launch is needed."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest

from benchmarks.holdout import oracle, run


def test_frozen_after_development():
    plan = run._inputs()
    development = Path(run.HERE).parent / "selection" / "data" / "summary.json"
    source = json.loads(development.read_bytes())
    assert plan["development_archive_sha256"] == source["archive_sha256"]
    assert set(plan["ordered_cases"]).isdisjoint(source["cases"])
    for name, digest in plan["mapper_source_sha256"].items():
        assert source["versions"]["code_sha256"][name] == digest


def test_runner_relocation_changed_only_resource_paths():
    original = run._inputs()["mapper_source_sha256"][run.RUNNER]
    data = run._source(run.RUNNER).read_bytes()
    for new, old in [
        (b'"frontend/rtl.py"', b'"rtl.py"'),
        (b'"frontend/logic.py"', b'"logic.py"'),
        (b'"synth/fabric.py"', b'"fabric.py"'),
        (b'"synth/packing.py"', b'"packing.py"'),
        (b'"pnr/negotiated.py"', b'"negotiated.py"'),
        (b'"pnr/legalize.py"', b'"legalize.py"'),
        (b'"pnr/voxel.py"', b'"voxel.py"'),
        (b'"pnr/breakout.py"', b'"breakout.py"'),
        (b'"synth/optimize.py"', b'"optimize.py"'),
        (b'"verify/lvs.py"', b'"lvs.py"'),
        (b'"verify/padcheck.py"', b'"padcheck.py"'),
        (b'"verify/gold.py"', b'"gold.py"'),
        (b'"verify/formal.py"', b'"formal.py"'),
        (b'"frontend/slang.py"', b'"frontend.py"'),
        (b'"synth/__init__.py"', b'"synth.py"'),
        (b'ROOT / "src/minechip/pdk/weave26.json"', b'ROOT / "rededa/weave26.json"'),
        (b'[PDK if k == "weave26.json" else ROOT / "src/rededa" / ("native" if k.endswith(".cpp") else "") / k for k in names]',
         b'[ROOT / "rededa" / k for k in names]'),
    ]:
        assert data.count(new) == 1
        data = data.replace(new, old)
    assert run._sha(data) == original


def test_replay_and_budget_accounting():
    stats = run.verify()
    count = len(run._inputs()["ordered_cases"])
    assert len(stats["complete"]) + len(stats["excluded"]) == count
    assert stats["proved"] >= len(stats["complete"]) * 3
    for values in stats["coverage"].values():
        assert values["legal"] + values["rejected"] == values["trials"]
        assert values["trials"] + values["unused"] == values["budget"]
    assert stats["unique_plans"] == sum(
        g["trials"] - g["reused"] for g in stats["coverage"].values()
    )
    with ZipFile(run.DATA / "evidence.zip") as z:
        for item in json.loads(z.read("manifest.json"))["cases"].values():
            for group, metrics in item["coverage"].items():
                assert len(item["modes"][group]) * 6 == metrics["trials"]


def test_unused_and_rejected_are_different():
    rows = [
        {"engine": "weave", "rejected": "synthetic route rejection"},
        {"engine": "weave", "score": 1.0},
        {"engine": "weave", "score": 1.0, "identical_plan": 1},
    ]
    counts = run._coverage(rows, run._inputs())
    assert counts["weave"] == {
        "budget": 30,
        "unused": 27,
        "trials": 3,
        "legal": 2,
        "rejected": 1,
        "reused": 1,
    }
    assert (
        counts["abc-simple"]["unused"] == 30 and counts["abc-simple"]["rejected"] == 0
    )


@pytest.mark.skipif(
    not all(shutil.which(k) for k in ("iverilog", "vvp")),
    reason="Icarus is unavailable",
)
def test_independent_integer_spec():
    result = oracle.measure()
    assert result == json.loads((run.HERE / "oracle.json").read_bytes())
    assert result["vectors"] == 131840


def _bits(fields):
    return [
        f"{name}[{i}]" if width > 1 else name
        for name, width in fields.items()
        for i in range(width)
    ]


def test_each_native_structure_against_the_integer_spec():
    # Check every offered gate DAG before routing. The frozen physical search
    # still signs off only its group winners against an independent gold netlist.
    plan = run._inputs()
    pdk = json.loads(run.m.PDK.read_bytes())
    for top, (inputs, outputs, reference) in oracle.MODEL.items():
        _, choices = run._native(run.HERE / "rtl" / (top + ".sv"), top, plan, pdk)
        in_names, out_names = _bits(inputs), _bits(outputs)
        size = 1 << len(in_names)
        full = (1 << size) - 1
        stimuli = {}
        for i, name in enumerate(in_names):
            step = 1 << i
            stimuli[name] = (full // ((1 << step) + 1)) << step
        planes = [bytearray(size // 8) for name in out_names]
        for n in range(size):
            value = reference(*oracle._words(n, inputs))
            while value:
                bit = value & -value
                planes[bit.bit_length() - 1][n // 8] |= 1 << (n % 8)
                value -= bit
        expected = {
            k: int.from_bytes(v, "little")
            for k, v in zip(out_names, planes, strict=True)
        }
        for mode, c in choices.items():
            signals = {v: stimuli[name] for name, v in c.inputs.items()}
            signals.update({v: full if truth else 0 for v, truth in c.ties.items()})
            for v, gate in c.gates.items():
                value = full
                for arg in gate.args:
                    value &= signals[arg]
                signals[v] = value ^ full if gate.inv else value
            assert {name: signals[v] for name, v in c.outputs.items()} == expected, (
                top,
                mode,
            )
