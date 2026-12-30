"""Reject source substitutions and option overrides in archived cold runs."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from minechip.paths import ROOT
from tools import weave3_sources
from tools.weave3_sources import check_sources


ARCHIVE = ROOT / "benchmarks/wallclock/picorv32/weave3/cold"


def _receipts():
    for row in json.loads((ARCHIVE / "cold.json").read_bytes()):
        folder = ARCHIVE / row["top"]
        signed = json.loads((folder / "signoff.json").read_bytes())
        recipe = json.loads((folder / "recipe.json").read_bytes())
        yield row, signed, recipe


def test_portable_sources_cover_each_cold_family_without_running_the_compiler(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("cold evidence replay must not launch the compiler")

    monkeypatch.setattr(weave3_sources.weave, "build", forbidden)
    monkeypatch.setattr(weave3_sources.optimize, "search", forbidden)
    seen = set()
    for row, signed, recipe in _receipts():
        check_sources(row, signed, recipe)
        seen.add(row["family"])
    assert len(seen) >= 5


def test_same_top_with_changed_source_bytes_is_not_the_original_trial(monkeypatch, tmp_path):
    row, signed, recipe = next(_receipts())
    path = Path(row["inputs"][0])
    other = tmp_path / path
    other.parent.mkdir(parents=True)
    other.write_bytes((ROOT / path).read_bytes() + b"\n// identical behavior\n")
    monkeypatch.setattr(weave3_sources, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="changed cold RTL input"):
        check_sources(row, signed, recipe)


def test_macro_model_and_phase_source_are_bound_independently():
    row, signed, recipe = next(item for item in _receipts() if item[1].get("macros"))
    signed["bindings"]["memory-models.v"] = signed["bindings"]["formal/gold.sv"]
    with pytest.raises(ValueError, match="memory model"):
        check_sources(row, signed, recipe)
    row, signed, recipe = next(item for item in _receipts() if item[1].get("phase"))
    signed["phase"]["sources"].reverse()
    with pytest.raises(ValueError, match="phase projection"):
        check_sources(row, signed, recipe)


def test_stock_process_and_all_physical_options_are_checked():
    row, signed, recipe = next(item for item in _receipts() if item[1].get("distributed_io"))
    for key, value in (
        ("seed", recipe["physical"]["seed"] + 1),
        ("iters", recipe["physical"]["iters"] + 1),
        ("max_peak_per_gt", None),
        ("objective", "compact"),
        ("clock_gating", 0),
        ("custom_switch", True),
    ):
        broken = deepcopy(recipe)
        broken["physical"][key] = value
        with pytest.raises(ValueError, match="non-default cold recipe"):
            check_sources(row, signed, broken)
    for key, value in (("auto_edges", 5), ("parameters", {"WIDTH": 8}), ("defines", ["DEBUG"])):
        with pytest.raises(ValueError, match="non-default cold recipe"):
            check_sources(row, signed, dict(recipe, **{key: value}))
    signed["constraints"]["requested_process_sha256"] = "changed"
    with pytest.raises(ValueError, match="non-default cold process"):
        check_sources(row, signed, recipe)


def test_staged_proof_dependencies_must_match_the_ordered_input_units():
    row, signed, recipe = next(item for item in _receipts() if len(item[0]["inputs"]) > 1)
    proof = signed["bindings"]
    proof["formal/gold.sv"], proof["formal/gold_1.sv"] = (
        proof["formal/gold_1.sv"], proof["formal/gold.sv"])
    with pytest.raises(ValueError, match="cold proof source"):
        check_sources(row, signed, recipe)


@pytest.mark.parametrize("name", ["formal/gold.recipe.json", "constraints.json", "process.json"])
def test_the_signed_parameter_and_process_files_are_not_interchangeable(name):
    row, signed, recipe = next(_receipts())
    signed["bindings"][name] = signed["bindings"]["recipe.json"]
    with pytest.raises(ValueError, match="changed cold"):
        check_sources(row, signed, recipe)
