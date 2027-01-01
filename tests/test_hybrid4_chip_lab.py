"""Negative controls for the production crossover and its portable inputs."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

import pytest

from tools.hybrid4 import chip_lab as lab, chip_lab_board as boards
from tools.hybrid4 import chip_lab_release as publication
from tools.weave3_micro.meter import digest, save


def _group(order, begin=1):
    rows = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i, k in enumerate(order):
        n = begin + i
        t = start + timedelta(seconds=2 * n)
        rows.append(
            dict(
                take=f"take_{n}",
                files={"raw.json": f"capture_{n}"},
                sha256=f"wallclock_{n}",
                order=i,
                board=k,
                edges=186,
                chunks=28,
                period_gt=1204 if k == "A" else 1000,
                ticks=222000 if k == "A" else 185000,
                elapsed_ns=10**9 if k == "A" else 800_000_000,
                neighbor_calls=800 if k == "A" else 720,
                peak=10,
                changes=20,
                clean=True,
                start_utc=t.isoformat(),
                end_utc=(t + timedelta(seconds=1)).isoformat(),
            )
        )
    return lab.group(order, rows)


def _header():
    return dict(
        edges=186,
        mode="baseline",
        selected_utc="2026-01-01T00:00:00+00:00",
        denominator_calls=800,
        boards={
            k: dict(
                chunks=28,
                period_gt=1204 if k == "A" else 1000,
                blocks=1000 if k == "A" else 900,
                volume=10000,
                skew_gt=0,
            )
            for k in "AB"
        },
    )


@pytest.mark.parametrize("order", ["ABBA", "BAAB"])
def test_exact_inclusive_jitter_and_clean_loss_are_separate(order):
    rows = _group(order)["runs"]
    first, last = (r for r in rows if r["board"] == "B")
    last["elapsed_ns"] = first["elapsed_ns"] * 11 // 10
    assert lab.group(order, rows)["valid"]
    last["elapsed_ns"] += 1
    assert not lab.group(order, rows)["valid"]
    first["elapsed_ns"] = last["elapsed_ns"] = 1_300_000_000
    result = lab.group(order, rows)
    assert result["valid"] and max(result["adjacent_hz_gains"]) < 0
    first["clean"] = False
    assert not lab.group(order, rows)["valid"]


def test_reversed_order_is_not_relabelled_and_invalid_groups_are_never_scored():
    a, b = _group("ABBA"), _group("BAAB", 9)
    retry = _group("BAAB", 5)["runs"]
    retry[-1]["clean"] = False
    dirty = lab.group("BAAB", retry)
    result = lab.aggregate(_header(), [a, dirty, b])
    assert result["status"] == "PASS" and result["metrics"]["B"]["edges"] == 4 * 186
    assert len(result["groups"]) == 3 and len(result["adjacent_hz_gains"]) == 4
    with pytest.raises(ValueError):
        lab.group("ABBA", b["runs"])
    with pytest.raises(ValueError):
        lab.aggregate(_header(), [a, dirty])
    with pytest.raises(ValueError):
        lab.aggregate(_header(), [a, b, dirty])
    with pytest.raises(ValueError):
        lab.aggregate(_header(), [a, _group("BAAB", 4)])
    altered = deepcopy(a)
    altered["runs"][0]["neighbor_calls"] += 1
    with pytest.raises(ValueError, match="baseline activity"):
        lab.aggregate(_header(), [altered, b])


@pytest.mark.parametrize("key", ["raw", "wallclock"])
@pytest.mark.parametrize("dirty", [False, True])
def test_different_take_names_do_not_make_repeated_captures_independent(key, dirty):
    groups = [_group("ABBA"), _group("BAAB", 5)]
    if dirty:
        retry = _group("ABBA", 10)["runs"]
        retry[0]["clean"] = False
        groups.insert(0, lab.group("ABBA", retry))
    one, two = groups[0]["runs"][0], groups[-1]["runs"][1]
    assert one["board"] == two["board"] and one["take"] != two["take"]
    if key == "raw":
        two["files"]["raw.json"] = one["files"]["raw.json"]
    else:
        two["sha256"] = one["sha256"]
    with pytest.raises(ValueError, match="reused JVM"):
        lab.aggregate(_header(), groups)


def test_launch_identity_and_source_maps_must_agree():
    a = dict(top="circuit", rtl_sha256="a" * 64, checked_bits=13, state_bits=8, output_bits=5)
    spec = dict(
        inputs="00", expected=[dict(q="00000000", out="10101")], registers=[dict(name="state")]
    )
    lab._pair(a, dict(a, socket_bits=17), spec, spec)
    for b in (dict(a, output_bits=6), dict(a, rtl_sha256="b" * 64)):
        with pytest.raises(ValueError):
            lab._pair(a, b, spec, spec)
    for b in (dict(spec, expected=[]), dict(spec, registers=[dict(name="other")])):
        with pytest.raises(ValueError):
            lab._pair(a, a, spec, b)
    with pytest.raises(ValueError):
        lab._pair(
            dict(a, socket_bits=1809, image_sha256="old"),
            dict(a, socket_bits=1809, image_sha256="changed"),
            spec,
            spec,
        )


def test_packaging_does_not_disguise_a_smaller_clock_as_a_faster_host():
    header = dict(_header(), mode="packaging", package={"status": "PASS"})
    row = lab.aggregate(header, [_group("ABBA"), _group("BAAB", 5)])
    assert not row["gates"]["same_clock"] and row["status"] == "REDESIGN"


def test_world_clone_is_bound_to_one_signed_root_and_never_overwrites(tmp_path):
    raw = tmp_path / "unit.zip"
    with ZipFile(raw, "x") as z:
        z.writestr("MineChip-unit/level.dat", b"clean")
        z.writestr("MineChip-unit/region/r.0.0.mca", b"contents")
    receipt = dict(top="unit", archive_sha256=digest(raw))
    dest = tmp_path / "scratch"
    assert boards.world(tmp_path, dest, receipt)
    assert (dest / "level.dat").read_bytes() == b"clean"
    with pytest.raises(FileExistsError):
        boards.world(tmp_path, dest, receipt)
    with ZipFile(raw, "a") as z:
        z.writestr("MineChip-unit/../escaped", b"bad")
    with pytest.raises(ValueError, match="changed clean world"):
        boards.world(tmp_path, tmp_path / "other", receipt)
    with pytest.raises(ValueError, match="unsafe"):
        boards.world(tmp_path, tmp_path / "other", dict(receipt, archive_sha256=digest(raw)))
    assert not (tmp_path / "escaped").exists()


def test_release_anchor_and_failure_evidence_are_not_replaceable(tmp_path):
    published = boards.PUBLISHED / "cold"
    anchored = [p.parent for p in published.glob("*/closure.json") if digest(p) in boards.BASELINES]
    assert sorted(boards.verify_anchor(p)[0] for p in anchored) == [186, 240]
    (tmp_path / "closure.json").write_text("{}")
    with pytest.raises(ValueError):
        boards.verify_anchor(tmp_path)
    publication.failed(tmp_path, ValueError("qualification failed"))
    assert lab.verify_failure(tmp_path)["status"] == "FAILED"
    (tmp_path / "closure.json").write_text("changed")
    with pytest.raises(ValueError):
        lab.verify_failure(tmp_path)


def test_portable_firmware_roundtrip_keeps_all_seventeen_bits(tmp_path):
    (tmp_path / "firmware").mkdir()
    save(tmp_path / "program-rom.json", dict(address_z=list(range(4)), data_z=list(range(17))))
    words = [(1 << 16) | i for i in range(16)]
    data = tmp_path / "firmware/program.hex"
    data.write_text("".join(f"{w:05x}\n" for w in words))
    assert boards._program_bytes(tmp_path) == b"".join(w.to_bytes(3, "little") for w in words)
    data.write_text("20000\n" * 16)
    with pytest.raises(ValueError):
        boards._program_bytes(tmp_path)
