"""Blind game-tree inventories and protocol-specific load and clock witnesses."""

from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest

from tools.hybrid4 import chip_blind as blind, chip_lab_board as boards, lab_io as io
from test_hybrid4_chip_lab_blind import _monitor


def _add(root, key, content=b"untrusted contents"):
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _capture(source, trial, game):
    take = game["lab"]
    record = blind._inventory(source, trial / "raw" / take)
    io.freeze(trial / "launches.json", {take: record}, False)
    return record


def _secrets(root):
    text = "addi x3, x0, 7\n"
    listing = "word  byte  machine   line  instruction\n00    0000  00700193     1  addi x3, x0, 7\n"
    raw = b"\x93\x01\x70\x00"
    image = SimpleNamespace(
        listing=lambda: listing, binary=lambda: raw, hex=lambda: "00700193\n",
    )
    source = _add(root, "verifier/input/known.S", text.encode())
    board = root / "verifier/board"
    _add(board, "vectors.json", b'[["opaque challenge", "secret words"]]')
    _add(board, "firmware/program.bin", b"old program bytes")
    return blind._private_inputs(board, source, image, text)


@pytest.mark.parametrize(
    "key",
    [
        "saves/chip/inside/ROM.S",
        "saves/chip/datapacks/debug/firmware/test.ASM",
        ".fabric/elsewhere/program.LST",
        "classes/sub/project/known.lst",
        "saves/chip/datapacks/pack/data/firmware/trace.lst",
        "config/trial/expected.csv",
        "classes/old/PROGRAM-ROM.JSON",
        "mods/observer/osc.json",
    ],
)
def test_new_receipt_rejects_nested_actual_burn_and_oracle_names(tmp_path, key):
    root, trial, well, game = _monitor(tmp_path)
    private = _secrets(tmp_path)
    _add(root, key)
    log = _capture(root, trial, game)
    assert key in log["visibility"]["files"]
    assert not (trial / "raw" / game["lab"] / key).exists()
    with pytest.raises(ValueError, match="exposed"):
        blind._blind(trial, well, game, protected=private)


@pytest.mark.parametrize(
    "data",
    [
        b"addi x3, x0, 7\n",
        b"\x93\x01\x70\x00",
        b"00700193\n",
        b"word  byte  machine   line  instruction\n00    0000  00700193     1  addi x3, x0, 7\n",
        b'[["opaque challenge", "secret words"]]',
        b"old program bytes",
    ],
)
def test_identity_catches_a_renamed_file_inside_the_visible_tree(tmp_path, data):
    root, trial, well, game = _monitor(tmp_path)
    private = _secrets(tmp_path)
    _add(root, "saves/chip/cache/resource.dat", data)
    log = _capture(root, trial, game)
    assert log["visibility"]["files"]["saves/chip/cache/resource.dat"] == sha256(data).hexdigest()
    with pytest.raises(ValueError, match="exposed"):
        blind._blind(trial, well, game, protected=private)


def test_reformatted_listing_is_not_disguised_by_a_different_stem(tmp_path):
    root, trial, well, game = _monitor(tmp_path)
    name = "logs/temporary/a-different-stem.lst"
    _add(root, name, b"\xef\xbb\xbfword  byte  machine   line  instruction\r\nextra data\r\n")
    log = _capture(root, trial, game)
    assert log["visibility"]["listings"] == [name]
    with pytest.raises(ValueError, match="blind game inventory"):
        blind._blind(trial, well, game, protected=_secrets(tmp_path))


def test_game_workdir_is_not_the_verifier_or_the_shared_runtime(tmp_path):
    root, trial, well, game = _monitor(tmp_path)
    private = _secrets(tmp_path)
    _add(tmp_path, "verifier/expectations/run-trace.csv")
    _add(tmp_path, "assets/common/firmware/test.lst")
    for name in (
        "mods/fabric-api-any-version.jar", ".fabric/cache/version.bin",
        "logs/resource-list.lst", "saves/chip/data/scoreboard.dat",
        "saves/chip/region/r.0.0.mca", "saves/chip/entities/r.0.0.mca",
        "saves/chip/advancements/player.json", "config/demo/test.txt",
        "classes/eda/FlashMonitor.class", "resourcepacks/names.txt",
    ):
        _add(root, name)
    log = _capture(root, trial, game)
    footprint = blind._blind(trial, well, game, protected=private)
    visible = log["visibility"]["files"]
    assert "saves/chip/region/r.0.0.mca" in visible
    assert "assets/common/firmware/test.lst" not in visible
    assert footprint["game_files"] == len(visible)
    assert footprint["game_inventory_sha256"] == log["visibility"]["sha256"]
    assert not (trial / "raw" / game["lab"] / "saves").exists()


