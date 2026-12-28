"""Check the serial physical comparison without invoking the game or a placement search."""

from __future__ import annotations

import itertools
import json
import shutil
from collections import Counter
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from benchmarks.mapping import adapter
from benchmarks.mapping import run as bench
from rededa import fabric, formal, gold, patterns

DATA = bench.HERE / "data"


def net(gates, outputs, inputs=None):
    return SimpleNamespace(
        inputs=inputs or {"a": 2, "b": 3}, outputs=outputs, gates=gates
    )


def evaluate(circuit, values):
    signals = {
        **circuit.ties,
        **{k: values[name] for name, k in circuit.inputs.items()},
    }
    for k, g in circuit.gates.items():
        signals[k] = int(all(signals[x] for x in g.args) != g.inv)
    return {name: signals[k] for name, k in circuit.outputs.items()}


def test_binary_baseline_keeps_every_gate_and_explicit_inverter():
    g = net(
        [(38, "NAND", (2, 3)), (41, "NOT", (38,)), (16, "AND", (2, "1"))],
        {"n": 38, "p": 41, "a_copy": 16, "zero": "0"},
    )
    c = adapter.direct(g)
    assert [x.kind for x in c.gates.values()] == ["NAND", "INV", "AND"]
    assert c.ties == {0: 0, 1: 1}
    reordered = adapter.canonical(c, g, 6)
    for a, b in itertools.product((0, 1), repeat=2):
        expected = {"n": 1 - (a & b), "p": a & b, "a_copy": a, "zero": 0}
        assert evaluate(c, {"a": a, "b": b}) == expected
        assert evaluate(reordered, {"a": a, "b": b}) == expected


@pytest.mark.parametrize("op", list(gold._PINS))
def test_simple_cell_expansion_against_every_truth_table(op):
    inputs = {name: i + 2 for i, name in enumerate(gold._PINS[op])}
    abc = net([(80, op, tuple(inputs.values()))], {"y": 80}, inputs)
    graph = adapter.graph(abc)
    for mode in ("factor", "sop", "parity", "cut3", "cut4d"):
        c = adapter.canonical(fabric.cover(graph, mode, 6), abc, 6)
        for bits in itertools.product((False, True), repeat=len(inputs)):
            value = int(formal._gold_gate(patterns.Bool, op, bits))
            assert evaluate(c, dict(zip(inputs, bits, strict=True))) == {"y": value}


def test_unknown_constants_and_incompatible_abc_library_fail_closed():
    undefined = net([], {"y": "x"})
    for routine in (adapter.graph, adapter.direct):
        with pytest.raises(ValueError, match="undefined"):
            routine(undefined)
    unsupported = net([(21, "MUX", (2, 3, 2))], {"y": 21})
    with pytest.raises(ValueError, match="AND,NAND"):
        adapter.direct(unsupported)
    with pytest.raises(ValueError, match="interface"):
        adapter.canonical(fabric.Circuit({}, {}, "clk"), unsupported, 6)


def test_canonical_order_ignores_tool_internal_ids_and_retains_duplicates():
    a = net(
        [(5, "AND", (2, 3)), (6, "NOT", (2,)), (7, "AND", (2, 3)), (8, "NAND", (5, 6))],
        {"r": 8, "s": 7},
    )
    b = net(
        [
            (13, "NOT", (22,)),
            (14, "AND", (31, 22)),
            (15, "AND", (22, 31)),
            (16, "NAND", (13, 14)),
        ],
        {"s": 15, "r": 16},
        {"b": 31, "a": 22},
    )
    c, d = [adapter.canonical(adapter.direct(v), a, 6) for v in (a, b)]
    assert c == d and len(c.gates) == 4
    with pytest.raises(ValueError, match="fanin"):
        adapter.canonical(c, a, 1)


