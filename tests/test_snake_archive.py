"""Protect the physical observation record and the unchanged CPU behind each image."""

from __future__ import annotations

from collections import Counter
import csv
import hashlib
import io
import json
from zipfile import ZipFile

import pytest

from examples.snake import archive, cpu, firmware_study, machine, victory
from examples.snake import console as snake_play
from rededa import rv32_assembler
from tools import audit_native, check_repository, package_desktop


def test_published_firmware_selection_keeps_the_external_behavior():
    record = json.loads(firmware_study.EVIDENCE.read_bytes())
    assert record["format"] == "minechip/snake-firmware-1"
    assert record["reference"] == hashlib.sha256(machine.MACHINE.read_bytes()).hexdigest()
    assert record["moves"] == 223 and record["q_count"] == 685
    assert len(record["candidates"]) == 12
    assert {(e["head"], e["delta"], e["delta_first"]) for e in record["candidates"]} == {
        (a, b, f) for a in (1, 2, 3) for b in (1, 2, 3) if a != b for f in (True, False)
    }
    best = record["selected"]
    assert best == min(record["candidates"], key=firmware_study.rank)
    source = firmware_study.program(best["head"], best["delta"], best["delta_first"])
    assert source.encode("ascii") == firmware_study.CACHED.read_bytes()
    image = rv32_assembler.assemble(source)
    assert record["program_sha256"] == hashlib.sha256(image.hex().encode("ascii")).hexdigest()
    board = machine.Board()
    moves = firmware_study.decisions(board)
    report, controls = firmware_study.measure(board, image.words, moves)
    assert controls == record["controls"] == snake_play.sequence(victory.cached_controls())[:-1]
    assert report.items() <= best.items()
    assert report["edges"] == 2719 and report["q_changes"] < record["factory"]["q_changes"]
    assert report["rom_changes"] < record["factory"]["rom_changes"]
    with pytest.raises(ValueError, match="diverged"):
        # The externally observed first position has been deliberately corrupted.
        firmware_study.measure(board, image.words, [(moves[0][0], ())])


@pytest.mark.parametrize("a,b", [(0, 2), (1, 1), (3, 4), (-1, 0)])
def test_invalid_cached_register_pair(a, b):
    with pytest.raises(ValueError, match="register"):
        firmware_study.program(a, b, True)


def test_public_joystick_record_round_trip_and_original_rtl(tmp_path):
    file = cpu.HERE / "evidence/joystick.evidence.zip"
    rel = file.relative_to(package_desktop.ROOT).as_posix()
    assert rel in package_desktop._sources()
    raw = file.read_bytes()
    assert check_repository.inspect_file(rel, raw) == len(archive.FILES)
    archive.unpack(raw, tmp_path)
    with ZipFile(io.BytesIO(archive.pack(tmp_path))) as copy:
        assert copy.namelist() == list(archive.FILES)
        for name in archive.FILES:
            assert copy.read(name) == (tmp_path / name).read_bytes()
    info = json.loads((tmp_path / "snake-audit.json").read_bytes())
    assert info["program_sha256"] == hashlib.sha256(cpu.image().hex().encode("ascii")).hexdigest()
    assert info["events"]["collision"] == [169] and info["events"]["reset"] == [170]
    for name, digest in info["files"].items():
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest
    board = machine.Board()
    expected = [mask for n, mask in snake_play.sequence(snake_play.DEFAULT) for _ in range(n)]
    with (tmp_path / "snake.csv").open(encoding="ascii", newline="") as f:
        for mask, row in zip(expected, csv.DictReader(f), strict=True):
            assert mask == int(row["controls"])
            assert board.edge(mask) == int(row["lamps_hex"], 16)
            assert board.read("pc_word") == int(row["rom_address"])
            assert board.words[board.read("pc_word")] == int(row["rom_word"], 16)
    assert archive.activity(tmp_path, 179) == {
        "edges": 179,
        "q": 4356,
        "lamps": 32,
        "address": 104,
        "word": 318,
    }
    with pytest.raises(ValueError, match="incomplete"):
        archive.activity(tmp_path, 180)


