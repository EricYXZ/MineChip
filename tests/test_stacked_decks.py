"""Timing reserve, physical macro heights and immutable checkpoint publication."""

import json
from types import SimpleNamespace

import pytest

from examples.picorv32 import refine_die
from rededa import fabric
from rededa.pnr import checkpoint, cluster_timing, near_bank, near_place


def _decks(depth=11):
    banks = {
        "reg": near_place.Region(
            "reg", 0, -36, 158, near_bank.plan(range(1, 32), 32, 1, q_y=-36)
        ),
        "ram": near_place.Region(
            "ram", 148, -40, 242, near_bank.plan(range(8), 32, 4, q_y=-40)
        ),
    }
    return SimpleNamespace(
        areas=banks, compact_decks=True, stacked=True,
        ingress=SimpleNamespace(plan=SimpleNamespace(depth=depth)),
    )


@pytest.mark.parametrize("depth", [9, 11, 13])
def test_aligned_bank_sockets_follow_real_ingress_depth(depth):
    p = _decks(depth)
    assert near_place.bank_floor(p) == -48
    assert near_place.ingress_drop(p) == 4 * depth + 50
    top = 4 * depth - near_place.ingress_drop(p)
    for area in p.areas.values():
        lift = near_place.macro_lift(p, area)
        assert area.y + lift == -16
        for pin, (_, y, _) in area.spec.inputs.items():
            if pin == "clk":
                assert y + lift - top == 2
            else:
                assert y + lift - top >= 2 and (y + lift - top) % 4 == 2
    p.sites = {"q": (140, 106)}
    p.grid = (160, 152)
    p.left = {}
    p.plan = SimpleNamespace(c=SimpleNamespace(
        inputs={}, partition=SimpleNamespace(toggles=tuple(range(6))),
        ingress=SimpleNamespace(inputs={})))
    p.toggle_sites = near_place._toggle_sites(p)
    for index in range(len(p.toggle_sites)):
        _, q, _ = near_place.toggle_position(p, index)
        turn = q + near_place.toggle_lift(p) - 4
        assert turn - top >= 4 and (turn - top) % 4 == 0


def test_router_margin_is_never_a_physical_parameter():
    p = _decks()
    for reserve in [8, 4, 0]:
        projected = cluster_timing.reserve_vertical(p, reserve)
        assert projected.vertical_reserve == reserve
        assert near_place.ingress_drop(projected) == near_place.ingress_drop(p) == 94
        assert not hasattr(p, "vertical_reserve")
    for invalid in [-4, 2, True, 4.0]:
        with pytest.raises(ValueError, match="four-block"):
            cluster_timing.reserve_vertical(p, invalid)
    # The physical elevation depends only on actual sockets and depth.
    del p.stacked, p.compact_decks
    assert near_place.ingress_drop(p) == 94
    assert {area.y + near_place.macro_lift(p, area) for area in p.areas.values()} == {-16}


def _clustered_record():
    return dict(
        format="weave/channel-1", schedule="clustered", mapper="compact", grid=[153, 149, 27],
        front=False, buried=True, stacked=True, distributed_io=True, compact_decks=True,
        fast_trunk=True, padding=1,
        ingress=dict(format="weave/channel-1", grid=[153, 149, 0], padding=0, sites={}),
    )


def test_replay_validates_copper_names_before_mapping(tmp_path):
    path = tmp_path / "route.json"
    data = _clustered_record()
    path.write_text(json.dumps(data))
    assert "toggles" not in checkpoint.settings(path)
    for names in ([], ["counter"], [f"counter[{i}]" for i in range(6)]):
        path.write_text(json.dumps(dict(data, toggles=names)))
        assert checkpoint.settings(path)["toggles"] == names
    for bad in (
        None, 1, True, "counter", {}, [None], [1], [""], [[]], [{}],
        ["counter", "counter"], [f"counter[{i}]" for i in range(data["grid"][0] + 1)],
    ):
        path.write_text(json.dumps(dict(data, toggles=bad)))
        with pytest.raises(ValueError, match="checkpoint toggles"):
            checkpoint.settings(path)