def test_identical_plans_share_only_physical_work(monkeypatch):
    c = adapter.direct(net([(10, "NAND", (2, 3))], {"y": 10}))
    calls = []

    def measure(top, plan, side, pdk):
        calls.append((top, side))
        if side is None:
            raise ValueError("rejected matrix")
        return {"score": 1.0, "volume": 100, "delay_rt": 2, "blocks": 20}, None, None

    monkeypatch.setattr(bench, "_route", measure)
    trials = bench.search(
        "fixture", {"weave": {"one": c}, "abc-simple": {"two": c}}, {}
    )
    assert len(trials) == 12
    assert calls == [("fixture", s) for s in bench._grids(2, 1)]
    assert sum("rejected" in r for r in trials) == 4
    for name in ("weave", "abc-simple"):
        assert bench._select(trials, name)["score"] == 1
        assert {r["schedule"] for r in trials if r["engine"] == name} == {
            "early",
            "late",
        }


@pytest.mark.skipif(not shutil.which("yosys"), reason="needs Yosys + ABC")
def test_true_abc_and_native_paths_have_the_same_function(tmp_path):
    pdk = json.loads(bench.PDK.read_text(encoding="utf8"))
    variants, info = adapter.variants(
        bench.CASES["full_adder"], "full_adder", tmp_path, pdk
    )
    assert tuple(variants) == bench.GROUPS
    assert variants["weave"].keys() == variants["abc-simple"].keys()
    assert "XOR" in info["abc_cells"]["simple"] or "AND" in info["abc_cells"]["simple"]
    assert set(info["abc_cells"]["binary"]) <= {"NOT", "AND", "NAND", "BUF"}
    for covers in variants.values():
        for circuit in covers.values():
            for a, b, cin in itertools.product((0, 1), repeat=3):
                total = a + b + cin
                got = evaluate(circuit, {"a": a, "b": b, "cin": cin})
                assert got == {"sum": total & 1, "cout": total >> 1}


def test_published_comparison_replays_every_winning_physical_graph():
    summary = bench.verify(DATA)
    assert list(summary["cases"]) == list(bench.CASES)
    with ZipFile(DATA / "evidence.zip") as z:
        for top in bench.CASES:
            rows = json.loads(z.read(f"{top}/search.json"))
            profile = Counter((r["engine"], r["schedule"], r["grid"]) for r in rows)
            assert len(rows) == 72
            assert len([r for r in rows if r.get("selected")]) == 3
            for engine in bench.GROUPS:
                row = bench._select(rows, engine)
                assert row["formal"] == "PROVED" and row["max_dust"] == 0
                assert row["x"] * row["z"] == row["area"]
                assert row["height"] * row["area"] == row["volume"]
                for sched in ("early", "late"):
                    grids = {
                        g: n
                        for (e, s, g), n in profile.items()
                        if (e, s) == (engine, sched)
                    }
                    assert None in grids and len(grids) == 3
                    assert set(grids.values()) == (
                        {2} if engine == "abc-binary" else {5}
                    )
            assert (
                bench._select(rows, "weave")["contacts"]
                == bench._select(rows, "abc-simple")["contacts"]
            )
        assert not any(
            path.endswith((".mca", ".mcfunction", "level.dat")) for path in z.namelist()
        )


def test_altered_geometry_fails_even_if_outer_zip_hash_is_updated(tmp_path):
    source = DATA / "evidence.zip"
    new = tmp_path / "evidence.zip"
    target = "full_adder/weave/layout.json"
    with ZipFile(source) as original, ZipFile(new, "w") as dest:
        for name in original.namelist():
            body = original.read(name)
            if name == target:
                data = json.loads(body)
                pin = next(iter(data["inputs"].values()))
                data["blocks"] = [p for p in data["blocks"] if p[:3] != pin]
                body = json.dumps(data).encode()
            dest.writestr(name, body)
    summary = json.loads((DATA / "summary.json").read_text(encoding="utf8"))
    summary["archive_sha256"] = bench._sha(new.read_bytes())
    bench._json(tmp_path / "summary.json", summary)
    shutil.copyfile(DATA / "results.csv", tmp_path / "results.csv")
    with pytest.raises(ValueError):
        bench.verify(tmp_path)
