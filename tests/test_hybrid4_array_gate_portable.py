"""Small archive controls covering every prefix, aborted launch, and missing child."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tools.hybrid4 import array_gate_portable as portable, array_qualification_gate as gate
from tools.hybrid4 import array_qualification_meter as timing, lab_io as io
from tools.weave3_micro.meter import digest


def _raw(path, tag, *, stage=None, failure=False, prior=None):
    path.mkdir(parents=True)
    launch = dict(take=f"hy4_{tag}_{'a' * 16}", source=prior, raw_sha256={})
    if failure:
        launch["launch_error"] = "stopped during capture"
    else:
        names = {io.ALIASES.get(k, k) for k in io.STANDARD} | {"host.json", "lifecycle.txt"}
        if stage is not None:
            names.update(("anvil.json", "levels.csv"))
            if stage:
                names.add("reload.txt")
        for k in names:
            (path / k).write_text("raw", encoding="ascii")
    io.freeze(path / "launch.json", launch, False)
    return io.hashes(path)


def _broken_cold(root, side, n):
    path = root / f"cold-{side}-001"
    path.mkdir()
    io.freeze(path / "header.json", {"config": {}}, False)
    rows = []
    for k in range(n):
        raw = _raw(path / f"stage{k}", f"qualification_{side}_{k}", stage=k)
        rows.append(dict(stage=k, hashes=raw, saved={"region": str(k)}, status="PASS"))
    tail = _raw(
        path / f"stage{n}",
        f"qualification_{side}_{n}",
        stage=n,
        failure=True,
        prior=rows[-1]["saved"] if rows else None,
    )
    io.freeze(
        path / "failed.json",
        dict(
            stage=n,
            status="FAILED",
            completed=rows,
            captured=tail,
            reason="stopped during capture",
            progress=None,
        ),
        False,
    )
    return path


@pytest.mark.parametrize("stage", range(4))
@pytest.mark.parametrize("side", ("A", "B"))
def test_each_cold_failure_preserves_prior_verified_rounds(tmp_path, monkeypatch, stage, side):
    root = _broken_cold(tmp_path, side, stage)
    report = portable._cold_shape(root)
    assert report["complete"] == stage and report["failure"] is True
    captured = io.read(root / "failed.json")
    checked = []
    monkeypatch.setattr(portable.cold, "_stage", lambda *a: (None, None, None))
    monkeypatch.setattr(portable.chain, "reader", lambda *a: object())

    def replay(*args):
        n = args[-2]
        checked.append(n)
        return captured["completed"][n]

    monkeypatch.setattr(portable.chain, "_verify", replay)
    result = portable._failed_cold(
        root, SimpleNamespace(side=side, fixture=None), None, [[], [], [], []]
    )
    assert checked == list(range(stage))
    assert result["terminal"] == "recorded launcher error"
    assert result["verified_prefix"] == stage
    (root / f"stage{stage}").rename(tmp_path / "lost")
    with pytest.raises(ValueError, match="missing failed cold trial"):
        portable._cold_shape(root)


def test_missing_previous_stage_and_post_failure_stage_are_both_rejected(tmp_path):
    path = _broken_cold(tmp_path, "A", 2)
    (path / "stage3").mkdir()
    with pytest.raises(ValueError, match="unreported trial"):
        portable._cold_shape(path)
    (path / "stage3").rename(tmp_path / "extra")
    (path / "stage1").rename(tmp_path / "absent")
    with pytest.raises(ValueError, match="unreported trial"):
        portable._cold_shape(path)


def _broken_group(parent, order, bad):
    path = parent / (order + "-001")
    path.mkdir()
    for i, side in enumerate(order[: bad + 1]):
        name = f"{i}{side}"
        _raw(path / name, f"{path.name}_{name}", failure=i == bad)
    io.freeze(
        path / "failed.json",
        dict(
            kind="RuntimeError",
            reason="stopped during capture",
            group=path.name,
            files=timing._records(path),
        ),
        False,
    )
    return path


@pytest.mark.parametrize("order", ("ABBA", "BAAB"))
@pytest.mark.parametrize("bad", range(4))
def test_interrupted_order_preserves_every_trial_and_terminal_evidence(
    tmp_path, monkeypatch, order, bad
):
    path = _broken_group(tmp_path, order, bad)
    result = portable._group_shape(path)
    assert result["attempted"] == bad + 1 and result["status"] == "FAILED"
    checked = []
    monkeypatch.setattr(timing, "prepare", lambda pair, phases: ({}, {}))

    def verify(src, label, trials):
        checked.append((src.name, label))
        return {}

    monkeypatch.setattr(portable, "_timed_row", verify)
    row = portable._failed_group(path, (), (), datetime.now(timezone.utc), set())
    assert row["verified_prefix"] == bad
    assert row["terminal"] == "recorded launcher error"
    assert checked == [(f"{i}{label}", label) for i, label in enumerate(order[:bad])]
    (path / f"{bad}{order[bad]}").rename(tmp_path / "absent")
    with pytest.raises(ValueError, match="changed failed group"):
        portable._group_shape(path)


def test_missing_early_trial_cannot_be_hidden_by_a_new_hash_map(tmp_path):
    path = _broken_group(tmp_path, "BAAB", 3)
    (path / "1A").rename(tmp_path / "absent")
    record = io.read(path / "failed.json")
    record["files"] = timing._records(path)
    io.save(path / "failed.json", record)
    with pytest.raises(ValueError, match="missing, skipped or reordered"):
        portable._group_shape(path)


def _group(path, valid):
    order = path.name[:4]
    path.mkdir()
    rows = []
    for i, side in enumerate(order):
        tag = f"{i}{side}"
        hashes = _raw(path / tag, f"{path.name}_{tag}")
        rows.append(dict(board=side, hashes=hashes))
    io.freeze(
        path / "result.json",
        dict(id=path.name, order=order, valid=valid, runs=rows, gates=dict(no_extra_edges=True)),
        False,
    )
    return dict(id=path.name, valid=valid, raw_receipt_sha256=digest(path / "result.json"))


def test_invalid_groups_are_not_discarded_before_a_later_failure(tmp_path):
    trials = tmp_path / "timing"
    trials.mkdir()
    groups = [_group(trials / "ABBA-001", False), _group(trials / "ABBA-002", True)]
    failure = _broken_group(trials, "BAAB", 2)
    io.freeze(trials / "header.json", {}, False)
    io.freeze(
        trials / "result.json",
        dict(
            status="FAILED", scored=False, groups=groups, failure=io.read(failure / "failed.json")
        ),
        False,
    )
    records = portable._series(trials)
    assert [entry["status"] for entry in records] == ["INVALID", "VALID", "FAILED"]
    (trials / "ABBA-001/2B").rename(tmp_path / "absent")
    with pytest.raises(ValueError, match="missing, skipped or reordered"):
        portable._series(trials)


def _selection(path):
    path.mkdir()
    (path / "source/proof").mkdir(parents=True)
    (path / "source/review/inputs").mkdir(parents=True)
    io.freeze(path / "selection.json", dict(format=gate.FORMAT, kind="file"), False)
    for name in ("result.json", "inputs.json"):
        io.freeze(path / "source/review" / name, {}, False)
    (path / "source/review/inputs/first.bin.gz").write_bytes(b"first")
    (path / "source/proof/masked.trace").write_bytes(b"physical")
    return path


def test_external_index_covers_every_nested_raw_and_proof_path(tmp_path):
    root = _selection(tmp_path / "root")
    sidecar = tmp_path / "outside.json"
    first = portable.seal(root, sidecar)
    assert "source/proof/masked.trace" in first["files"]
    assert "source/review/inputs/first.bin.gz" in first["files"]
    assert "source/review/inputs" in first["directories"]
    with pytest.raises(ValueError, match="outside"):
        portable.seal(root, root / "index.json")
    with pytest.raises(ValueError, match="outside"):
        portable.seal(root, sidecar)
    moved = tmp_path / "offline"
    root.rename(moved)
    assert first == portable.inventory(moved)
    (moved / "source/proof/masked.trace").write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed outside.json"):
        portable.replay(moved, sidecar)
    with pytest.raises(ValueError, match="unexpected portable index"):
        portable.replay(moved, sidecar, expected_sha256="0" * 64)


def test_unreported_jvm_or_world_is_rejected(tmp_path):
    root = _selection(tmp_path / "root")
    (root / "old-ABBA").mkdir()
    with pytest.raises(ValueError, match="unreported trial"):
        portable.inventory(root)
    (root / "old-ABBA").rename(tmp_path / "unused")
    (root / "source/proof/level.dat").write_bytes(b"not evidence")
    with pytest.raises(ValueError, match="unknown gate file"):
        portable.inventory(root)


def test_failed_preparation_is_authenticatable_but_never_admitted(tmp_path):
    root = tmp_path / "preparation"
    root.mkdir()
    io.freeze(
        root / "preparation-failed.json",
        dict(scored=False, kind="ValueError", reason="unbound raw input"),
        False,
    )
    index = tmp_path / "failure.json"
    portable.seal(root, index)
    result = portable.replay(root, index)
    assert result["verdict"] == "FAILED" and result["admission"] == "DEFER"
    assert result["scored"] is False and not result["cold"] and not result["crossover"]
    io.freeze(root / "selection.json", {}, False)
    with pytest.raises(ValueError, match="unreported trial"):
        portable.inventory(root)
