"""Physical short-bank checks, including arbitrary-state and word-entry faults."""

from copy import deepcopy

import pytest

from rededa.pnr import near_bank, near_bank_lvs, near_place
from rededa.verify import lvs
from tools.hybrid4 import short_bank, short_bank_fit, short_bank_proof, short_bank_study


@pytest.mark.parametrize("count,width,pad", [(8, 8, 0), (15, 16, 1), (16, 8, 4)])
@pytest.mark.parametrize("packed", [False, True])
def test_two_real_decks_share_one_four_rt_pulse(count, width, pad, packed):
    rows = tuple(range(1, count + 1))
    source = near_bank.make(rows, width, clock_pad_rt=pad, south_read=True)
    candidate = short_bank.make(rows, width, clock_pad_rt=pad, packed=packed)
    old = near_bank_lvs._probe(source)
    new = near_bank_lvs._probe(candidate)
    contract = short_bank_proof.boundary(source, old)
    result = short_bank_proof.metrics(candidate, new)
    assert result["memory_bits"] == result["clock_sinks"] == count * width
    assert result["clock_rt"] == candidate.spec.clock_delay_rt
    assert result["skew_rt"] == 0 and result["width_rt"] == 4
    assert result["q_read_max_rt"] < short_bank_proof.metrics(source, old)["q_read_max_rt"]
    assert {r["q"][1] for r in new[0].reg.values()} == {40, 48}
    assert len(short_bank_study.timing(candidate, new, contract)) == width
    assert set(source.inputs) == set(candidate.inputs)
    assert all((p[1] - candidate.inputs[n][1]) % 4 == 0 for n, p in source.inputs.items())


def test_retiming_is_a_physical_constraint_and_cannot_be_overridden_by_a_header():
    master = short_bank.make(range(8), 8)
    real = near_bank_lvs._probe(master)
    side = next(iter(real[0].locks.values()))
    master.blocks[side] = master.blocks[side].replace("delay=1", "delay=2")
    with pytest.raises(lvs.RuleError, match="CLK.SKEW"):
        near_bank_lvs._probe(master)


def test_true_arbitrary_q_equivalence_including_masked_read_backfeed(tmp_path):
    folder = tmp_path / "test"
    rows = (4, 7, 2, 3, 5, 1, 6, 0)
    result = short_bank_study.run(folder, rows, 8, count=16, negative=True)
    proof = result["proof"]
    assert proof["state_bits"] == 64 and proof["checked_bits"] == 5 * 64 + 3 * 8
    assert result["crossfeed"]["result"]["status"] == "COUNTEREXAMPLE"
    assert result["proposed_events"]["extra_edges"]["suppress"] == 0
    assert result["proposed_events"]["extra_edges"]["sense"] == 0
    assert result["proposed_events"]["extra_edges"]["output"] == 0
    assert result == short_bank_study.run(folder, rows, 8, count=16, negative=True, replay=True)


def test_interstitial_collection_keeps_the_original_low_deck_holes():
    rows = tuple(range(16))
    normal = short_bank.plan(rows, 8)
    taps = (10, 14, None, 18, 26, 28, 32, 40)
    mixed = short_bank.plan(rows, 8, read_taps=taps)
    _, fixed, _ = short_bank_fit.clearance(normal)
    _, changed, _ = short_bank_fit.clearance(mixed)
    assert changed <= fixed
    master = short_bank.Array(mixed)
    baseline = near_bank.make(rows, 8, south_read=True)
    contract = short_bank_proof.boundary(baseline, near_bank_lvs._probe(baseline))
    trial = near_bank_lvs._probe(master)
    assert len(short_bank_study.timing(master, trial, contract)) == 8
    assert short_bank_proof.miter(contract, trial)[0].outputs


@pytest.mark.parametrize("mirror", [True, False])
def test_real_region_and_installed_clock_and_sense_crossings(mirror):
    from rededa.pnr import near_bank_proof

    rows = tuple(range(8))
    spec = near_bank.plan(rows, 8, q_y=-40, south_read=True)
    region = near_place.Region("x", 4, -40, 16, spec, -40)
    experiment = short_bank_fit.replan(region)
    assert experiment.back < region.back and experiment.top == region.plane
    master = short_bank.make(rows, 8)
    layout, masters, e, phy = short_bank_fit.build(master, mirror=mirror)
    assert phy.stats["cts"]["skew_rt"] == 0
    assert phy.stats["cts"]["insertion_rt"] == master.clock_delay_rt + 12
    desc = layout["near_banks"]["boundary"]
    actual = masters["boundary"]
    _, _, good = near_bank_proof._check(actual, e, desc["offset"], desc["names"])
    assert good["state_bits"] == 64
    alias = deepcopy(desc["names"])
    first, second, *_ = alias
    alias[first], alias[second] = alias[second], alias[first]
    with pytest.raises(lvs.RuleError):
        near_bank_proof._check(actual, e, desc["offset"], alias)


