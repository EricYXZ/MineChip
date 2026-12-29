"""Exhaustive small strength paths, symbolic mux and closed-loop retention."""

from itertools import product
import json
from pathlib import Path

import pytest

from minechip import hexboard
from rededa import delivery
from rededa.frontend import hex as h
from rededa.pnr.hex import build
from rededa.verify.hex import Extracted

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/hex"


def source(kind):
    return json.loads((EXAMPLES / f"hex_{kind}.json").read_bytes())


@pytest.mark.parametrize("op", h.BINARY)
def test_every_fixed_level_and_every_analog_pair(op):
    spec = source("add")
    for b in [*range(16), "b"]:
        spec["stages"] = [dict(op=op, arg=b)]
        network = Extracted(build(spec))
        for a, j in product(range(16), range(16) if b == "b" else (b,)):
            values = {"a": a, "b": j} if b == "b" else {"a": a}
            expected = h.evaluate(spec, values, 0)
            assert network.settle(values, 0)[:2] == expected
        assert not any("level=7" in block for block in network.model.cells.values())


def test_input_calibration_requires_only_full_stacks_and_a_remainder():
    for i in range(16):
        n = h.stones(i)
        assert (min(15, 1 + (n * 14) // 1728) if n else 0) == i and 0 <= n <= 1728


@pytest.mark.parametrize(
    "kind", ["add", "sub", "ge", "compare", "hold", "decode", "mux", "display"]
)
def test_build_evidence_and_independent_replay(tmp_path, kind):
    spec = source(kind)
    out = tmp_path / "chip"
    r = hexboard.compile_board(spec, out)
    assert r["formal"]["status"] == "PROVED"
    assert r["game"]["status"] == "NOT_RUN"
    assert "redstone_wire" not in r["materials"]
    assert r["predicted"]["scope"] == "offline-prediction"
    assert r["predicted"]["pending"] == 0
    board, signals, _ = hexboard.verify(out)
    assert len(signals) == r["probes"]
    assert (
        sum(line.startswith("barrel ") for line in (out / "test.txt").read_text().splitlines())
        == r["materials"]["barrel"]
    )
    assert "hexout" in (out / "test.txt").read_text()
    if kind == "mux":
        assert r["formal"]["data_bits"] == 68
        for i in range(16):
            assert {v["observed"] for v in board.cases if v["drive"][0] == format(i, "x")} == set(
                "0123456789abcdef"
            )
    if kind == "decode":
        assert all(
            v["observed"].count("f") == 1 and v["observed"].index("f") == int(v["drive"], 16)
            for v in board.cases
        )
    if board.retained:
        assert board.cases[-1]["probes"] != board.cases[0]["probes"]
    assert delivery.audit(out)["state"] == "parked-layout"
    with pytest.raises(ValueError, match="qualified"):
        hexboard.verify(out, published=True)


def test_hold_open_overwrite_and_closed_disturbance(tmp_path):
    out = tmp_path / "hold"
    hexboard.compile_board(source("hold"), out)
    for q in range(16):
        samples = hexboard.simulate(
            out, [{"a": 12}, {"write": 1}, {"a": 3}, {"write": 0}, {"a": 15}], q, gt=True
        )
        assert [s["outputs"]["y"] for s in samples["samples"]] == [q, 12, 3, 3, 3]
        assert samples["transient"]["final"]["stored"] == 3
    with pytest.raises(ValueError, match="close the latch"):
        hexboard.simulate(out, [{"a": 4, "write": 1}, {"a": 15, "write": 0}])
    for values in ({"a": 16}, {"a": False}, {"invalid": 0}, {"write": 2}):
        with pytest.raises(ValueError):
            hexboard.simulate(out, values)


def test_rotated_output_entities_and_stable_cold_calibration(tmp_path):
    out = tmp_path / "chip"
    hexboard.compile_board(source("add"), out)
    for angle in (90, 180, 270):
        dest = tmp_path / str(angle)
        record = delivery.export(
            out,
            dest=dest,
            rotate=angle,
            target_version="1.20.4",
            replace=["cyan_concrete=gray_wool"],
        )
        assert record["transform_lvs"]["status"] == "PASS"
        assert record["block_entities"] == 11
        assert delivery.audit(out, dest) == record


@pytest.mark.parametrize(
    "file",
    [
        "test.txt",
        "input.sv",
        "place.mcfunction",
        "physical.json",
        "layout.json",
        "formal/equivalence.json",
        "formal/rtl/gold.sv",
    ],
)
def test_no_laundering_by_rehashing_tampered_device_files(tmp_path, file):
    from rededa.verify.device_lab import digest

    out = tmp_path / "out"
    hexboard.compile_board(source("sub"), out)
    f = out / file
    if f.suffix == ".json":
        data = json.loads(f.read_bytes())
        if file == "layout.json":
            data["blocks"][1][3] = "glass"
        elif file == "physical.json":
            data["strength"][0]["pos"][0] += 1
        else:
            data["status"] = "UNKNOWN"
        f.write_text(json.dumps(data))
    else:
        f.write_bytes(f.read_bytes() + b"\n// modified\n")
    seal = json.loads((out / "closure.json").read_bytes())
    seal["files"][file] = digest(f)
    (out / "closure.json").write_text(json.dumps(seal))
    with pytest.raises(ValueError):
        hexboard.verify(out)


def test_rejects_malformed_unbound_and_damaged_paths():
    for stage in [
        {"op": "other"},
        {"op": "add", "arg": "a"},
        {"op": "ge", "arg": 16},
        {"op": "mux16", "data": ["d"] * 16},
        {"op": "sub", "arg": True},
    ]:
        with pytest.raises(ValueError):
            build({**source("sub"), "stages": [stage]})
    layout = build(source("hold"))
    pos = layout["latch"]["write"]
    blocks = {tuple(b[:3]): b[3] for b in layout["blocks"]}
    for p, state in [
        (pos, "comparator[facing=east]"),
        ((pos[0], pos[1] - 1, pos[2]), "air"),
        (layout["inputs"]["a"], "redstone_block"),
    ]:
        with pytest.raises(ValueError):
            Extracted(layout, {**blocks, p: state})
