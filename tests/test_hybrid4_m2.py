"""Stage-one array gates, including write-to-read turnaround and parked retention."""

import pytest

from tools.hybrid4 import memory, mem_ticks, mem_workload as wl, mem_proof


@pytest.mark.parametrize(("reads", "joint"), [(1, False), (2, False), (2, True)])
def test_address_pairs_full_code_retention_and_parked_ends(reads, joint):
    width = 32
    group = 5 if joint else 6
    stream = wl.timed(width, reads, joint=joint)
    assert len(stream) == group * (32 + 512 + 1)
    stats = wl.coverage(width, reads)
    assert stats["address_pairs_and_modes"] == 512
    assert stats["immediate_reads"] == [16] * reads
    assert stats["written_rows"] == 16
    cold = wl.cold(width, reads, joint=joint)
    assert len(cold) == 4
    assert all(a[-1] == b[0] for a, b in zip(cold, cold[1:]))
    for stage in cold:
        assert len(set(stage[:group])) == len(set(stage[-2 * group :])) == 1
        assert set(stage[-1].drive) == {"0"}
        for j in range(0, width, 4):
            assert sorted((v >> j) & 15 for v in stage[-1].words) == list(range(16))
    for i, f in enumerate(stream):
        if i % group != 1 and i:
            assert stream[i - 1].words == f.words
        if i % group != group - 2:
            assert not i or stream[i - 1].held == f.held
        if i % group == 1:
            assert f.drive[-2:] == "10"
            assert f.drive[:-3] == stream[i + 1].drive[:-3]
            assert stream[i + 1].drive[-3:] == ("000" if joint else f.drive[-3] + "00")


def test_matched_release_keeps_every_operand_and_output():
    full = wl.timed(16, 2)
    clipped = wl.timed(16, 2, joint=True)
    assert [f for i, f in enumerate(full) if i % 6 != 2] == clipped


@pytest.mark.parametrize(("reads", "version", "group"), [(1, 4, 6), (2, 7, 5)])
def test_true_masks_follow_both_ports_across_write_and_capture(reads, version, group):
    board = memory.build(16, 8, reads, variant=version)
    e = mem_proof.Extracted(board)
    pins, oracle = mem_proof.probes(board)
    vectors = wl.timed(8, reads, joint=group == 5)[: group * 34]
    for frame in vectors[::7]:
        want = oracle(frame.drive, frame.held, frame.words)
        actual = e.levels(frame.drive, frame.held, frame.words)
        assert "".join(format(actual[p], "x") for p in pins) == want
    result = mem_ticks.estimate(board, vectors, joint=group == 5)
    assert result["cycles"] == 34 and result["events"] > 0
    assert result["extra_output_edges"] == 0


@pytest.mark.parametrize("version", [4, 5, 6])
def test_earlier_inlet_and_coincident_edges_fail_joint_margin(version):
    with pytest.raises(ValueError, match="unsafe joint release"):
        mem_ticks.joint_clearance(memory.build(16, 8, 2, variant=version))


def test_each_nibble_closes_before_data_turnaround():
    proof = mem_ticks.joint_clearance(memory.build(16, 32, 2, variant=7))
    assert proof["min_feedback_margin_rt"] == proof["min_data_margin_rt"] == 4
    assert len(proof["rows"]) == 128
    assert all(r["earliest_disturbance"] > r["latest_clock_close"] for r in proof["rows"])
