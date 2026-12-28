"""An isolated 64 × 32 socket wired to the fixed binary interface of the CPU."""

from copy import deepcopy
import hashlib
import json

import pytest

from minechip.paths import PDK
from rededa import composter_socket as socket, delivery, litematic, structure_nbt


X, Y = 19, 51
AZ = (-35, -27, -17, -9, 1, 9)
DZ = tuple(range(AZ[-1] + 4, AZ[-1] + 68, 2))
LEVELS = (0, 1, 2, 3, 4, 5, 6, 8)
PALETTE = json.loads((PDK / "weave26.json").read_bytes())["palette"]
# Every bit has a distinct 64-address truth table. Any three masks from
# 32..63 are independent, so every full lane exercises all eight codes.
WORDS = tuple(
    0xD1CF5F80 ^ sum(((addr & (32 + bit)).bit_count() & 1) << bit for bit in range(32))
    for addr in range(64)
)


def pins(x=X, y=Y):
    return dict(
        x=x,
        y=y,
        address_z=list(AZ),
        data_z=list(DZ),
        inputs=[[x, y, z] for z in AZ],
        address_probes=[[x + 1, y, z] for z in AZ],
        address_q=[f"pc[{i}]" for i in range(6)],
        rails=[[x - 146, y + 54, z] for z in DZ],
    )


@pytest.fixture(scope="module")
def tile():
    return socket.connect(pins(), WORDS, PALETTE)


@pytest.fixture(scope="module")
def idle(tile):
    return socket.parked(*tile)


def test_mirrored_socket_reads_every_address_at_both_binary_ends(tile):
    info, rows = tile
    assert info["rails"] == pins()["rails"]
    assert list(map(list, info["inputs"])) == pins()["inputs"]
    assert len(rows) == info["blocks"] == len({tuple(row[:3]) for row in rows})
    assert info["bare_blocks"] < len(rows)
    assert len(set(WORDS)) == 64
    assert len({tuple(w >> i & 1 for w in WORDS) for i in range(32)}) == 32
    assert all({(w >> (3 * i)) & 7 for w in WORDS} == set(range(8)) for i in range(10))
    assert len(info["data_probes"]) == 32 and len(info["analog"]) == 11
    # Remove placement labels so the test exercises physical drivers.
    proof = socket.verify(info, [row[:4] for row in rows], WORDS)
    assert proof["status"] == "PASS" and proof["addresses"] == 64 and proof["bits"] == 2048
    assert proof["delay_rt"] > 0
    blocks = {tuple(row[:3]): row[3] for row in rows}
    assert socket.recover(blocks, info) == WORDS
    for addr, word in enumerate(WORDS):
        for lane in range(11):
            z = AZ[-1] + 6 + 4 * lane + (-1 if (addr + lane) % 2 else 1)
            pos = (X - 2 * (addr + 2), Y + 6, z)
            assert tuple(info["cells"][addr][lane]) == pos
            assert blocks[pos] == f"composter[level={LEVELS[(word >> (3 * lane)) & 7]}]"


def test_parked_board_preserves_digit_strengths_and_zero_address(tile, idle):
    info, _ = tile
    blocks, signals = idle
    assert socket.recover(blocks, info) == WORDS
    assert signals.keys() == {p for p, state in blocks.items() if state.startswith("comparator[")}
    assert all(0 <= v <= 15 for v in signals.values())
    for lane, probe in enumerate(info["analog"]):
        assert signals[tuple(probe)] == LEVELS[(WORDS[0] >> (3 * lane)) & 7]
    for bit, (probe, rail) in enumerate(zip(info["data_probes"], info["rails"], strict=True)):
        level = "true" if WORDS[0] >> bit & 1 else "false"
        assert "powered=" + level in blocks[tuple(probe)]
        assert blocks[tuple(rail)] == f"redstone_torch[lit={level}]"
    # The game omits the default level property of empty composters.
    empty = tuple(info["cells"][0][0])
    saved = {**blocks, empty: "minecraft:composter"}
    assert socket.recover(saved, info) == WORDS
    saved[empty] = "minecraft:composter[level=8]"
    assert socket.recover(saved, info) == (WORDS[0] | 7, *WORDS[1:])