@pytest.mark.parametrize("damage", ("lost", "altered", "redirect", "alias", "escaped", "jar", "extra"))
def test_inventory_cannot_be_downgraded_or_unbound_from_raw_files(tmp_path, damage):
    root, trial, _, game = _monitor(tmp_path)
    log = _capture(root, trial, game)
    with pytest.raises(ValueError, match="downgrade"):
        blind._check_visibility(log, legacy=True)
    copy = deepcopy(log)
    scan = copy["visibility"]
    if damage == "lost":
        del copy["visibility"]
    elif damage == "altered":
        del scan["files"]["well.json"]
    elif damage == "redirect":
        scan["special"].append("tmp/link")
    elif damage == "alias":
        scan["files"]["WELL.JSON"] = scan["files"]["well.json"]
    elif damage == "escaped":
        scan["files"]["sub/../../oops"] = "1" * 64
    elif damage == "jar":
        scan["files"]["mods/probe.jar"] = "1" * 64
    elif damage == "extra":
        copy["files"]["nested/oracle.lst"] = "1" * 64
    scan["sha256"] = io.sha({k: v for k, v in scan.items() if k != "sha256"})
    with pytest.raises(ValueError):
        blind._check_visibility(copy)


def test_frozen_first_version_uses_its_original_schema_only_on_replay(tmp_path):
    source, trial, well, game = _monitor(tmp_path)
    old = blind._inventory(source, trial / "raw" / game["lab"])
    del old["visibility"]
    io.freeze(trial / "launches.json", {game["lab"]: old}, False)
    result = blind._blind(trial, well, game, legacy=True)
    assert "game_files" not in result and result["pid"] == 17
    with pytest.raises(ValueError):
        blind._blind(trial, well, game)
    archive = tmp_path / "archive"
    _add(archive, "input/source.S", b"source")
    _add(archive, "master-rom.json")
    (archive / "board").mkdir()
    io.freeze(archive / "header.json", dict(
        format=blind.LEGACY_FORMAT, max_attempts=3, selected_utc="2020-01-01T00:00:00Z",
    ), False)
    _, header = blind._prepare(None, None, archive, 3, True)
    assert header["format"] == blind.LEGACY_FORMAT != blind.FORMAT


@pytest.mark.parametrize("mode", ("mixed", "aperture", "locks"))
def test_measured_skew_is_required_in_each_physical_mode(mode):
    spec = {"mode": mode}
    wave = dict(skew_gt=0)
    if mode != "aperture":
        wave.update(max_lock_spread_gt=0, max_pair_skew_gt=0)
    if mode == "mixed":
        wave["max_gate_skew_gt"] = 0
    assert boards._skew(spec, wave) == 0
    for k in wave:
        changed = dict(wave, **{k: 2})
        assert boards._skew(spec, changed) == 2
        for bad in (False, None, -1, "0"):
            with pytest.raises(ValueError, match="skew"):
                boards._skew(spec, dict(wave, **{k: bad}))
        with pytest.raises(ValueError, match="skew"):
            boards._skew(spec, {name: v for name, v in wave.items() if name != k})


def test_manual_activity_is_individual_and_reported_from_the_second_load(monkeypatch, tmp_path):
    roles = []
    probes = {"placed": "same", "reloaded": "same"}

    def sample(folder, role, cases, initial, forecast, chunks):
        roles.append(role)
        return {"peak": 11 if role == "placed" else 13}, probes[role]

    monkeypatch.setattr(boards.verification, "_trial", sample)
    args = (tmp_path, (), (), None, 3)
    assert boards._manual_samples(*args, {"peak": 13}) == "same"
    assert roles == ["placed", "reloaded"]
    with pytest.raises(ValueError, match="reloaded counters"):
        boards._manual_samples(*args, {"peak": 11})
    probes["placed"] = "different"
    with pytest.raises(ValueError, match="settled internal probes"):
        boards._manual_samples(*args, {"peak": 13})