def test_scoped_route_uses_the_exact_new_master_and_restores_default_factories():
    from dataclasses import replace
    from types import SimpleNamespace

    from rededa.pnr import cluster_timing, memory_mesh, near_emit
    from tools.hybrid4 import short_bank_route

    original = (near_place.Region, near_place._tiles, near_place._clearance,
                cluster_timing._banks, near_emit.attach, memory_mesh.near_bank)
    rows = tuple(range(16))
    tall = SimpleNamespace(name="a", rows=rows, width=8, we=(1,))
    small = SimpleNamespace(name="b", rows=rows[:8], width=8, we=(2,))
    c = SimpleNamespace(partition=SimpleNamespace(banks=[small, tall]))
    with short_bank_route.enable() as log:
        entries = list(near_place._tiles(c))
        candidate, other = entries[0][1], entries[1][1]
        assert isinstance(candidate, short_bank.Plan) and not isinstance(other, short_bank.Plan)
        assert log["chosen"][0]["depth"] == candidate.extent_z+1
        region = near_place.Region("a", 0, -40, 20, replace(candidate, q_y=-40), -40)
        assert region.plane == region.y == region.spec.q_y == -48
        assert region.back == 20 + candidate.extent_z
        moved = replace(region, plane=region.plane + 4)
        assert moved.y == -48 and moved.plane == -44
        folded = memory_mesh.near_bank.Array(replace(candidate, q_y=40), None)
        assert folded.blocks == short_bank.make(rows, 8).blocks
        assert not isinstance(memory_mesh.near_bank.Array(other, None), short_bank.Array)
        assert near_place._clearance(rows, 8, 1) == short_bank_fit.clearance(candidate)
    assert original == (near_place.Region, near_place._tiles, near_place._clearance,
                        cluster_timing._banks, near_emit.attach, memory_mesh.near_bank)


def test_read_budget_prices_restored_bits_and_pulse_window_at_signed_world_height():
    from types import SimpleNamespace

    from rededa.pnr.sram import port
    from tools.hybrid4 import short_bank_route

    rows = tuple(range(16))
    taps = (10, 12, 18, 22, None, 32, 38, 42)
    old = near_place.Region("x", 8, -40, 30, near_bank.plan(rows, 8, q_y=-40, south_read=True), -40)
    area = short_bank_fit.replan(old, taps=taps)
    outputs = tuple(area.spec.outputs)
    external = tuple(port("raddr", i, area.spec.addr_bits) for i in range(area.spec.addr_bits))
    address = {name: area.input(name) for name in external}
    targets = {n: (x, z-12) for n, (x, y, z) in address.items()}
    leads = dict.fromkeys(external, 0)
    keys = dict(zip(outputs, range(len(outputs)), strict=True))
    bank = SimpleNamespace(outputs=lambda: outputs, pin=lambda k: k)
    pack = SimpleNamespace(
        lower_targets=targets, plan=SimpleNamespace(c=SimpleNamespace(read_pins=keys)),
        ingress=SimpleNamespace(plan=SimpleNamespace()),
        read_lanes={k: (area.output(k)[0], area.output(k)[2]) for k in outputs},
        read_turns={k: (area.output(k)[2], -10) for k in outputs},
    )
    result = dict(short_bank_route._spots(area, bank, pack, -58, leads, 0, True))
    master = short_bank.make(rows, 8, read_taps=taps)
    source = near_bank.make(rows, 8, south_read=True)
    boundary = short_bank_proof.boundary(source, near_bank_lvs._probe(source))
    contacts = short_bank_study.timing(master, near_bank_lvs._probe(master), boundary)
    for i, record in enumerate(contacts):
        delay = max(record["address_max_rt"] + 9, record["q_rt"] + 5)
        assert result[0, i] == delay - area.output(outputs[i])[1] // 2
    targets[external[0]] = targets[external[0]][0] + 1, targets[external[0]][1]
    with pytest.raises(ValueError, match="signed infeed"):
        dict(short_bank_route._spots(area, bank, pack, -58, leads, 0, True))


