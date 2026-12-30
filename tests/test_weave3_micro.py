"""A fast vector simulator or a single fast take cannot qualify a new wire."""

from copy import deepcopy

import pytest

from tools.quiet_host import _load, _tools
from tools.weave3_micro import dust, meter
from tools.weave3_micro.__main__ import _exclude_incomplete, summarize
from tools.weave3_micro.model import check_pair


@pytest.mark.parametrize("length", [4, 8, 12])
def test_short_link_geometry_and_contact_faults(length):
    a, b = check_pair(tuple(dust.board(length, flag, 40, width=4) for flag in (False, True)), 40)
    assert a.inputs == b.inputs and a.outputs == b.outputs
    assert a.geometry["size"] == b.geometry["size"]
    assert a.details["delay_rt"] == length // 2 + 1 and b.details["delay_rt"] == 1
    assert b.details["target_strength"] == 16 - length
    assert a.details["redproof"] == b.details["redproof"] == "PROVED"
    for q, wrong in [((2, 71, 1), "cyan_concrete"), ((2, 72, 1), "glass"),
                     ((length + 2, 72, 1), "cyan_concrete"),
                     ((length + 3, 72, 1), "repeater[facing=east,delay=1]"),
                     ((3, 72, 2), dust.WIRE)]:
        with pytest.raises(ValueError):
            dust.extract({**b.blocks, q: wrong}, b.inputs, b.outputs)
    graph, _, _ = dust.extract(b.blocks, b.inputs, b.outputs[::-1])
    with pytest.raises(ValueError, match="unproved"):
        dust._proof(graph)
    bad = deepcopy(b)
    bad.vectors[-1] = bad.vectors[0]
    with pytest.raises(ValueError, match="workloads"):
        check_pair((a, bad), 40)


def _runs():
    return [dict(take=f"w3_{i}", board=key, cycles=16, warmup=8, ticks=300,
                 elapsed_ns=elapsed, neighbor_calls=1000 if key == "A" else 800,
                 peak_per_gt=32, peak_neighbors_per_gt=40, extra_edge_pairs=0,
                 observed_delay_rt=2 if key == "A" else 1, output_edges=64,
                 host={"valid": True})
            for i, (key, elapsed) in enumerate(zip("ABBA", [1100, 800, 810, 1000], strict=True))]


def test_ten_percent_jitter_boundary_pooling_and_nonwinning_trials():
    pair = tuple(dust.board(4, flag, 25, width=4) for flag in (False, True))
    runs = _runs()
    ok = summarize(pair, runs, "ABBA")
    assert ok["valid"] and ok["passed"] and ok["boards"]["A"]["jitter"] == 0.1
    assert ok["boards"]["A"]["hz"] == 32e9 / 2100
    for change in (dict(elapsed_ns=1101), dict(host={"valid": False})):
        trial = _runs()
        trial[0].update(change)
        assert not summarize(pair, trial, "ABBA")["valid"]
    runs[1]["neighbor_calls"] = runs[2]["neighbor_calls"] = 1001
    assert not summarize(pair, runs, "ABBA")["passed"]
    runs[2]["ticks"] += 1
    with pytest.raises(ValueError, match="nonrepeatable"):
        summarize(pair, runs, "ABBA")
    with pytest.raises(ValueError, match="order"):
        summarize(pair, _runs()[::-1] + _runs()[:1], "ABBA")


def test_quiet_host_recognizes_concurrent_jobs_and_accounts_for_pid_reuse():
    for program, args in (("pytest.exe", []), ("python.exe", ["-m", "pytest"]),
                          ("dotnet.exe", ["build"]), ("javaw.exe", []), ("gcc", [])):
        assert _tools(program, [program, *args])
    assert not _tools("python.exe", ["python.exe", "editor.py"])
    assert _tools("bundle-7za.exe", []) and _tools("7za.exe", [])
    assert _load((1, {(1, 2): 10, (2, 3): 8}), (3, {(1, 2): 11, (2, 4): 200})) == (0.5, 0.5)


def test_resume_never_splices_disjoint_campaigns(tmp_path):
    complete = {f"ABBA_0_{i}{key}": str(i) for i, key in enumerate("ABBA")}
    partial = {**complete, "BAAB_0_0B": "session-one"}
    manifest = tmp_path / "takes.json"
    _exclude_incomplete(tmp_path, manifest, partial)
    assert partial == complete and "session-one" not in manifest.read_text()
    excluded, = tmp_path.glob("interrupted-*.json")
    assert "session-one" in excluded.read_text()


def test_readback_rejects_correct_material_with_rotated_receiver(tmp_path):
    b = dust.board(8, True, 20, width=2)
    rows = []
    for q, raw in b.blocks.items():
        kind, sep, attrs = raw.partition("[")
        rows.append(f"{q[0]}, {q[1]}, {q[2]} Block{{minecraft:{kind}}}{sep}{attrs}")
    path = tmp_path / "readback.txt"
    text = "\n".join(rows)
    path.write_text(text)
    meter._readback(path, b)
    path.write_text(text.replace("facing=west,delay", "facing=east,delay"))
    with pytest.raises(ValueError, match="misdirected"):
        meter._readback(path, b)