def test_readback_rejects_unstable_levels_padding_or_a_moved_map(tile, idle):
    info, _ = tile
    raw, _ = idle
    first = tuple(info["cells"][0][0])
    padding = tuple(info["cells"][63][-1])
    for material in ("air", "composter[level=7]", "composter[level=9]"):
        with pytest.raises(ValueError, match="unstable digit"):
            socket.recover({**raw, first: material}, info)
    with pytest.raises(ValueError, match="padding"):
        socket.recover({**raw, padding: "composter[level=4]"}, info)
    moved = deepcopy(info)
    moved["cells"][0][0] = moved["cells"][1][0]
    with pytest.raises(ValueError, match="digit coordinate"):
        socket.recover(raw, moved)


def test_a_real_digit_change_is_detected_by_the_strength_sweep(tile):
    info, rows = tile
    first = tuple(info["cells"][0][0])
    altered = [[*first, "composter[level=8]"] if tuple(row[:3]) == first else row for row in rows]
    with pytest.raises(ValueError, match="address 0"):
        socket.verify(info, altered, WORDS)


def test_invalid_socket_geometry_fails_before_routing():
    for field, bad in (
        ("rails", []),
        ("rails", [[X - 145, Y + 54, z] for z in DZ]),
        ("rails", [[X - 146, Y + 53, z] for z in DZ]),
        ("inputs", [[X + 2, Y, z] for z in AZ]),
        ("data_z", [*DZ[:-1], DZ[-1] + 2]),
        ("address_probes", pins()["address_probes"][:-1]),
        ("address_probes", [[X + 2, Y, z] for z in AZ]),
        ("address_z", [AZ[0] + 1, *AZ[1:]]),
    ):
        with pytest.raises(ValueError):
            socket.connect({**pins(), field: bad}, WORDS, PALETTE)


def test_height_limit_includes_all_54_blocks_up_to_the_cpu():
    for origin in (pins(y=-65), pins(y=266), pins(x=True), pins(y=True)):
        with pytest.raises(ValueError, match="origin|height"):
            socket.connect(origin, WORDS, PALETTE)
    _, rows = socket.connect(pins(y=265), WORDS, PALETTE)
    assert max(row[1] for row in rows) == 319


def test_distinct_physical_probes_are_required_even_when_values_are_equal(tile):
    info, rows = tile
    # The input and output of the riser always carry the same bit. Taking
    # both samples at its source would hide a disconnected vertical run.
    rails = list(info["rails"])
    rails[5] = info["data_probes"][5]
    with pytest.raises(ValueError, match="overlapping probe"):
        socket.verify({**info, "rails": rails}, rows, WORDS)
    for key in ("address_probes", "data_probes", "rails", "analog"):
        with pytest.raises(ValueError, match="probe"):
            socket.verify({**info, key: info[key][:-1]}, rows, WORDS)
    analog = list(info["analog"])
    analog[0] = analog[1]
    with pytest.raises(ValueError, match="overlapping probe"):
        socket.verify({**info, "analog": analog}, rows, WORDS)


@pytest.mark.parametrize(
    "bad", [(), WORDS[:-1], (*WORDS, 0), (True, *WORDS[1:]), (1 << 32, *WORDS[1:])]
)
def test_partial_or_malformed_images_cannot_claim_all_64_addresses(tile, bad):
    with pytest.raises(ValueError):
        socket.verify(*tile, bad)


