"""Cold/no-path controls and forged receipt tests. No compiler or game is needed."""

from hashlib import sha256

import pytest

from minechip.paths import NATIVE
from tools.hybrid4 import lab_io as io, mesh_recover
from tools.hybrid4 import mesh_transaction as tx, mesh_transaction_replay as replay


def test_patch_only_applies_to_the_reviewed_copy():
    path = NATIVE / "compact.cpp"
    data = path.read_bytes()
    body = tx.patched(data)
    assert tx.source() == body and data == path.read_bytes()
    assert sha256(data.replace(b"\r\n", b"\n")).hexdigest() == tx.BASE
    assert b"checkClaims(over);" in body and b"restoreGroup(tx,*it,true,reverse);" in body
    assert b"restoreGroup(tx,i,false,reverse);" in body
    assert body.count(b'if(txPass<=1)throw runtime_error("isolated mesh ') == 2
    assert body.count(b"turn<rounds;") == data.count(b"turn<rounds;")
    with pytest.raises(ValueError, match="source version"):
        tx.patched(data + b" ")


def _turn(n, conflicts, restored=0):
    return (f"mesh-tx audit pass={n} arcs=3 claims=10 refs=13 "
            f"conflicts={conflicts} restored={restored}\n").encode()


def _restore(n=2, scope="tree", reverse=0):
    return (f"mesh-tx restore pass={n} part={scope} reverse={reverse} failed=2 "
            "size=3 installed=2 refs=14\n").encode()


def test_check_against_the_original_global_budget():
    first = _turn(1, 2)
    valid = first + _restore() + _turn(2, 1, 1) + _turn(3, 0)
    result = replay.ledger(valid, 3, 58, 0)
    assert [e["turn"] for e in result["rollbacks"]] == [2]
    assert [x["conflicts"] for x in result["passes"]] == [2, 1, 0]
    failures = [
        _restore(1) + _turn(1, 0, 1),
        valid.replace(b"installed=2", b"installed=3"),
        valid.replace(b"restored=1", b"restored=0"),
        valid.replace(b"failed=2", b"failed=3"),
        valid.replace(b"part=tree", b"part=branch"),
        valid.replace(b"part=tree", b"part=unknown"),
        valid.replace(b"reverse=0", b"reverse=1"),
        valid.replace(b"pass=3", b"pass=57"),
        valid + _turn(4, 0),
    ]
    for data in failures:
        with pytest.raises(ValueError):
            replay.ledger(data, 3, 58, 0)
    with pytest.raises(ValueError, match="truncated"):
        replay.ledger(first, 3, 58, 2)
    with pytest.raises(ValueError, match="uncharged"):
        replay.ledger(first, 3, 1, 0)


def test_real_branch_turn_and_held_conflict_are_counted():
    data = (b"".join(_turn(i, 2) for i in range(1, 9))
            + _restore(9, "branch", 1) + _turn(9, 1, 1))
    proof = replay.ledger(data, 3, 9, 1)
    assert proof["rollbacks"][0]["part"] == "branch"
    assert proof["passes"][-1]["conflicts"] == 1


def _archive(path, output, progress, code):
    path.mkdir()
    io.freeze(path / "solve.json", dict(code=code, timeout=False,
              response=mesh_recover._store(path, output, "paths.txt.gz"),
              diagnostic=mesh_recover._store(path, progress, "progress.txt.gz")), False)


def test_offline_one_arc_controls_reject_initial_rollback(tmp_path):
    inputs = replay.controls()
    good = b"mesh-tx audit pass=1 arcs=1 claims=6 refs=6 conflicts=0 restored=0\n"
    path = tmp_path / "open"
    _archive(path, b"0 1 1\n0 2 4 19 \n", good, 0)
    assert replay._control(path, "open", inputs["open"])["status"] == "ROUTED"
    bad = b"isolated mesh contact 0\n"
    path = tmp_path / "blocked"
    _archive(path, b"", bad, 1)
    assert replay._control(path, "first-blocked", inputs["first-blocked"])["status"] == "EXPECTED_REJECTION"
    path = tmp_path / "waived"
    _archive(path, b"", _restore(1) + bad, 1)
    with pytest.raises(ValueError, match="waived"):
        replay._control(path, "first-blocked", inputs["first-blocked"])
