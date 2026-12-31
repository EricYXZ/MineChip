"""Negative compiler receipts do not qualify the diagnostic reconstruction."""

import json

import pytest

from test_hybrid_lvs_package import demo, _split_bank
from tools.hybrid4 import outlet_reject as reject
from tools.weave3_micro.meter import digest


def test_physical_refusal_requires_a_blocked_suffix():
    item = reject.obstruction(_split_bank())
    assert (item["prefix"], item["pending"]) == (1, 2)
    assert item["reason"].startswith("no output escape from ")
    with pytest.raises(ValueError, match="expected a failed single-face escape"):
        reject.obstruction(demo())


def test_partial_attempt_cannot_be_replaced_by_successful_run(tmp_path):
    root = tmp_path / "source"
    run = root / "compile/candidate-001"
    die = run / "die"
    (die / "packaged").mkdir(parents=True)
    (root / "steps").mkdir()

    def put(path, item):
        path.write_text(json.dumps(item), encoding="utf8")

    put(root / "contract.json", dict(base=reject.io.BASE, design={}, hash_seeds=[200]))
    put(root / "steps/compile-failed.json", dict(
        stage="compile", kind="CalledProcessError", contract=digest(root / "contract.json"),
    ))
    put(root / "compile/selection.json", dict(design={}, hash_seed=200))
    put(run / "host.json", {"valid": False})
    put(die / "layout.json", demo())
    put(die / "signoff.json", dict(bindings={"layout.json": digest(die / "layout.json")}))
    assert reject._source(root)[0] == die
    put(die / "layout.json", {})
    with pytest.raises(ValueError, match="altered bare"):
        reject._source(root)
    put(die / "packaged/signoff.json", {})
    with pytest.raises(ValueError, match="already signed"):
        reject._source(root)
    put(run / "host.json", {"valid": True})
    with pytest.raises(ValueError, match="admitted host"):
        reject._source(root)
    put(root / "compile/compile.json", {})
    with pytest.raises(ValueError, match="not a rejected compile"):
        reject._source(root)