def test_extra_files_cannot_enter_published_observations(tmp_path):
    payload = io.BytesIO()
    with ZipFile(payload, "w") as z:
        for name in archive.FILES:
            z.writestr(name, "unused")
        z.writestr("../world/session.lock", "no")
    with pytest.raises(ValueError, match="members"):
        archive.unpack(payload.getvalue(), tmp_path)
    assert not list(tmp_path.iterdir())


def test_native_audit_permits_only_the_exact_portable_router(tmp_path):
    router = tmp_path / "compact.exe"
    router.write_bytes(b"router used only as test data")
    events = Counter()
    watch = audit_native.watch(events, {"compact": (router, audit_native.sha(router))})
    watch("subprocess.Popen", (None, [str(router)], None, None))
    assert events == {"compact": 1}
    for argv in ([str(router), "run"], ["compact.exe"], [str(tmp_path / "unexpected.exe")], ["yosys"]):
        with pytest.raises(ValueError, match="unexpected"):
            watch("subprocess.Popen", (None, argv, None, None))
    with pytest.raises(ValueError, match="unexpected"):
        watch("subprocess.Popen", ("other.exe", [str(router)], None, None))
    router.write_bytes(b"changed")
    with pytest.raises(ValueError, match="altered"):
        watch("subprocess.Popen", (None, [str(router)], None, None))

def test_full_observed_game_has_matching_words_and_lamps_on_every_clock(tmp_path):
    """Replay the public sensors without a world or Java, using original gate logic."""
    file = cpu.HERE / "evidence/victory.evidence.zip"
    rel = file.relative_to(package_desktop.ROOT).as_posix()
    assert rel in package_desktop._sources()
    assert check_repository.inspect_file(rel, file.read_bytes()) == len(archive.FILES)
    archive.unpack(file.read_bytes(), tmp_path)
    audit = victory.check_win(tmp_path)
    assert audit["addresses"] == list(range(64))
    assert audit["hardware_q"] == 616 and audit["lamp_panel"] == [16, 16]
    assert audit["archive_sha256"] == "9d57550125ca8a7a950d44beaa90715de6aa7b9d34e9a0f7a131f121f962074e"
    for name, digest in audit["files"].items():
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest
    board = machine.Board()
    digest = hashlib.sha256()
    occupied = []
    controls = (mask for n, mask in snake_play.sequence(victory.controls()) for _ in range(n))
    with (
        (tmp_path / "raw-trace.csv").open(encoding="ascii", newline="") as f,
        (tmp_path / "rom-reads.csv").open(encoding="ascii", newline="") as g,
        (tmp_path / "snake.csv").open(encoding="ascii", newline="") as h,
    ):
        for mask, row, bus, view in zip(
            controls, csv.DictReader(f), csv.DictReader(g), csv.DictReader(h), strict=True
        ):
            assert row["inputs"] == snake_play._bits(mask)
            lights = board.edge(mask)
            assert lights == int(view["lamps_hex"], 16) == int(row["observed"][::-1], 2)
            assert board.read("pc_word") == int(bus["address"]) == int(view["rom_address"])
            assert board.words[board.read("pc_word")] == int(bus["word"], 16)
            assert bus["word"] == view["rom_word"]
            assert bus["sample_gt"] == row["sample_gt"] == view["sample_gt"]
            assert len(row["observed_q"]) == 616
            digest.update(row["observed_q"].encode("ascii"))
            if board.read("growing") and lights >> board.read("food") & 1:
                occupied.append(board.edges)
    assert digest.hexdigest() == "c817e4a0245bc9843086d3833f14186bc5a4013001d2f48de3f1a6195cb03373"
    assert occupied == [1652]
    assert archive.activity(tmp_path, 3172) == {
        "edges": 3172, "q": 78611, "lamps": 420, "address": 1873, "word": 5935,
    }