def test_read_arms_compensate_signed_launch_delays_only_within_real_diode_budget():
    from tools.hybrid4 import short_bank_phase

    rows = tuple(range(16))
    source = near_bank.make(rows, 8, south_read=True)
    contract = short_bank_proof.boundary(source, near_bank_lvs._probe(source))
    original = short_bank.make(rows, 8)
    snapshot = dict(original.blocks)
    delays = (0, 5, 2, 0)
    corrected, report = short_bank_phase.plan(original, contract, delays)
    assert original.blocks == snapshot and set(original.blocks) == set(corrected.blocks)
    assert report["edits"] and report["controls"] == 128
    assert all(a == b for a, b in report["envelopes"])
    assert report["address_target_rt"] == 7
    tests = list(short_bank_study._stimuli(contract, 32, 123))
    left = short_bank_study.activity(contract, near_bank_lvs._probe(original), tests, 500,
                                     read_delay=delays)
    right = short_bank_study.activity(contract, near_bank_lvs._probe(corrected), tests, 500,
                                      read_delay=delays)
    assert left["extra_edges"]["suppress"] > 0
    assert not any(right["extra_edges"].values())
    assert left["final_memory_sha256"] == right["final_memory_sha256"]
    assert left["actual_openings"] == right["actual_openings"]
    full, report = short_bank_phase.plan(original, contract, (0, 0, 0, 6))
    assert report["address_target_rt"] == 12 and full.blocks != original.blocks
    with pytest.raises(ValueError, match="cannot fit"):
        short_bank_phase.plan(original, contract, (0, 0, 0, 7))
    with pytest.raises(ValueError, match="invalid read input times"):
        short_bank_phase.plan(original, contract, (0, -1, 2, 3))


def test_interleaved_bank_cannot_assume_that_a_primary_input_is_a_launched_register():
    from tools.hybrid4 import short_bank_phase

    rows = tuple(range(8))
    source = near_bank.make(rows, 8, south_read=True)
    contract = short_bank_proof.boundary(source, near_bank_lvs._probe(source))
    master = short_bank.make(rows, 8)
    e, _ = near_bank_lvs._probe(master)
    with pytest.raises(ValueError, match="not a pure registered forward path"):
        short_bank_phase.launches(e, {"inputs": master.inputs}, contract)


def test_address_phase_recounts_each_master_slave_return_and_stored_delay():
    from types import SimpleNamespace
    from test_hybrid_lvs_timing import _registered_rom
    from tools.hybrid4 import short_bank_phase

    layout = _registered_rom()
    info = layout["program_rom"]
    e = lvs.Extractor(layout)
    e.extract()
    keys = tuple(info["address_q"])
    electrodes = {k: (info["x"], info["y"], z)
                  for k, z in zip(keys, info["address_z"], strict=True)}
    contract = SimpleNamespace(read_address=keys)
    result = short_bank_phase.launches(e, {"inputs": electrodes}, contract)
    assert [a["delay_rt"] for a in result] == [20, 23]
    assert [a["polarity"] for a in result] == [1, 1]
    assert [a["source"] for a in result] == [e.reg[k]["q"] for k in keys]
    assert {a["aperture_rt"] for a in result} == {9}
    alias = dict.fromkeys(keys, electrodes[keys[0]])
    with pytest.raises(ValueError, match="aliased"):
        short_bank_phase.launches(e, {"inputs": alias}, contract)
    e.reg[keys[0]]["master_rt"] -= 1
    with pytest.raises(lvs.RuleError, match="HYBRID.TIMING"):
        short_bank_phase.launches(e, {"inputs": electrodes}, contract)


def test_projected_address_detects_a_masked_hazard_between_equal_endpoint_words():
    from dataclasses import asdict
    from rededa.verify.ticks import Device
    from tools.hybrid4 import short_bank_wave as w

    a, b, slow, fast, bit0, bit1 = ((x, 42, 5) for x in range(6))
    gates = {
        a: Device("source"), b: Device("source"),
        slow: Device("repeater", (a,), delay_rt=4), fast: Device("repeater", (b,)),
        bit0: Device("repeater", (slow, fast)), bit1: Device("torch", (a,), initial=15),
    }
    data = dict(
        format="minechip/address-projection-1", rows=list(range(4)), period_gt=64,
        pins=(bit0, bit1), sources=[[a, "first", 1, 0, 0], [b, "second", 1, 0, 4]],
        devices=[[q, asdict(d)] for q, d in gates.items()],
    )
    forward = w.wave(data, ["01", "10", "11", "00"])
    other = w.wave(data, ["01", "10", "11", "00"], reverse=True)
    assert forward["frames"] == other["frames"]
    assert [row["final"] for row in forward["frames"]] == [3, 1, 1, 2]
    assert forward["extra_frames"] == 1 and forward["extra"] == 2
    assert sum(i == 0 for _, i, _ in forward["frames"][1]["events"]) == 2
    bad = deepcopy(data)
    bad["devices"][0][1]["initial"] = 15
    with pytest.raises(ValueError, match="physical idle"):
        w.wave(bad, ["01", "10"])
    with pytest.raises(ValueError, match="invalid state width"):
        w.wave(data, ["00", "010"])
    with pytest.raises(ValueError, match="missing launch pattern"):
        w.wave(data, [], release="pruned")