def test_replay_rejects_nonphysical_stacking(tmp_path):
    data = _clustered_record()
    path = tmp_path / "route.json"
    path.write_text(json.dumps(data))
    assert checkpoint.settings(path)["stacked"] is True
    for bad in [
        {"stacked": 1}, {"distributed_io": False}, {"compact_decks": False},
        {"schedule": "balanced"}, {"fold_ingress": 1},
        {"fold_ingress": True, "stacked": False},
    ]:
        path.write_text(json.dumps({**data, **bad}))
        with pytest.raises(ValueError, match="clustered memory checkpoint"):
            checkpoint.settings(path)


def test_folding_only_removes_identity_relays_at_independent_z_exits():
    original = fabric.Circuit(
        {"a": 2, "b": 3}, {}, None,
        gates={4: fabric.Gate((2, 3), True), 5: fabric.Gate((4,), True)},
        outputs={"data": 5, "strobe": 4},
    )
    core = SimpleNamespace(ingress=original)
    full = near_place.ingress_plan(core)
    compressed = near_place.ingress_plan(core, fold=True)
    assert compressed.rows == full.rows[:-2]
    assert compressed.depth == 3 and full.depth == 5
    assert compressed.rows[-1] == {4: fabric.Gate((4,)), 5: fabric.Gate((4,), True)}
    assert checkpoint.fingerprint(compressed) != checkpoint.fingerprint(full)
    original.outputs["duplicate"] = 5
    deduplicated = near_place.ingress_plan(core)
    assert len(set(deduplicated.c.outputs.values())) == len(original.outputs)
    assert original.outputs["duplicate"] == original.outputs["data"]
    with pytest.raises(ValueError, match="live ingress gate"):
        near_place.ingress_plan(core, fold=True)
    original.outputs = {"only": 4}
    del original.gates[5]
    with pytest.raises(ValueError, match="live ingress gate"):
        near_place.ingress_plan(core, fold=True)
    with pytest.raises(ValueError, match="requires stacked"):
        near_place.fold_ingress(SimpleNamespace(stacked=False))


def test_recorded_routing_chain_keeps_the_upper_deck_and_matches_extraction():
    path = refine_die.firmware.HERE / "evidence" / "stacked-refinement.json"
    report = json.loads(path.read_bytes())
    base = report["rebuilds"]["cold"]
    folded = report["rebuilds"][report["selected"]]
    trim = report["rebuilds"]["three_cuts"]
    assert base["route_sha256"] == folded["seed_sha256"] == trim["seed_sha256"]
    assert base["ingress_depth"] - folded["ingress_depth"] == 2
    assert base["ingress_drop"] - folded["ingress_drop"] == 8
    assert base["stages"][-1]["repair"]["remaining"] == 0
    assert folded["stages"][-1] == trim["stages"][1]
    assert base["stages"][-1]["compute_steps"] == folded["stages"][-1]["compute_steps"]
    board = report["physical_candidate"]
    for key in ("compute_steps", "ingress_steps"):
        assert folded["stages"][-1][key] == board[key]
    assert board["htree"]["insertion_rt"] == 185 and board["socket_timing"]["skew_rt"] == 0
    assert board["period_gt"] == 4 * board["socket_timing"]["min_half_rt"]
    assert board["wall_timing"]["needed"] == board["wallgrid"]["converted"]
    assert board["wall_timing"]["legal"] == sum(t["registers"] for t in board["htree"]["tiers"])


def test_refine_never_overwrites_or_aliases_artifacts(tmp_path):
    occupied = tmp_path / "seed.json"
    occupied.write_bytes(b"preserve")
    target = tmp_path / "route.json"
    with pytest.raises(ValueError, match="already exists"):
        refine_die.run(occupied)
    with pytest.raises(ValueError, match="already exists"):
        refine_die.run(target, report=occupied)
    with pytest.raises(ValueError, match="separate paths"):
        refine_die.run(target, report=target)
    assert not target.exists() and occupied.read_bytes() == b"preserve"
