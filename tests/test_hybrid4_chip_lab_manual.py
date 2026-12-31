"""Small, external-clock and retained-memory releases need no oscillator or GT score."""

import pytest

from tools.hybrid4 import chip_lab_board as boards, chip_lab_release as publication, lab_io as io
from tools.weave3_micro.meter import digest


def _manual(folder, extra):
    board = folder / "board"
    board.mkdir()
    key = "0123456789"
    game = dict(lab=key, runs=["placed", "reloaded"], autonomous=None)
    if extra:
        field, filename = (
            ("cold_reload", "cold-program.json")
            if extra == "cold"
            else ("retention", "memory.json")
        )
        game[field] = {"status": "PASS"}
        (board / filename).write_text("{}")
    io.freeze(board / "report.json", dict(game=game), False)
    (board / "place.mcfunction").write_bytes(b"setblock 0 0 0 stone\n")
    (board / "test.txt").write_bytes(b"test 0 1\n")
    (board / "lab.json").write_bytes(b"{}\n")
    roles = ["fab", "placed", "reloaded"] + ([extra] if extra else [])
    records = {}
    for i, role in enumerate(roles):
        take = role + "_" + key
        raw = folder / "raw" / take
        raw.mkdir(parents=True)
        target, names = publication._links(board, role, key)
        if role in ("retained", "cold"):
            assert target == board / ("retention" if role == "retained" else "cold") / key
            assert names["readback.txt"] == "retained_readback.txt"
            target.mkdir(parents=True)
            (target / "test.txt").write_bytes(b"test 0 0\n")
            (target / "lab.json").write_bytes(b'{"requireZero":false}\n')
        fab = role == "fab"
        status = dict(
            status="PASS",
            phase="FINISHED",
            build_only=fab,
            reload=not fab,
            errors=0,
            fast=True,
            keep_chunks=True,
            chunks=3,
            added_tickets=3 if fab else 0,
            commands_placed=1 if fab else 0,
        )
        io.freeze(raw / "status.json", status, False)
        if fab:
            io.freeze(board / "fab_status.json", status, False)
        for original, reported in names.items():
            if original != "status.json":
                (raw / original).write_text(role + " " + original)
            (target / reported).write_bytes((raw / original).read_bytes())
        for name in ("test.txt", "lab.json"):
            (raw / name).write_bytes((target / name).read_bytes())
        (raw / "inspection.txt").write_bytes((board / "place.mcfunction").read_bytes())
        (raw / "placement.txt").write_bytes(
            (board / "place.mcfunction").read_bytes() if fab else b"\n"
        )
        (raw / ("build-only.txt" if fab else "reload.txt")).write_text("1")
        (raw / "pid.txt").write_text(str(i + 1))
        (raw / "lifecycle.txt").write_text(
            "Loading Minecraft 26.4 with Fabric Loader test\nStopping server\n"
            "Saving chunks for level test/minecraft:overworld\n"
        )
        raw_inputs = {
            "inspect.mcfunction": digest(raw / "inspection.txt"),
            "place.mcfunction": digest(raw / "placement.txt"),
            "test.txt": digest(raw / "test.txt"),
            "lab.json": digest(raw / "lab.json"),
            "latest.log": "a" * 64,
        }
        records[take] = dict(files=boards.inventory(raw), source_sha256=raw_inputs)
    io.freeze(folder / "launches.json", records, False)
    return board, roles


@pytest.mark.parametrize("extra", [None, "cold", "retained"])
def test_no_ring_still_binds_both_independent_loads_and_the_real_sweep(tmp_path, extra):
    board, roles = _manual(tmp_path, extra)
    assert boards._clock(board, {}, io.read(board / "report.json")) == {}
    runs = publication.check_launches(board, tmp_path)
    assert [r["role"] for r in runs] == roles
    assert [r["commands"] for r in runs] == [1] + [0] * (len(runs) - 1)
    assert all(r["reload"] for r in runs[1:])
    if extra:
        target, _ = publication._links(board, extra, "0123456789")
        (target / "retained_readback.txt").write_text("tampered")
        with pytest.raises(ValueError, match="readback"):
            publication.check_launches(board, tmp_path)
    else:
        (board / "osc.json").write_text("{}")
        with pytest.raises(ValueError, match="protocol"):
            publication.check_launches(board, tmp_path)


def test_missing_oscillator_cannot_be_silently_exempted_as_manual(tmp_path):
    with pytest.raises(ValueError, match="missing oscillator"):
        boards._clock(tmp_path, {"timing": {"oscillator_gt": 56}}, {"game": {}})
    with pytest.raises(ValueError, match="missing oscillator"):
        boards._clock(tmp_path, {}, {"game": {"autonomous": {"status": "PASS"}}})