@pytest.mark.parametrize("rows", (tuple(range(16)), (0, 7, 11, 6, 2, 8, 4, 15)))
def test_shared_heads_conserve_ordered_interfaces_and_charge_actual_branches(rows):
    from tools.hybrid4 import short_bank_phase

    baseline = near_bank.make(rows, 8, south_read=True)
    contract = short_bank_proof.boundary(baseline, near_bank_lvs._probe(baseline))
    initial = short_bank.make(rows, 8)
    shared = short_bank.make(rows, 8, shared=True, share_data=True)
    assert initial.inputs == shared.inputs and initial.outputs == shared.outputs
    assert initial.registers == shared.registers and initial.clock_delay_rt == shared.clock_delay_rt
    trial = near_bank_lvs._probe(shared)
    pins = short_bank_study.timing(shared, trial, contract)
    assert all(p["address_min_rt"] == p["address_max_rt"] for p in pins)
    assert len(short_bank_proof.miter(contract, trial)[0].outputs) == 4 * len(rows) * 8 + 24
    tests = list(short_bank_study._stimuli(contract, 20, 123))
    result = short_bank_study.activity(contract, trial, tests, 500)
    assert not any(result["extra_edges"].values())
    with pytest.raises(ValueError, match="pre-fork diode budget"):
        short_bank_phase.plan(shared, contract, (0, 1, 2, 0))


def test_signed_estimate_tracks_both_real_legs_of_the_south_gallery():
    master = short_bank.make(range(8), 8, shared=True, share_data=True)
    base = master.high[1] + 8 + 20
    exits = {n: (40 + 2 * (i % 3), 20 + 2*i, -10) for i, n in enumerate(master.outputs)}
    layout, _, e, _ = short_bank_fit.build(master, exits=exits)
    items = layout["near_banks"]["boundary"]["outputs"]
    for name in items:
        socket = tuple(items[name])
        turn, row, _ = exits[name]
        target = socket[0], row
        delay = short_bank_fit._check_escape(e, socket, e.outputs[name], target, turn, base)
        assert delay == (base - socket[1] + abs(socket[2] - turn) + abs(turn - row)) // 2
    name = next(iter(items))
    socket = tuple(items[name])
    turn, row, _ = exits[name]
    with pytest.raises(ValueError, match="incorrect sign or delay"):
        short_bank_fit._check_escape(e, socket, e.outputs[name], (socket[0], row), turn + 20, base)


def test_self_contained_wave_and_proof_replay_refuses_edited_evidence(tmp_path):
    from dataclasses import asdict
    from rededa.verify.ticks import Device
    from tools.hybrid4 import short_bank_replay, short_bank_wave

    proof = tmp_path / "arbitrary"
    short_bank_study.run(proof, range(8), 8, count=8, negative=True, shared=True, share_data=True)
    current = short_bank_replay.replay(proof / "study.json")
    assert current["status"] == "REPLAYED" and current["state_bits"] == 64
    assert current["negative"] == "COUNTEREXAMPLE" and current["checked_bits"] == 344
    with pytest.raises(ValueError, match="inventory differs"):
        short_bank_replay.replay(proof, expected_sha256="0" * 64)

    sample = tmp_path / "projection"
    pts = tuple((x, 1, 6) for x in range(3))
    data = dict(
        format="minechip/address-projection-1", layout_sha256="c" * 64, osc_sha256="b" * 64,
        rows=list(range(8)), width=8, groups=1, period_gt=64, pins=pts,
        sources=[[v, str(i), 1, 0, 0] for i, v in enumerate(pts)],
        devices=[[v, asdict(Device("source"))] for v in pts],
        observations=["000", "111", "010", "101"],
    )
    short_bank_wave.compare(data, sample, count=4, shared=True, share_data=True)
    row = short_bank_replay.replay(sample)
    assert row["status"] == "REPLAYED" and row["kind"] == "wave" and row["source_bits"] == 3
    body = sample / "projection.json"
    body.write_bytes(body.read_bytes().replace(b'"period_gt":64', b'"period_gt":60'))
    with pytest.raises(ValueError, match="stimulus digest differs"):
        short_bank_replay.replay(sample)
