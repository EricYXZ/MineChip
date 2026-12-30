"""Whole-die ABBA can change physical design, never the logical experiment."""

from copy import deepcopy

import pytest

from examples.picorv32 import compare_compact as compare
from tools import pico_trials as trials


@pytest.fixture
def pair(monkeypatch, tmp_path):
    baseline, candidate = tmp_path / "A", tmp_path / "B"
    options = {"objective": "wallclock", "max_peak_per_gt": 20}
    monkeypatch.setattr(compare, "read", lambda path: {"physical": options})

    def board(out, scene):
        changed = out == candidate
        return {"rtl_sha256": "same"}, dict(
            schedule="clustered",
            distributed_io=True,
            fast_trunk=True,
            rail_blocks=4,
            loads=2,
            skew_gt=0,
            placement_sha256=out.name,
            route_sha256="route-" + out.name,
            pin_map_sha256="pins-" + out.name,
            period_gt=120 if changed else 150,
            grid=[48 if changed else 56, 48],
            chunks=32 if changed else 40,
        )

    def proof(out, stats, common):
        return dict(
            format="minechip/architecture-1",
            stacked=out == candidate,
            settings_sha256="same",
            program_sha256="rom",
            max_gate_skew_gt=0,
            gate_width_gt=8,
            setup_slack_rt=1,
            hold_slack_rt=2,
            gated_bits=5,
            **options,
        )

    def sustained(paths, measurements, stats):
        for name, row in stats.items():
            period = row["period_gt"]
            row["sustained"] = compare.summarize(
                [
                    dict(
                        board=name,
                        order=i,
                        period_gt=period,
                        ticks=period * 240,
                        edges=240,
                        elapsed_ns=period * 1000000,
                        mode="oscillator",
                        segments=2,
                        peak=10,
                        changes=3000,
                        neighbor_calls=8000,
                        chunks=row["chunks"],
                        mixed=dict(
                            max_gate_skew_gt=0,
                            gate_width_gt=8,
                            gated_bits=5,
                            program_rom=dict(program_sha256="rom", samples=240),
                        ),
                    )
                    for i in ((0, 3) if name == "A" else (1, 2))
                ]
            )

    monkeypatch.setattr(compare, "board", board)
    monkeypatch.setattr(compare, "architecture_record", proof)
    monkeypatch.setattr(compare, "sustained", sustained)
    return baseline, candidate


def test_two_fast_dies_need_explicit_architecture_and_measured_abba(pair, tmp_path):
    with pytest.raises(ValueError, match="requires a complete measured ABBA"):
        compare.compare(*pair, architecture=True)
    with pytest.raises(ValueError, match="interconnect experiment changed"):
        compare.compare(*pair, measurements=tmp_path)
    result = compare.compare(*pair, architecture=True, measurements=tmp_path)
    assert result["experiment"] == "architecture"
    assert result["decision"]["selected_route_sha256"] == "route-B"
    assert "matched_route" not in result["decision"]
    assert result["ratio"]["sustained_frequency"] == pytest.approx(1.25)


