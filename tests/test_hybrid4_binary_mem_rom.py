"""The open ROM socket and the data locks are physically separate from timed drives."""

from copy import deepcopy
import subprocess

import pytest

from rededa import redproof
from rededa.export import anvil
from tools.hybrid4 import binary_mem_rom as rom, flash_protocol as protocol, lab_io
from tools.weave3_micro.meter import digest
from tools.weave3_micro.model import Fixture


@pytest.fixture(scope="module")
def small():
    return rom.build(16, 8)


@pytest.mark.parametrize("n", [8, 16, 32])
def test_live_socket_has_one_real_control_per_bit(n):
    b = rom.build(16, n)
    graph, meta = rom.extract(b)
    media = {x for row in b.cells for x in row}
    assert 16 * n == len(media) == meta["socket_bits"] == meta["mask_count"]
    assert len(graph["inputs"]) == 16 * n + 5 and len(graph["state"]) == n
    assert len(graph["outputs"]) == 16 * n + 4 * n
    assert len(b.inputs) == 5 and len(b.outputs) == n and len(b.late) == n
    assert media.isdisjoint(b.inputs) and not meta["capture_skew_rt"]
    assert meta["read_tracks"] == n
    assert media.union(b.inputs) == {p for p, raw in b.blocks.items() if raw.startswith("lever")}
    assert meta["socket_sha256"] == lab_io.sha(b.cells)
    assert all(
        x.partition("[")[0] not in ("comparator", "redstone_wire", "piston", "barrel")
        for x in b.blocks.values()
    )


def test_open_and_closed_rom_proof_including_portable_replay(small, tmp_path, monkeypatch):
    first, second = protocol.programs(8)
    root = tmp_path / "rom"
    open_report = rom.certify(small, root)

    def forbid(*args, **kwargs):
        pytest.fail("unexpected subprocess during offline replay")

    monkeypatch.setattr(subprocess, "Popen", forbid)
    b = rom.load(root)
    assert b == small and rom.certify(b, root, replay=True) == open_report
    assert open_report["checked_bits"] == 168 and open_report["integer"]["assignments"] == 512
    closed = []
    for i, program in enumerate((first, second)):
        folder = tmp_path / f"image{i}"
        record = rom.verify_image(b, program, folder)
        assert rom.verify_image(b, program, folder, replay=True) == record
        assert record["socket_sha256"] == open_report["socket_sha256"]
        assert record["checked_bits"] == open_report["checked_bits"]
        closed.append(record)
    assert len({r["program_sha256"] for r in closed}) == 2
    assert len({r["miter_sha256"] for r in [open_report, *closed]}) == 3
    with pytest.raises(ValueError, match="changed binary ROM contents"):
        rom.verify_image(b, second, tmp_path / "image0", replay=True)
    details = dict(open_report, certificate_sha256=digest(root / "summary.json"))
    fixture = Fixture(
        b.blocks,
        b.inputs,
        b.outputs,
        [],
        2 * details["delay_rt"] + 64,
        details,
        group=3,
        late=b.late,
    )
    probes, samples = rom.probes(b)
    port = protocol.Port(fixture, b.cells, 1, rom.imager(b), tuple(probes), samples)
    assert len(port.probes) == 16 and len(port.points) == 128
    for config in (first, second):
        for address in range(16):
            drive = protocol.bits(address, 4) + "1"
            held = protocol.bits(config[address], 8)
            states, levels = port.image(config, drive, held)
            physical = "".join(
                "1" if anvil._parse(states[p])[1]["powered"] == "true" else "0" for p in port.points
            )
            assert physical == port.encode(config) and not levels
            assert samples(config, drive, held) == (held * 2).replace("1", "f")
            assert set(states) == b.blocks.keys()
            assert all(anvil._parse(states[p])[1]["locked"] == "false" for p in b.late)
    with (root / "geometry.json").open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ValueError, match="changed binary ROM image"):
        rom.load(root)


def test_pure_rom_runs_a_complete_balanced_physical_sweep(small):
    image = protocol.programs(8)[1]
    workload = protocol.workload(8, image, "0" * 8, protocol.addresses(256))
    report = rom.estimate(small, workload, warmup=16, sentinel=1)
    assert report["transactions"] == 256 and report["capture_rt"] == 11
    assert sum(report["phase_gt"]) == report["mean_gt"]


def test_open_proof_catches_swapped_rows_and_unobserved_read_masks(small, tmp_path):
    changed = deepcopy(small)
    changed.cells = (small.cells[1], small.cells[0], *small.cells[2:])
    graph, _ = rom.extract(changed)
    gold = rom._reference(8)
    proof = redproof.prove(gold, graph, tmp_path / "rows")
    assert proof["status"] == "COUNTEREXAMPLE"
    assert redproof.replay(gold, graph, tmp_path / "rows")["status"] == "COUNTEREXAMPLE"
    graph, _ = rom.extract(small)
    graph["outputs"]["mask0"] = graph["outputs"]["mask8"]
    report = redproof.prove(gold, graph, tmp_path / "mask")
    assert report["status"] == "COUNTEREXAMPLE"
    assert [d["name"] for d in report["counterexample"]["mismatches"]] == ["mask0"]


def test_rom_rejects_unwired_content_and_conflicting_aperture(small):
    bad = deepcopy(small)
    bad.cells = (bad.cells[1], *bad.cells[1:])
    with pytest.raises(ValueError, match="aliased"):
        rom.extract(bad)
    bad = deepcopy(small)
    bad.blocks[0, 40, 0] = "cyan_concrete"
    with pytest.raises(ValueError, match="unobserved"):
        rom.extract(bad)
    bad = deepcopy(small)
    contacts = list(bad.cells[0])
    p = contacts[0]
    bad.blocks[p] = "lever[face=wall,facing=north,powered=true]"
    with pytest.raises(ValueError, match="precharged"):
        rom.extract(bad)