def test_both_exports_preserve_the_analog_parked_snapshot(tmp_path, tile, idle):
    info, _ = tile
    blocks, signals = idle
    program = b"".join(f"{w:08x}\n".encode("ascii") for w in WORDS)
    metadata = dict(
        info,
        program_sha256=hashlib.sha256(program).hexdigest(),
        comparator_signals=[[*p, v] for p, v in signals.items()],
    )
    controls = {
        tuple(p): "lever[face=wall,facing=east,powered=false]" for p in info["address_probes"]
    }
    layout = dict(
        format="minechip/composter-board-1",
        top="analog_tile",
        analog_rom=metadata,
        inputs=list(controls),
        outputs=info["rails"],
        blocks=[[*p, s] for p, s in {**blocks, **controls}.items()],
    )
    path = tmp_path / "layout.json"
    path.write_text(json.dumps(layout), encoding="utf8")
    report = delivery.export(tmp_path)
    assert report["state"] == "parked-layout" and report["block_entities"] == len(signals)
    assert report["ports"]["composter_rom"]["program_sha256"] == metadata["program_sha256"]
    for key, reader in (("nbt", structure_nbt), ("litematic", litematic)):
        file = tmp_path / "exports" / report["files"][key]["name"]
        result = reader.read(file, origin=report["low"])
        assert socket.recover(result["blocks"], info) == WORDS
        assert {
            p: int(tag["OutputSignal"]) for p, tag in result["block_entities"].items()
        } == signals
    metadata["comparator_signals"].pop()
    path.write_text(json.dumps(layout), encoding="utf8")
    with pytest.raises(ValueError, match="missing analog comparator"):
        delivery.audit(tmp_path)


@pytest.mark.parametrize("width", [136, 144, 146])
def test_adc_returns_to_narrow_split_tracks_without_moving_the_cpu(width):
    port = pins()
    data = [z + 2 * (i >= 26) + 2 * (i >= 30) for i, z in enumerate(DZ)]
    port.update(data_z=data, rails=[[X - width, Y + 54, z] for z in data])
    info, rows = socket.connect(port, WORDS, PALETTE)
    assert info["rails"] == port["rails"]
    assert socket.verify(info, rows, WORDS)["bits"] == 2048
    idle, _ = socket.parked(info, rows)
    assert socket.recover(idle, info) == WORDS
    for bad in (134, 137):
        port["rails"] = [[X - bad, Y + 54, z] for z in data]
        with pytest.raises(ValueError, match="binary lift"):
            socket.connect(port, WORDS, PALETTE)


def test_cached_firmware_delta_reprograms_only_285_storage_digits(tile):
    from examples.snake import cpu
    from examples.vexrom import multilevel
    from rededa import rv32_assembler

    info, _ = tile
    factory = cpu.image().words
    fast = rv32_assembler.assemble(
        cpu.PROGRAM.with_name("cached.S").read_text(encoding="ascii")
    ).words
    assert multilevel.changes(info, factory, factory) == []
    edits = multilevel.changes(info, factory, fast)
    assert len(edits) == len({tuple(e["position"]) for e in edits}) == 285
    old_blocks = {}
    for i, row in enumerate(info["cells"]):
        for lane, p in enumerate(row):
            code = LEVELS[(factory[i] >> (lane * 3)) & 7]
            old_blocks[tuple(p)] = f"composter[level={code}]"
    assert socket.recover(old_blocks, info) == factory
    for e in edits:
        point = tuple(e["position"])
        assert old_blocks[point] == f"composter[level={e['old']}]"
        assert e["level"] in LEVELS and e["level"] != e["old"]
        old_blocks[point] = f"composter[level={e['level']}]"
    assert socket.recover(old_blocks, info) == fast


def test_analog_program_requires_the_same_assembly_hex_and_binary(tmp_path):
    from examples.snake import cpu
    from examples.vexrom.multilevel import _program

    folder = tmp_path / "firmware"
    folder.mkdir()
    (folder / "snake.S").write_bytes(cpu.PROGRAM.read_bytes())
    image = cpu.image()
    (folder / "program.bin").write_bytes(image.binary())
    (folder / "program.hex").write_bytes(image.hex().encode("ascii"))
    assert _program(tmp_path, "vex_snake") == image.words
    for filename in ("program.hex", "program.bin"):
        path = folder / filename
        value = path.read_bytes()
        path.write_bytes(value[:-1])
        with pytest.raises(ValueError, match="assembled program"):
            _program(tmp_path, "vex_snake")
        path.write_bytes(value)