def test_architecture_rejects_policy_or_proof_drift(pair, tmp_path, monkeypatch):
    data = compare.compare(*pair, architecture=True, measurements=tmp_path)
    for field, value in (
        ("settings_sha256", "other"),
        ("program_sha256", "other"),
        ("max_peak_per_gt", 21),
        ("stacked", False),
        ("max_gate_skew_gt", 1),
        ("gate_width_gt", 7),
        ("setup_slack_rt", -1),
        ("hold_slack_rt", -1),
    ):
        changed = deepcopy(data)
        changed["after"]["architecture"][field] = value
        with pytest.raises(ValueError, match="architecture settings"):
            compare.check_architecture(changed)
    for field, value in (
        ("loads", 1),
        ("skew_gt", 1),
        ("rail_blocks", 0),
        ("fast_trunk", False),
        ("distributed_io", False),
        ("placement_sha256", "A"),
        ("route_sha256", "route-A"),
    ):
        changed = deepcopy(data)
        changed["after"][field] = value
        with pytest.raises(ValueError, match="architecture settings"):
            compare.check_architecture(changed)
    for field, value in (
        ("selected_route_sha256", "route-A"),
        ("matched_route", True),
        ("matched_architecture", False),
    ):
        changed = deepcopy(data)
        changed["decision"][field] = value
        with pytest.raises(ValueError, match="architecture settings"):
            compare.check_architecture(changed)

    for field, value in (
        ("max_gate_skew_gt", 1),
        ("gate_width_gt", 9),
        ("gated_bits", 6),
        ("program_rom", dict(program_sha256="other", samples=240)),
        ("program_rom", dict(program_sha256="rom", samples=239)),
    ):
        changed = deepcopy(data)
        changed["after"]["sustained"]["takes"][1]["mixed"][field] = value
        with pytest.raises(ValueError, match="architecture settings"):
            compare.check_architecture(changed)

    board = compare.board

    def other_rtl(out, scene):
        common, row = board(out, scene)
        return dict(common, rtl_sha256=out.name), row

    monkeypatch.setattr(compare, "board", other_rtl)
    with pytest.raises(ValueError, match="different RTL"):
        compare.compare(*pair, architecture=True, measurements=tmp_path)


@pytest.mark.parametrize("schema", ["architecture", "weave3"])
def test_signed_architecture_keeps_manual_samples_and_every_probe_byte(tmp_path, schema):
    lab, project, restored = (tmp_path / k for k in ("lab", "signed", "restored"))
    for folder in (lab, project, restored):
        folder.mkdir()
    evidence = trials.ARCHITECTURE if schema == "architecture" else trials.WEAVE3
    assert ("trace.csv" in evidence) == (schema == "architecture")
    files = trials.BOARD + trials.DIE + evidence
    for root, members in ((lab, trials.RAW + trials.MIXED), (project, files)):
        for name in members:
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"sample\r\n" + name.encode())
    (project / "layout.json").write_bytes(
        b'{\r\n  "distributed_io": true,\r\n  "blocks": [[1, 2, 3]]\r\n}'
    )
    assert trials._contacts(project / "layout.json") == {"distributed_io": True, "blocks": []}
    probes = b"state x\r\nclock c\r\ntest retained for signoff\r\n"
    (project / "test.txt").write_bytes(probes)
    report = {"cts": {"bank_pulses": []}, schema: True}
    archive = tmp_path / "take-0.zip"
    trials._archive(lab, archive, report, project)
    assert trials._unpack(archive, restored) == report
    assert (restored / "test.txt").read_bytes() == probes
    for name in files:
        assert (restored / name).read_bytes() == (project / name).read_bytes()
    with pytest.raises(ValueError, match="incompatible"):
        trials._evidence({"weave3": True, "architecture": True})


@pytest.mark.parametrize("folded,depth", [(False, 11), (True, 9)])
def test_architecture_layer_and_track_counts_follow_signed_route(folded, depth):
    # Two tracks share a plane. Distinguish the count from depth and ensure
    # that neither depends on the checkpoint serialization order.
    route = dict(
        keys=[[24, 12, 0, 8, 0], [24, 13, 6, 1, 1], [0, 1, 0, 1, 0]],
        ingress={"keys": [[0, 1, 2, 6, 0], [depth, 7, 3, 1, 0]]},
        fold_ingress=folded,
    )
    stats = dict(routing_layers=24, ingress_layers=depth, rails=5)
    compare.check_architecture_tracks(route, stats)
    for key, value in (
        ("routing_layers", 23),
        ("ingress_layers", 11 if folded else 9),
        ("rails", 4),
    ):
        with pytest.raises(ValueError, match="layer depths or track count"):
            compare.check_architecture_tracks(route, dict(stats, **{key: value}))
    with pytest.raises(ValueError, match="layer depths or track count"):
        compare.check_architecture_tracks(dict(route, ingress={"keys": []}), stats)
