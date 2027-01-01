"""Portable raw evidence must survive byte splitting without content changes."""

from pathlib import Path
from zipfile import ZipFile

import pytest

from tools import pico_trials as trials
from tools.distribute import source_omit


def test_raw_trial_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(trials, "PART", 64)
    target = tmp_path / "take-0.zip"
    raw = b"\xef\xbb\xbfgt,start_ns\r\n" + b"1,30323\r\n" * 21
    for name in trials.RAW:
        (tmp_path / name).write_bytes(raw)
    trials._archive(tmp_path, target, {"paths": 42})
    dest = tmp_path / "read"
    dest.mkdir()
    assert trials._unpack(target, dest) == {"paths": 42}
    assert all((dest / name).read_bytes() == raw for name in trials.RAW)
    with ZipFile(target, "a") as z:
        z.writestr("../extra", b"unsafe")
    dest = tmp_path / "bad"
    dest.mkdir()
    with pytest.raises(ValueError, match="unexpected trial member"):
        trials._unpack(target, dest)
    assert not (tmp_path / "extra").exists()


def test_only_fixed_trial_names_can_enter_a_portable_export():
    parent = Path("benchmarks/wallclock/picorv32/compact")
    assert source_omit(parent / "take-3.zip")
    assert not source_omit(parent.parent / "weave4/take-3.zip")
    assert source_omit(parent / "take-4.zip")
    assert source_omit(parent / "world.zip")
    assert source_omit(parent / "other" / "take-1.zip")


def test_missing_trials_do_not_become_a_speedup():
    with pytest.raises(ValueError, match="unmatched takes"):
        trials._takes({"before": {"sustained": {"takes": []}}})


def test_interconnect_selection_preserves_geometry_and_pin_order():
    raw = dict(keys=[[1, 2, 3, 4, 1]], sites={"q": [2, 0]},
               ingress={"keys": [[0, 1, 2, 3, 0]]}, fast_trunk=False, return_path="column")
    fast = dict(raw, fast_trunk=True, return_path="critical")
    placement = trials.placement_digest(raw)
    assert trials.placement_digest(fast) == placement
    assert trials.placement_digest(dict(fast, sites={"q": [4, 0]})) != placement
    assert trials.placement_digest(dict(fast, ingress={"keys": [[0, 1, 2, 4, 0]]})) != placement
    a = dict(placement_sha256=placement, pin_map_sha256="same", chunks=398, fast_trunk=False,
             wall_returns=0, rail_blocks=0, route_sha256="a")
    b = dict(a, fast_trunk=True, rail_blocks=131, wall_returns=17, route_sha256="b")
    pick = dict(matched_route=True, winner="B", selected_route_sha256="b")
    result = dict(before=a, after=b, decision=pick)
    trials.check_selection(result)
    for key, value in (("placement_sha256", "new"), ("pin_map_sha256", "moved"), ("chunks", 399),
                       ("fast_trunk", False), ("rail_blocks", 0), ("route_sha256", "a")):
        with pytest.raises(ValueError, match="different die"):
            trials.check_selection(dict(result, after=dict(b, **{key: value})))


def test_measured_choice_uses_elapsed_time_not_period_or_average_peak():
    from rededa.synth.wallclock import measured_choice
    from examples.picorv32.compare_compact import summarize

    def observed(variant, period, nanoseconds, peak):
        return summarize([
            dict(board=variant, order=i, period_gt=period, ticks=period * 240, edges=240,
                 elapsed_ns=nanoseconds, mode="oscillator", segments=2, peak=value,
                 changes=3000, neighbor_calls=8000)
            for i, value in zip((0, 3) if variant == "A" else (1, 2), (1, peak), strict=True)
        ])

    baseline = observed("A", 220, 120_000_000_000, 20)
    slow = observed("B", 100, 140_000_000_000, 10)
    fast = observed("B", 300, 96_000_000_000, 21)
    assert measured_choice(baseline, slow, 20)["winner"] == "A"
    assert measured_choice(baseline, fast, 20)["winner"] == "A"
    assert measured_choice(baseline, fast, 21)["faster_within_budget"]
    assert measured_choice(baseline, fast, 19)["winner"] is None
    fast["takes"][0]["edges"] = 239
    with pytest.raises(ValueError, match="incomplete"):
        measured_choice(baseline, fast, 25)
