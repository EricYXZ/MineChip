"""Physical storage, independent boundary checks and gated timing witnesses."""

from itertools import product
import json
from types import SimpleNamespace

import pytest

from rededa import evidence_audit, formal, lvs
from rededa.pnr import near_bank, near_bank_lvs, near_bank_proof
from rededa.pnr.clocktree import ring, straight
from rededa.pnr.die import Geometry
from rededa.synth import registers
from rededa.verify import levels, preview, ticks


def _extract(chip):
    e = lvs.Extractor(vars(chip), chip.blocks)
    e.trace_devices()
    return e, near_bank_lvs.extract(e)


def _bits(name, width, value):
    return {name if width == 1 else f"{name}[{i}]": value >> i & 1 for i in range(width)}


def _word(bank, words):
    return {
        name: bit
        for row, word in zip(bank.spec.rows, words, strict=True)
        for name, bit in _bits(f"mem[{row}]", bank.spec.width, word).items()
    }


def _check_step(bank, circuit, words, rd, wr, data, enables):
    a = bank.spec
    pins = {
        **_bits("we", a.groups, enables),
        **_bits("din", a.width, data),
        **_bits("waddr", a.addr_bits, wr),
        **_bits("raddr", a.addr_bits, rd),
    }
    prior = dict(zip(a.rows, words, strict=True))
    frame = circuit.values(pins, _word(bank, words))
    assert frame["outputs"] == _bits("dout", a.width, prior.get(rd, 0))
    mask = sum(((enables >> (i * a.groups // a.width)) & 1) << i for i in range(a.width))
    if wr in prior:
        prior[wr] = (data & mask) | (prior[wr] & ~mask)
    assert frame["next"] == _word(bank, prior.values())
    settled = circuit.values(pins, frame["next"])
    assert settled["outputs"] == _bits("dout", a.width, prior.get(rd, 0))


@pytest.mark.parametrize(
    "rows, groups, delay, box",
    [
        (range(1, 32), 1, 113, (157, 38, 131)),
        (range(8), 4, 67, (149, 38, 39)),
    ],
)
def test_native_bank_dimensions_and_independent_timing(rows, groups, delay, box):
    bank = near_bank.make(rows, groups=groups)
    assert tuple(bank.size) == box
    assert len(bank.registers) == len(rows) * 32
    assert len(bank.blocks) < 140_000 * len(rows) / 31
    assert len({(x // 16, z // 16) for x, _, z in bank.blocks}) <= 90
    assert all(
        lvs.parse(b)[0] not in {"lever", lvs.LAMP, "redstone_wire"} for b in bank.blocks.values()
    )
    assert all(p[2] == 0 for p in bank.inputs.values())
    assert bank.inputs["clk"] == (96, 8, 0)
    assert bank.outputs["dout[31]"] == (156, 44, 4)
    result = near_bank_lvs.interface(bank)
    assert result["clock_delay_rt"] == bank.clock_delay_rt == delay
    assert result["width_rt"] == 4
    assert result["inputs"]["din[31]"]["hold_rt"] == 1
    assert result["inputs"]["din[31]"]["max_rt"] == 6 + 2 * (len(rows) - 1)
    assert result["inputs"]["raddr[0]"]["kind"] == "read"


def test_sparse_register_file_holds_and_returns_zero_for_unmapped_addresses():
    bank = near_bank.make((1, 3), width=2)
    chip = near_bank.fixture(bank)
    _, phy = _extract(chip)
    for words in product(range(4), repeat=2):
        for rd, wr, data, we in product(range(4), range(4), range(4), range(2)):
            _check_step(bank, phy, words, rd, wr, data, we)


def test_all_write_groups_share_one_real_old_value_on_both_extractors():
    bank = near_bank.make((2, 0, 1), width=8, groups=4)
    chip = near_bank.fixture(bank)
    _, mixed = _extract(chip)
    legacy = lvs.extract(vars(chip), chip.blocks)
    for circuit in (legacy, mixed):
        assert circuit.stats["cts"]["skew_rt"] == 0
        for mask in range(16):
            for wr in range(4):
                for rd in (wr, wr ^ 1):
                    _check_step(bank, circuit, [0x63, 0xA5, 0xF0], rd, wr, 0x5C, mask)
    graph = formal._read_graph(mixed.graph)
    assert mixed.graph["write_enable"].keys() == graph.state.keys()
    for name, k in mixed.graph["write_enable"].items():
        assert k in graph.nodes
        assert graph.nodes[k] == ("NOT", (mixed.ids[mixed.stats["clock_paths"][name]["lock"]],))
    trace = preview.preview(
        chip.layout("partial"), steps=1, inputs={"we[0]": 1, "we[2]": 1, "din[4]": 1}
    )
    assert not trace["warning_counts"]
    assert trace["memory"]["opened"] == trace["memory"]["closed"] == 4
    assert trace["memory"]["q_changes"] == 1
    assert trace["final_outputs"] == _bits("dout", 8, 16)


@pytest.mark.parametrize("pad", [0, 1, 2, 3, 4, 5, 12, 43, 146])
def test_deskew_adjustments_change_neither_capture_width_nor_footprint_pins(pad):
    p = near_bank.make(range(2), width=2, clock_pad_rt=pad)
    e, result = _extract(near_bank.fixture(p))
    assert p.clock_delay_rt == result.stats["cts"]["insertion_rt"] == 17 + pad
    assert {r["open_rt"] for r in e.reg.values()} == {17 + pad}
    assert {r["close_rt"] for r in e.reg.values()} == {21 + pad}
    assert p.inputs["clk"][1] == (20 if pad >= 4 else 24)


def _mixed():
    """Put a native master/slave before array D and share its real clock."""
    p = Geometry(clock="clk", base=18)
    array = near_bank.make(range(2), width=2)
    bulb = near_bank.make_toggle(30, 11)
    for m in (array, bulb):
        ext = near_bank.fixture(m)
        skip = {ext.inputs["clk"], ext.inputs.get("din[0]")}
        for loc, voxel in ext.blocks.items():
            if loc not in skip:
                p.put(loc, voxel)
        p.inputs.update({k: v for k, v in ext.inputs.items() if v not in skip})
        p.outputs.update(ext.outputs)
        p.registers.update(ext.registers)

    cell = Geometry(clock="clk", base=18)
    cell.depth, cell.top, cell.pins = 2, 26, {}
    cell.plan.c = SimpleNamespace(state={"ff": 1}, outputs={"read": 1})
    registers.close(cell)
    cell.solid((0, 26, 0), "input")
    cell.solid((0, 18, 0), "register")
    cell.put((0, 26, 1), "lever[face=wall,facing=south]")

    def place(pt):
        return lvs.shift(pt, (61, 0, 5))

    for pos, voxel in cell.blocks.items():
        if pos != cell.inputs["clk"]:
            p.put(place(pos), voxel)
    p.inputs["d"] = place((0, 26, 1))
    p.outputs["read"] = place(cell.pins[1])
    p.registers["ff"] = {k: place(q) for k, q in cell.registers["ff"].items()}
    p.inputs["clk"] = (20, 24, -5)
    p.put(p.inputs["clk"], "lever[face=wall,facing=north]")
    for x in (4, 20, 36, 56):
        p.solid((x, 24, -4), "clock")
    for a, b in ((20, 4), (20, 36), (36, 56)):
        straight(p, (a, 24, -4), (b, 24, -4))
    for x in (4, 36, 56):
        straight(p, (x, 24, -4), (x, 24, 0))

    p.solid((61, 18, -8), "z")
    p.solid((32, 18, -8), "x")
    straight(p, place((0, 18, 0)), (61, 18, -8), "z", "support_z")
    straight(p, (61, 18, -8), (32, 18, -8), "x", "support_x")
    high = p.up((32, 18, -8), 18)
    straight(p, high, array.inputs["din[0]"], "z", "support_z")
    p.near_banks = True
    p.refresh()
    return p, array, bulb


def test_common_clock_native_pair_gated_word_and_toggle_at_one_capture():
    chip, array, bulb = _mixed()
    e, result = _extract(chip)
    for m in (array, bulb):
        _, _, certificate = near_bank_proof._check(m, e, None, None)
        assert certificate["binding"]["offset"] == (0, 0, 0)
    tree = result.stats["cts"]
    assert tree["insertion_rt"] == 27
    assert tree["sinks"] == 7 and tree["skew_rt"] == 0
    assert tree["min_bank_hold_rt"] == 45
    assert e.reg["ff"]["master_rt"] == e.reg["ff"]["slave_rt"] == 27
    assert {r["open_rt"] for r in e.reg.values() if "open_rt" in r} == {27}
    initial = dict.fromkeys(e.reg, 0)
    high = dict.fromkeys(result.graph["inputs"], 1)
    first = result.values(high, initial)["next"]
    assert first == {
        "ff": 1,
        "mem[0][0]": 0,
        "mem[0][1]": 0,
        "mem[1][0]": 0,
        "mem[1][1]": 1,
        "q": 1,
    }
    second = result.values(high, first)["next"]
    assert second == {**first, "mem[1][0]": 1, "q": 0}

    # Observe each physical pin in the GT engine, including the quiet row.
    idle = levels.settled(e, {}, initial)
    levels.passive_levels(e, idle)
    devices = preview.devices_for(e, idle)
    probes = {
        "quiet": e.reg["mem[0][0]"]["lock"],
        "write": e.reg["mem[1][0]"]["lock"],
        "gate": e.reg["q"]["gate"],
        "q": e.reg["q"]["q"],
        "master": e.locks[e.reg["ff"]["master"]],
        "slave": e.locks[e.reg["ff"]["slave"]],
        "stored": e.reg["mem[1][0]"]["q"],
    }
    net = ticks.Network(devices, probes=probes)
    drive = [(0, pin, 15) for n, pin in chip.inputs.items() if n != chip.clock]
    drive += [
        (gt, chip.inputs["clk"], value)
        for gt, value in ((400, 15), (800, 0), (1200, 15), (1600, 0))
    ]
    trace = net.run(drive, 2000)

    def changes(name):
        samples = trace["samples"]
        return [
            (b["gt"], b["signals"][name] // 15)
            for a, b in zip(samples, samples[1:])
            if a["signals"][name] != b["signals"][name]
        ]

    assert changes("master") == [(454, 1), (854, 0), (1254, 1), (1654, 0)]
    assert changes("slave") == [(454, 0), (854, 1), (1254, 0), (1654, 1)]
    assert changes("quiet") == []
    assert changes("write") == [(454, 0), (462, 1), (1254, 0), (1262, 1)]
    assert changes("gate") == [(454, 1), (462, 0), (1254, 1), (1262, 0)]
    assert changes("q") == [(454, 1), (1254, 0)]
    assert changes("stored") == [(1256, 1)]
    # Both commanded falling edges per write are also seen by the generic
    # repeated-change detector. The exact pulse histories were checked above.
    assert trace["warning_counts"] == {"GLITCH": 4}
    assert {name: net.values[r["q"]] // 15 for name, r in e.reg.items()} == second


def test_clock_mutations_fail_before_signoff():
    chip, _, _ = _mixed()
    lock = chip.registers["mem[1][1]"]["lock"]
    chip.blocks[lock] = chip.blocks[lock].replace("delay=1", "delay=2")
    paths = near_bank_lvs.clock_paths(vars(chip), chip.blocks)
    assert paths["mem[1][1]"]["open_rt"] == 28
    with pytest.raises(lvs.RuleError, match="CLK.SKEW"):
        _extract(chip)
    chip, array, _ = _mixed()
    x, y, z = array.pulse
    slow = x + 2, y - 1, z - 1
    chip.blocks[slow] = chip.blocks[slow].replace("delay=2", "delay=1")
    with pytest.raises(lvs.RuleError, match="BANK.WIDTH"):
        _extract(chip)


def test_manual_observation_checks_unchanged_selected_words_and_pulsed_bulb():
    chip, array, bulb = _mixed()
    chip.cells = [*array.cells, *bulb.cells, {"pos": bulb.registers["q"]["gate"]}]
    layout = dict(chip.layout("manual"), near_banks=True)
    circuit = evidence_audit.Circuit(layout)
    initial = ("0000000", "0000", "000000")
    cases = [
        ("1111110", "0000", "000000"),
        ("1111111", "0111", "000111"),
        ("1111110", "0111", "000111"),
        ("1111111", "1101", "001101"),
        ("1111110", "1101", "001101"),
    ]
    predicted = circuit.predict(cases, initial)
    assert predicted.samples == ["000000", "000ff0", "000ff0", "00ff00", "00ff00"]
    assert predicted.unlocks == [0, 0, 10, 10, 10, 10]
    assert set(predicted.events(2)) == set(predicted.events(4)) == {(0, "clock")}
    for i, lit in ((1, "true"), (3, "false")):
        events = predicted.events(i)
        assert events[54, "Q4"][2] == {"lit": lit, "powered": "true"}
        assert events[62, "Q4"][2] == {"lit": lit, "powered": "false"}
        assert events[54, "Q2"][2]["locked"] == "false"
        assert events[62, "Q2"][2]["locked"] == "true"
        assert ((56, "Q2") in events) == (i == 3)
    with pytest.raises(ValueError, match="selected D"):
        circuit.predict([cases[0], (*cases[1][:2], "001111")], initial)
    with pytest.raises(ValueError, match="pulsed copper"):
        circuit.predict([cases[0], (*cases[1][:2], "000101")], initial)
    with pytest.raises(ValueError, match="without a physical write"):
        circuit.predict([cases[0], (*cases[1][:2], "100111")], initial)

    # Match the packed event replay to the independent transient network.
    traced = preview.preview(
        layout,
        inputs={k: 1 for k in chip.inputs if k != "clk"},
        steps=2,
        watch_state=["mem[1][0]", "q", "ff"],
    )
    assert not traced["warning_counts"]
    assert "".join(str(traced["final_state"][k]) for k in chip.registers) == cases[-1][2]
    assert {"@master_lock:ff", "@slave_lock:ff", "@gate:q", "@lock:mem[1][0]"} <= set(
        traced["channels"]
    )
    info = traced["memory"]
    assert (info["word_bits"], info["copper_bits"], info["paired_bits"]) == (4, 1, 1)
    assert info["opened"] == info["closed"] == 6 and info["q_changes"] == 4
    for w in info["windows"]:
        i = w["open_gt"] // traced["hold_gt"]
        events = predicted.events(i)
        label = "Q" + str(list(chip.registers).index(w["name"]))
        start = i * traced["hold_gt"]
        assert (w["open_gt"] - start, label) in events
        assert (w["close_gt"] - start, label) in events
        assert w["close_gt"] - w["open_gt"] == 8
        assert w["after"] == w["data"]
        if w["writes"]:
            assert (w["first_write_gt"] - start, label) in events
    quiet = preview.preview(layout, inputs={"d": 1}, steps=2)
    assert not quiet["warning_counts"] and not quiet["memory"]["opened"]
    assert quiet["final_state"] == {**dict.fromkeys(chip.registers, 0), "ff": 1}


def test_both_bursts_use_the_same_actual_ring_and_all_gates_close_on_stop():
    chip, array, bulb = _mixed()
    old = chip.inputs["clk"]
    for field in (chip.blocks, chip.classes, chip.tags):
        del field[old]
    ring(chip, 20, 20, -4, 1, 110)
    chip.put((20, 21, -4), "redstone_torch")
    chip.solid((20, 22, -4), "clock")
    chip.put((20, 23, -4), "redstone_torch")
    e = lvs.Extractor(vars(chip), chip.blocks)
    phy = e.extract()
    tree = phy.stats["cts"]
    assert tree["source"]["period_gt"] == 440
    assert tree["insertion_rt"] == 29 and tree["skew_rt"] == 0
    assert tree["setup_slack_rt"] >= tree["guard_rt"]
    idle = levels.settled(e, {}, {})
    levels.passive_levels(e, idle)

    class Events:
        def __init__(self, probes):
            self.seen = {p: [] for p in probes}

        def changed_at(self, net, p, value):
            if p in self.seen:
                self.seen[p].append((net.now, value // 15))

    lock = e.reg["mem[1][0]"]["lock"]
    gate = e.reg["q"]["gate"]
    master = e.locks[e.reg["ff"]["master"]]
    slave = e.locks[e.reg["ff"]["slave"]]
    root = e.oscillator["root"]
    events = Events([root, master, slave, lock, gate, array.pulse, bulb.pulse])
    net = ticks.Network(preview.devices_for(e, idle), monitor=events)
    drive = [(0, pin, 15) for n, pin in chip.inputs.items() if n != chip.clock]
    drive += [(400, e.ctl, 15), (1540, e.ctl, 0), (2200, e.ctl, 15), (3340, e.ctl, 0)]
    trace = net.run(drive, 4000)
    assert not trace["warning_counts"]
    rising = (436, 876, 1316, 2236, 2676, 3116)

    def transitions(delay, width):
        return [(r + delay + t, level) for r in rising for t, level in ((0, 1), (width, 0))]

    assert events.seen[root] == transitions(0, 220)
    assert events.seen[master] == transitions(58, 220)
    assert events.seen[slave] == [(t, 1 - value) for t, value in transitions(58, 220)]
    assert events.seen[lock] == [(t, 1 - value) for t, value in transitions(58, 8)]
    assert events.seen[gate] == transitions(58, 8)
    for pulse in tree["bank_pulses"]:
        assert events.seen[pulse["position"]] == transitions(2 * pulse["open_rt"], 8)


def test_short_feedback_rejected_even_with_a_single_copper_bit():
    chip = near_bank.fixture(near_bank.make_toggle())
    del chip.inputs["toggle"]
    for p in list(chip.blocks):
        if p[0] >= 3 or p == (2, 40, 7):
            del chip.blocks[p]
    # Return Q to the mask before its write aperture is safely closed.
    chip.solid((2, 40, 10), "gate")
    chip.solid((2, 40, 7), "gate")
    straight(chip, (0, 40, 10), (2, 40, 10))
    straight(chip, (2, 40, 10), (2, 40, 7))
    with pytest.raises(lvs.RuleError, match="BANK.HOLD"):
        _extract(chip)


def test_translated_region_and_unplanned_tap_are_detected():
    master = near_bank.make((1, 2, 3), width=4)
    fixture = near_bank.fixture(master)
    delta = 32, 43, -48

    def loc(p):
        return lvs.shift(p, delta)

    layout = dict(
        clock="clk",
        inputs={n: loc(p) for n, p in fixture.inputs.items()},
        outputs={n: loc(p) for n, p in fixture.outputs.items()},
        registers={"cpu." + n: {"q": loc(r["q"])} for n, r in fixture.registers.items()},
    )
    blocks = {loc(p): b for p, b in fixture.blocks.items()}

    def probe():
        e = lvs.Extractor(layout, blocks)
        e.trace_devices()
        near_bank_lvs.extract(e)
        return e

    names = {n: "cpu." + n for n in master.registers}
    e = probe()
    _, _, descriptor = near_bank_proof._check(master, e, delta, names)
    assert descriptor["binding"]["names"] == names
    with pytest.raises(lvs.RuleError, match="BANK.OFFSET"):
        near_bank_proof._check(master, e, (0, 0, 0), names)
    # A new load on a live internal data wire changes none of the original
    # master blocks. Comparing the footprint alone could not detect this.
    blocks[loc((32, 37, 4))] = "redstone_torch"
    with pytest.raises(lvs.RuleError, match="BANK.TAP"):
        near_bank_proof._check(master, probe(), delta, names)


@pytest.mark.parametrize("kind", ["sparse", "groups", "toggle"])
def test_boundary_proof_is_native_and_replayed_from_the_installed_body(tmp_path, kind):
    bank = {
        "sparse": lambda: near_bank.make((1, 2, 3), width=4),
        "groups": lambda: near_bank.make(range(4), width=8, groups=4),
        "toggle": near_bank.make_toggle,
    }[kind]()
    e, _ = _extract(near_bank.fixture(bank))
    report = near_bank.prove(bank, tmp_path, extractor=e)
    assert report["status"] == "PROVED"
    assert report["checked_bits"] == len(bank.registers) + len(bank.outputs)
    assert near_bank.replay(tmp_path, extractor=e) == report
    path = tmp_path / "boundary.json"
    fake = json.loads(path.read_bytes())
    fake["contacts"]["clock_delay_rt"] += 1
    path.write_text(json.dumps(fake), encoding="ascii")
    with pytest.raises(ValueError, match="manifest differs"):
        near_bank.replay(tmp_path, extractor=e)
