"""Offline controls for blind, in-place programming and strictly read-only timing."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import csv
from dataclasses import replace
from hashlib import sha256
import json

import pytest

from minechip.lab.new_world import DATA_VERSION
from rededa.export import anvil
from tools.hybrid4 import flash, flash_protocol as protocol, flash_records as records, lab_io as io
from tools.weave3_micro.model import Fixture


def _port(width=8, code=4):
    # Pin protocol only. Do not run any synthetic circuit in a game.
    inputs = [(x, 64, 9) for x in range(5)]
    outputs = [(x, 64, 10) for x in range(width)]
    contacts = [[(x, 64, addr) for x in range(width // code)] for addr in range(16)]
    contacts = [[(x, 62, z) for x, _, z in row] for row in contacts]
    pins = [(x, 64, 11) for x in range(width)]
    cells = {p: "lever" for p in inputs}
    cells.update({p: "redstone_lamp" for p in outputs})
    cells.update({p: "repeater" for p in pins})
    media = "barrel[facing=up]" if code == 4 else "lever"
    cells.update({p: media for row in contacts for p in row})
    fixture = Fixture(
        cells,
        inputs,
        outputs,
        [],
        132,
        dict(
            status="PROVED",
            lvs="PASS",
            delay_rt=40,
            certificate_sha256="a" * 64,
            socket_sha256=io.sha(contacts),
            read_tracks=width // code,
        ),
        group=3,
    )

    def image(contents, drive, held):
        data = cells.copy()
        for qs, word, attr, kind in (
            (inputs, drive, "powered", "lever"),
            (outputs, held, "lit", "redstone_lamp"),
            (pins, held, "powered", "repeater"),
        ):
            for q, bit in zip(qs, word, strict=True):
                data[q] = anvil._state(kind, {attr: "true" if bit == "1" else "false"})
        if code == 1:
            for q, bit in zip(
                [p for row in contacts for p in row],
                protocol.encode(contents, width, code),
                strict=True,
            ):
                data[q] = anvil._state("lever", {"powered": "true" if bit == "1" else "false"})
        return data, {}

    return flash.Port(
        fixture, contacts, code, image, pins, lambda words, drive, held: held.replace("1", "f")
    )


def _images(width):
    first = tuple(i * ((1 << width) - 1) // 15 for i in range(16))
    return first, tuple(reversed(first))


@pytest.mark.parametrize("width", [8, 16, 32])
@pytest.mark.parametrize("code", [1, 4])
def test_address_order_is_fixed_and_read_only_sources_contain_no_payload_or_answer(width, code):
    port = _port(width, code)
    a, b = _images(width)
    stages = protocol.chains(width, a, b)
    assert len(stages) == 4 and list(stages[0].writes.values()) == [a, b]
    assert all(not t.writes for t in stages[1:])
    for t in stages:
        # The held word must survive both address reset and a full quiet
        # group. Any reset transition inside the last group fails cold LVS.
        assert t.vectors[-4:] == [(protocol.ZERO, t.held)] * 4
        assert t.images[-4:] == [b] * 4
    for older, newer in zip(stages, stages[1:]):
        assert older.vectors[-1] == newer.vectors[0]
        assert older.images[-1] == newer.images[0] == b
    first = protocol.contract(port, stages[0], "program")
    _, _, _, _, (_, script), conf = first
    assert len(port.points) == 16 * width // code
    assert [r for r in script.splitlines() if r.startswith("program ")] == [
        "program " + port.encode(image) for image in (a, b)
    ]
    assert all(
        not r.startswith(("test ", "barrel ", "clock ", "pulse ")) for r in script.splitlines()
    )
    assert conf["romProbe"]["cellBits"] == code
    sequence = protocol.addresses()
    read = protocol.workload(width, b, stages[-1].held, sequence)
    assert len(read.vectors) == 529 * 3
    assert all(
        read.vectors[3 * i + 1] == (protocol.bits(addr, 4) + "1", protocol.bits(b[addr], width))
        for i, addr in enumerate(sequence)
    )
    _, _, _, _, (placement, script), config = protocol.contract(port, read, "read")
    assert config["romProbe"]["mode"] == "read"
    assert all(port.encode(p) not in script for p in (a, b))
    assert "expected" not in json.dumps(config)
    assert {row.split()[0] for row in script.splitlines()} == {
        "wait",
        "in",
        "out",
        "watch",
        "probe",
        "observe",
    }
    assert all(len(row.split()) == 2 for row in script.splitlines() if row.startswith("observe "))
    assert config["romProbe"]["controlsSha256"] == sha256(script.encode()).hexdigest()
    assert config["romProbe"]["inspectionSha256"] == sha256(placement.encode()).hexdigest()
    assert flash._proof(port)["cell_bits"] == code
    probe = records._snapshot(port, read, port.probes)
    for i in (0, 1, 2, 3, 10, 16, 137):
        states, levels = probe(i)
        assert set(states) == set(port.fixture.blocks) and set(levels) == set(port.probes)


def test_both_plates_receive_the_identical_complete_directed_address_sweep():
    seq = protocol.addresses()
    assert len(seq) == 529
    changes = Counter(zip(seq[15:-1], seq[16:-1]))
    assert len(changes) == 256 and list(set(changes.values())) == [2]
    for n in (0, 64, 511, 513):
        with pytest.raises(ValueError):
            protocol.addresses(n)


def test_disjoint_sealed_master_and_only_parked_programming_allowed():
    port = _port()
    a, b = _images(8)
    stages = protocol.chains(8, a, b)
    with pytest.raises(ValueError):
        protocol.contract(port, stages[0], "read")
    with pytest.raises(ValueError):
        protocol.contract(port, stages[1], "program")
    with pytest.raises(ValueError):
        replace(port, cells=port.cells[::-1])
    with pytest.raises(ValueError):
        replace(port, cells=[port.cells[0]] * 16)
    with pytest.raises(ValueError):
        replace(
            port,
            fixture=replace(port.fixture, inputs=list(port.fixture.inputs[:-1]) + [port.points[0]]),
        )
    with pytest.raises(ValueError):
        replace(
            port, fixture=replace(port.fixture, details=dict(port.fixture.details, status="FAIL"))
        )
    with pytest.raises(ValueError):
        protocol.program([True] * 16, 8)
    with pytest.raises(ValueError):
        protocol.chains(8, a, a)
    stages[1].read(3)
    with pytest.raises(ValueError, match="unparked"):
        stages[1].write(a)


def test_little_endian_word_width_and_signature_are_checked_for_all_values():
    values = tuple(range(16))
    assert protocol.encode(values, 8, 4) == "".join(f"{digit:x}0" for digit in values)
    assert protocol.encode(values, 8, 1) == "".join(format(row, "08b")[::-1] for row in values)
    for bad in ([-1] * 16, [256] * 16, [1] * 15, [0] * 17):
        with pytest.raises(ValueError):
            protocol.encode(bad, 8, 4)


def test_all_sixteen_program_levels_are_bound_to_concrete_stone_item_counts():
    assert records.counts(0) == (0,) * 27 and records.counts(15) == (64,) * 27
    for v in range(16):
        stacks = records.counts(v)
        assert len(stacks) == 27 and list(stacks) == sorted(stacks, reverse=True)
        assert int(sum(stacks) > 0) + 14 * sum(stacks) // 1728 == v
        tags = [dict(Slot=i, id="minecraft:stone", count=n) for i, n in enumerate(stacks) if n]
        assert records._slots({"Items": tags}) == list(stacks)
    for item in (
        {"id": "minecraft:diamond", "Slot": 0},
        {"id": "minecraft:stone", "Slot": 27},
        {"id": "minecraft:stone", "Slot": 0, "count": 65},
        {"id": "minecraft:stone", "Slot": 0, "components": {"name": "x"}},
    ):
        with pytest.raises(ValueError):
            records._slots({"Items": [item]})
    with pytest.raises(ValueError):
        records._slots({"LootTable": "unexpected"})
    with pytest.raises(ValueError):
        records._slots({"Items": [{"id": "minecraft:stone", "Slot": 1}] * 2})


def test_arbitrary_contents_retain_exact_slots_even_when_the_comparator_value_is_unchanged():
    port = _port()
    a, b = _images(8)
    stored = [
        [list(q), list(records.counts(int(v, 16)))]
        for q, v in zip(port.points, port.encode(a), strict=True)
    ]
    entity = [[list(q), "minecraft:barrel", -1] for q in port.points]
    sample = [dict(x=0, z=0, version=DATA_VERSION, sections=[], pending=[], entities=entity)]
    bounds = ((0, 62, 0), (15, 65, 15))
    assert records._split_projection(sample, bounds, port, stored, a) == ({}, {})
    with pytest.raises(ValueError):
        records._split_projection(sample, bounds, port, stored, b)
    changed = deepcopy(stored)
    changed[2][-1][0] += 1
    with pytest.raises(ValueError, match="ROM slots"):
        records._split_projection(sample, bounds, port, changed, a)
    sample[0]["entities"].append(entity[-1])
    with pytest.raises(ValueError, match="foreign ROM"):
        records._split_projection(sample, bounds, port, stored, a)


def _write(path, fields, entries):
    with path.open("w", encoding="ascii", newline="") as fp:
        out = csv.writer(fp)
        out.writerow(fields.split())
        out.writerows(entries)


def _records(path, port, trial, mode):
    old = trial.images[0]
    launch = {"take": "hy4_fake"}
    (path / "launch.json").write_text(json.dumps(launch))
    (path / "status.json").write_text(
        json.dumps(dict(rom_blind=True, rom_cells=len(port.points), rom_writes=len(trial.writes)))
    )
    _write(path / "initial.csv", "tick", [(10,)])
    times = [(11 + 20 * i, 30 + 20 * i, 19) for i in range(len(trial.vectors))]
    _write(path / "timing.csv", "start_tick sample_tick elapsed_gt", times)
    _write(path / "states.csv", "expected_q observed_q q_checked", [("", "", "false")] * len(times))

    def rec(tick, index, action, image, diff=0):
        levels = port.encode(image)
        items = (
            bytes(n for v in levels for n in records.counts(int(v, 16))).hex()
            if port.bits == 4
            else ""
        )
        return (tick, index, action, levels, diff, items)

    rows = [rec(10, -1, "startup", old)]
    for i, (t, last, _) in enumerate(times):
        if i in trial.writes:
            values = trial.images[i]
            diff = sum(a != b for a, b in zip(port.encode(old), port.encode(values), strict=True))
            rows.extend([rec(t, i, "before", old), rec(t, i, "written", values, diff)])
            old = values
        if mode != "read":
            rows.append(rec(last, i, "settled", old))
    rows.append(rec(times[-1][1], len(times) - 1, "final", old))
    return rows


def _put_inventory(path, rows):
    _write(path / "rom.csv", "tick vector kind levels changed_cells slots", rows)
    (path / "storage.json").write_text(
        json.dumps(dict(take="hy4_fake", rom_sha256=io.digest(path / "rom.csv")))
    )


@pytest.mark.parametrize("code", [1, 4])
def test_readonly_and_program_traces_require_physical_observations_and_are_not_interchangeable(
    tmp_path, code
):
    port = _port(8, code)
    first, second = _images(8)
    install, verify, *_ = protocol.chains(8, first, second)
    read = protocol.workload(8, second, verify.held, [1, 3, 8])
    for mode, trial in (("program", install), ("verify", verify), ("read", read)):
        rows = _records(tmp_path, port, trial, mode)
        _put_inventory(tmp_path, rows)
        receipt = records._record(tmp_path, port, trial, mode)
        assert len(receipt["programmed"]) == (2 if mode == "program" else 0)
        assert receipt["inventory_reads"] == len(rows)
        if mode == "read":
            assert len(rows) == 2
        for mutation in (rows[:-1], rows + [rows[-1]], [rows[-1], *rows[1:]]):
            _put_inventory(tmp_path, mutation)
            with pytest.raises(ValueError):
                records._record(tmp_path, port, trial, mode)


@pytest.mark.parametrize("width", [8, 16, 32])
def test_signed_images_cover_all_amplitudes_in_every_lane(width):
    left, right = flash.programs(width)
    assert left != right
    assert flash.programs(width) == (left, right)
    for image in left, right:
        for shift in range(0, width, 4):
            assert sorted(v >> shift & 15 for v in image) == list(range(16))
    assert tuple(v & 255 for v in left) == (
        14,
        116,
        99,
        89,
        18,
        183,
        214,
        64,
        152,
        235,
        193,
        172,
        45,
        250,
        63,
        133,
    )
    assert tuple(v & 255 for v in right) == (
        106,
        196,
        14,
        175,
        56,
        220,
        177,
        227,
        114,
        89,
        39,
        240,
        139,
        157,
        21,
        70,
    )


@pytest.mark.parametrize("bad", ["wrong_barrel", "hopper", "changed_cert", "unmapped_switch"])
def test_no_writable_backdoor_outside_the_signed_socket(bad):
    port = _port()
    board = deepcopy(port.fixture)
    if bad == "wrong_barrel":
        board.blocks[port.points[-1]] = "barrel[facing=north]"
    elif bad == "hopper":
        board.blocks[(22, 64, 0)] = "hopper"
    elif bad == "changed_cert":
        board.details["socket_sha256"] = "8" * 64
    elif bad == "unmapped_switch":
        board.blocks[(22, 64, 0)] = "lever"
    with pytest.raises(ValueError):
        replace(port, fixture=board)


def test_live_data_mutation_without_an_authorized_program_command_is_rejected():
    port = _port()
    first, second = flash.programs(8)
    read = protocol.workload(8, second, "10101010", [0, 1, 2])
    read.images[3] = first
    with pytest.raises(ValueError, match="without a witnessed"):
        protocol.contract(port, read, "read")


def test_inventory_hashes_do_not_turn_a_failed_run_into_a_cold_release(tmp_path):
    (tmp_path / "launch.json").write_text("{}")
    flash._failed(tmp_path, ValueError("a physical gate failed"))
    assert flash.verify_failure(tmp_path)["status"] == "FAILED"
    (tmp_path / "launch.json").write_text('{"unexpected":true}')
    with pytest.raises(ValueError):
        flash.verify_failure(tmp_path)


def test_blind_nonzero_restart_separates_observed_and_expected_lamp_columns(tmp_path):
    from tools.hybrid4 import meter

    board = Fixture(
        {(0, 64, 0): "lever", (1, 64, 0): "redstone_lamp"},
        [(0, 64, 0)],
        [(1, 64, 0)],
        [("0", "1"), ("1", "0"), ("0", "0")],
        64,
        dict(delay_rt=10),
        group=3,
    )
    head = [
        (1, -1, "READY", "1 chunks at BLOCK_TICKING"),
        (1, -1, "WAIT", "RELOAD"),
        (30, -1, "SETTLED", "elapsed=29, quiet=29, writes=0"),
    ]
    timing = []
    samples = []
    for i, (drive, value) in enumerate(board.vectors):
        t = 31 + i * 24
        timing.append(dict(start_tick=t, sample_tick=t + 23, elapsed_gt=23, quiet_gt=17))
        head.append((t, i, "DRIVE", drive))
        if i == 1:
            head.append((t + 6, i, "W0", "1, 64, 0 Block{minecraft:redstone_lamp}[lit=false]"))
        head.append((t + 23, i, "SAMPLE", "PASS elapsed=23 quiet=17"))
        samples.append([t + 23, drive, "", value, "", "PASS"])
    head.append((t + 23, 2, "COMPLETE", "all vectors"))
    _write(tmp_path / "events.csv", "tick vector kind detail", head)

    def replay():
        _write(
            tmp_path / "samples.csv", "tick inputs expected observed cell_power_hex status", samples
        )
        return meter._events(
            tmp_path,
            board,
            timing,
            {"observed": "1"},
            1,
            0,
            3,
            1,
            [],
            [""] * 3,
            reload=True,
            blind=True,
        )[0]

    assert replay()["capture_delay_rt"] == 1
    samples[1][2] = "0"
    with pytest.raises(ValueError, match="missing or changed sample"):
        replay()
    samples[1][2] = ""
    samples[1][3] = "1"
    with pytest.raises(ValueError, match="missing or changed sample"):
        replay()
