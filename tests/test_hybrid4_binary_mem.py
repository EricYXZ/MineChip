"""Aperture and array regressions for the native binary M2 controls."""

from copy import deepcopy
import json
import subprocess

import pytest

from rededa import redproof
from rededa.export import anvil
from tools.hybrid4 import binary_mem as bm, mem_workload as stimulus


@pytest.fixture(scope="module", params=(1, 2))
def memory(request):
    return bm.build(16, 8, request.param)


def test_full_width_proof_and_independent_read_masks(memory, tmp_path, monkeypatch):
    folder = tmp_path / "array"
    proof = bm.certify(memory, folder)
    width, reads = memory.width, memory.reads
    assert proof["status"] == "PROVED" and proof["lvs"] == "PASS"
    assert proof["memory_cells"] == width * 16
    assert proof["data_tracks"] == width * (1 + reads)
    assert proof["sense_masks"] == 16 * width * reads
    assert proof["output_locks"] == width * reads and not proof["capture_skew_rt"]
    assert proof["integer"]["address_combinations"] == 16 ** (1 + reads)
    assert proof["integer"]["control_combinations"] == 8
    assert proof["transient"]["pulses"] == 32
    assert proof["transient"]["windows"] == 128 and proof["transient"]["extra_output_edges"] == 0
    assert proof["checked_bits"] == 16 * width * (5 + 2 * reads) + 6 * width * reads
    assert proof["pulse_width_rt"] == 8 and proof["last_close_rt"] == 67

    def forbid(*args, **kwargs):
        pytest.fail("portable memory proof invoked another program")

    monkeypatch.setattr(subprocess, "Popen", forbid)
    restored = bm.load(folder)
    assert restored == memory
    assert bm.certify(restored, folder, replay=True) == proof
    data = json.loads((folder / "physical.json").read_bytes())
    data["outputs"]["retain0"] = data["outputs"]["write0"]
    (folder / "physical.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="changed memory certificate"):
        bm.certify(restored, folder, replay=True)
    with (folder / "pins.json").open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ValueError, match="changed memory image"):
        bm.load(folder)


def test_six_phase_actual_storage_and_immediate_readback(memory):
    pins, observe = bm.probes(memory)
    assert len(pins) == len(set(pins)) == 2 * len(memory.outputs)
    first = memory.reads
    pair = lambda x, y: (x, y)[:first]
    ops = [
        (0x51, 0, pair(0, 0), 1),
        (0xC6, 15, pair(15, 0), 1),
        (0x80, 4, pair(0, 15), 1),
        (0xAE, 0, pair(0, 15), 0),
    ]
    events = stimulus.apply(8, first, ops)
    evaluate = bm.imager(memory)
    for index, phase in enumerate(events):
        states, readers = evaluate(phase.drive, phase.held, phase.words)
        assert set(states) == set(memory.blocks) and not readers
        actual = "".join(
            "f" if anvil._parse(states[p])[1]["powered"] == "true" else "0" for p in pins
        )
        assert actual == observe(phase.drive, phase.held, phase.words)
        for j, p in enumerate(memory.late[:128]):
            _, attrs = anvil._parse(states[p])
            assert attrs["locked"] == "true"
            assert attrs["powered"] == str(bool(phase.words[j // 8] >> (j % 8) & 1)).lower()
        for p in memory.late[128:]:
            assert anvil._parse(states[p])[1]["locked"] == str(index % 6 != 4).lower()
    assert events[-1].words[0] == 0x51 and events[-1].words[4] == 0x80
    assert events[-1].words[15] == 0xC6 and events[-1].held[:8] == bm._bits(0x51, 8)
    if first == 2:
        assert events[-1].held[8:] == bm._bits(0xC6, 8)
    model = bm.estimate(memory, events)
    assert model["transactions"] == 4 and model["capture_rt"] == (11 if first == 1 else 17)
    assert sum(model["phase_gt"]) == model["mean_gt"]


@pytest.mark.parametrize(
    "goal", ["retain0", "write0", "disabled1", "sense0_0", "post_sense0_1", "closed0"]
)
def test_internal_counterexamples_are_visible_even_with_unchanged_lamps(tmp_path, goal):
    board = bm.build(16, 8, 1)
    graph, _ = bm.extract(board)
    # Flip just the named observation, leaving every external connected endpoint intact.
    pin = max(graph["nodes"]) + 1
    graph["nodes"][pin] = ["NOT", [graph["outputs"][goal]]]
    graph["outputs"][goal] = pin
    reference = bm._reference(16, 8, 1)
    result = redproof.prove(reference, graph, tmp_path)
    assert result["status"] == "COUNTEREXAMPLE"
    checked = redproof.replay(reference, graph, tmp_path)
    assert [row["name"] for row in checked["counterexample"]["mismatches"]] == [goal]


def test_broken_clock_polarity_skew_and_data_alias_rejected(memory):
    bad = deepcopy(memory)
    bad.blocks[0, 31, 0] = "glass"
    with pytest.raises(ValueError, match="unobserved memory backing"):
        bm.extract(bad)
    bad = deepcopy(memory)
    bad.inputs[-2], bad.inputs[-3] = bad.inputs[-3], bad.inputs[-2]
    with pytest.raises(ValueError):
        bm.extract(bad)
    bad = deepcopy(memory)
    e, _, _, outputs, _, _ = bm._trace(bad)
    p = e.locks[outputs[0]]
    old = e.delay[p]
    bad.blocks[p] = bad.blocks[p].replace(f"delay={old}", f"delay={old % 4 + 1}")
    with pytest.raises(ValueError, match="skewed"):
        bm.extract(bad)
    bad = deepcopy(memory)
    bad.inputs[0], bad.inputs[1] = bad.inputs[1], bad.inputs[0]
    graph, _ = bm.extract(bad)
    with pytest.raises(ValueError, match="address or gate mismatch"):
        bm._address_table(bad, graph)
    if memory.reads == 2:
        bad = deepcopy(memory)
        bad.inputs[12:16], bad.inputs[16:20] = bad.inputs[16:20], bad.inputs[12:16]
        with pytest.raises(ValueError, match="foreign fan-in"):
            bm.extract(bad)
