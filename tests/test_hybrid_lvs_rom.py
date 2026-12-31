"""Independent readback, packed observation, proof and physical fault controls."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa.pnr import hex_program
from rededa.verify import (
    evidence_audit,
    hybrid_rom,
    hybrid_rom_faults,
    levels,
    lvs,
    preview,
    socket_proof,
)


def _tile(width=5, depth=4, words=None, *, make=hex_program.make):
    if words is None:
        words = tuple(((i * 29) ^ (i >> 1)) & ((1 << width) - 1) for i in range(depth))
    geometry = dict(
        x=0,
        y=70,
        address_z=[6 * i for i in range(depth.bit_length() - 1)],
        data_z=[6 * (depth.bit_length() - 1) + 2 * i for i in range(width)],
    )
    tile = make(words, **geometry)
    info = dict(**geometry, hex=tile["hex"], size=tile["size"])
    blocks = [row[:4] for row in tile["blocks"]]
    inputs, outputs = {}, {}
    for i, z in enumerate(info["address_z"]):
        p = [info["x"] + 1, info["y"], z]
        blocks.append([*p, "lever[face=wall,facing=east]"])
        inputs[f"u{i}"] = p
    for i, (x, y, z) in enumerate(tile["outputs"]):
        p = [x - 1, y, z]
        blocks.extend(([*p, "repeater[delay=1,facing=east]"], [x - 1, y - 1, z, "glass"]))
        outputs[f"v{i}"] = p
    return dict(
        format="weave/3",
        blocks=blocks,
        program_rom=info,
        inputs=inputs,
        outputs=outputs,
        registers={},
        clock=None,
        cells=[],
        distributed_io=True,
    ), words


@pytest.mark.parametrize("width", [4, 5, 6, 7, 9, 17])
def test_independent_mixed_word_and_binary_tail_readback(width):
    layout, words = _tile(width)
    blocks = lvs.layout_blocks(layout)
    info = layout["program_rom"]
    assert hex_program.decode(blocks, info) == words
    model = hybrid_rom.inspect(layout, blocks)
    tail = list(socket_proof.mask_positions(info))
    contacts = list(hex_program.contacts(info))
    assert len(tail) == len(words) * (width % 4)
    assert model.contacts | {p for _, _, p in tail} == {p for _, _, p in contacts}
    assert len(contacts) == len(words) * (2 * (width // 4) + width % 4)
    assert model.words == tuple(w & ((1 << (width // 4 * 4)) - 1) for w in words)
    ex = lvs.Extractor(layout)
    phy = ex.extract()
    for row, word in enumerate(words):
        drive = {name: row >> i & 1 for i, name in enumerate(layout["inputs"])}
        out = phy.values(drive)["outputs"]
        assert sum(int(out[k]) << i for i, k in enumerate(layout["outputs"])) == word
        values = levels.settled(ex, drive, {})
        analog = model.levels(values)
        assert all(bool(values[p]) == bool(analog[p]) for p in model.devices)
        for channel in model.channels:
            assert analog[channel.bus] == (word >> channel.bits[0]) & 15
            for r, cell in enumerate(channel.rows):
                assert analog[cell.mask] == (cell.digit if r == row else 0)
                assert analog[cell.select] == 15 * (r == row)
    devices, _ = preview.extract(layout)
    for p in model.devices:
        if ex.kind(p) == "comparator":
            assert devices[p].rear == model.arcs[p][0]
            assert devices[p].side == model.arcs[p][1]


def test_all_electrode_values_real_packed_probes_and_java_activity():
    words = tuple(range(16))
    layout, _ = _tile(4, len(words), words)
    model = hybrid_rom.inspect(layout)
    (channel,) = model.channels
    watches = [
        model.points[0, 4, "threshold"],
        *channel.adc,
        *(row.mask for row in channel.rows),
        *channel.out,
    ]
    layout["cells"] = [dict(pos=list(p)) for p in watches]
    circuit = evidence_audit.Circuit(layout)
    cases = [(f"{row:04b}"[::-1], f"{word:04b}"[::-1], "") for row, word in enumerate(words)]
    prediction = circuit.predict(cases, cases[0])
    for row, _ in enumerate(words):
        actual = model.levels({cell.select: i == row for i, cell in enumerate(channel.rows)})
        sample = "".join(format(actual[p], "x") for p in watches)
        prediction.check_probe(row, sample, "correct comparator outputs")
        incorrect = ("f" if sample[0] != "f" else "1") + sample[1:]
        with pytest.raises(ValueError, match="internal probe"):
            prediction.check_probe(row, incorrect, "wrong analog amplitude")
    assert prediction.samples[1][0] == "3"
    assert prediction.samples[2][0] == "2"
    assert all(7 not in (model.view.at(c.hi)[2], model.view.at(c.lo)[2]) for c in channel.rows)


def test_physical_electrodes_reprogram_without_lane_or_tail_alias():
    width, depth = 9, 16
    layout, _ = _tile(width, depth, ((1 << width) - 1,) * depth)
    original = lvs.layout_blocks(layout)
    info = layout["program_rom"]
    for words in (tuple(range(depth)), tuple(511 - 17 * i for i in range(depth))):
        chip = SimpleNamespace(
            plan=SimpleNamespace(c=SimpleNamespace(program={"words": words})),
            blocks=original.copy(),
            tags=dict.fromkeys(original),
            classes=dict.fromkeys(original),
            program_rom=info,
        )
        socket_proof.paint(chip)
        assert hex_program.decode(chip.blocks, info) == words
        untouched = {p for p, raw in original.items() if chip.blocks.get(p) == raw}
        contacts = {p for _, _, p in hex_program.contacts(info)}
        tail_supports = {(x, y + 1, z) for _, _, (x, y, z) in socket_proof.mask_positions(info)}
        assert original.keys() - untouched <= contacts | tail_supports


def test_contact_aliases_crossed_rows_and_cold_bus_injection():
    layout, _ = _tile(9)
    for field in ("mask", "select", "lo", "hi"):
        altered = deepcopy(layout)
        rows = altered["program_rom"]["hex"]["channels"][0]["rows"]
        rows[0][field] = rows[1][field]
        with pytest.raises(ValueError):
            hybrid_rom.inspect(altered)
    for field in ("bits", "out", "adc"):
        altered = deepcopy(layout)
        column = altered["program_rom"]["hex"]["channels"][0]
        column[field].reverse()
        with pytest.raises(ValueError):
            hybrid_rom.inspect(altered)
    model = hybrid_rom.inspect(layout)
    (source,) = model.eq[model.points[0, 0, "prior"]][1]
    blocks = lvs.layout_blocks(layout)
    blocks[source] = "redstone_block"
    with pytest.raises(ValueError):
        hybrid_rom.inspect(layout, blocks)


def test_all_open_digits_and_replay_bound_to_physical_image(tmp_path):
    layout, _ = _tile(5, 4, (0, 0, 0, 0))
    dest = tmp_path / "proof"
    report = hybrid_rom.certify(layout, dest)
    assert report["status"] == "PROVED"
    assert report["free_content_bits"] == 16
    assert report["masks"] == report["selectors"] == report["cuts"] == 4
    assert report["checked_bits"] == 4 * len(hybrid_rom.inspect(layout).points)
    assert report == hybrid_rom.certify(layout, dest, replay=True)
    # A different but perfectly legal program is not this frozen image.
    other, _ = _tile(5, 4, (0, 0, 0, 1))
    with pytest.raises(ValueError, match="changed strength evidence"):
        hybrid_rom.certify(other, dest, replay=True)
    with (dest / "redproof.trace").open("ab") as stream:
        stream.write(b"bad trace\n")
    with pytest.raises(ValueError):
        hybrid_rom.certify(layout, dest, replay=True)


def test_physical_controls_include_output_invisible_threshold(tmp_path):
    layout, _ = _tile(5)
    folder = tmp_path / "controls"
    study = hybrid_rom_faults.study(layout, folder)
    assert study == hybrid_rom_faults.study(layout, folder, replay=True)
    assert all(case["lvs"] == "REJECT" for case in study["cases"])
    visible, hidden = study["cases"][-2:]
    assert visible["full"]["status"] == hidden["full"]["status"] == "COUNTEREXAMPLE"
    assert hidden["all_other_goals"]["status"] == "PROVED"
    assert hidden["all_other_goals"]["checked_bits"] + 4 == 4 * len(
        hybrid_rom.inspect(layout).points
    )
    (folder / "masked-gap-full" / "counterexample.json").write_text("{}")
    with pytest.raises(ValueError):
        hybrid_rom_faults.study(layout, folder, replay=True)


def test_simultaneous_and_empty_selection_use_strength_max():
    layout, words = _tile(9, 4, (0x31, 0x72, 0x94, 0x28))
    model = hybrid_rom.inspect(layout)
    for selected in range(1 << len(words)):
        electrical = model.levels(
            {
                row.select: selected >> i & 1
                for lane in model.channels
                for i, row in enumerate(lane.rows)
            }
        )
        for lane in model.channels:
            expected = max(
                (word >> lane.bits[0] & 15 for i, word in enumerate(words) if selected >> i & 1),
                default=0,
            )
            assert electrical[lane.bus] == expected
            assert sum((electrical[p] > 0) << i for i, p in enumerate(lane.out)) == expected
    with pytest.raises(ValueError, match="selection must be a binary level"):
        model.levels(dict.fromkeys(model.selects, 14))


def test_dormant_open_socket_rejects_hidden_observer_at_a_programmable_site():
    layout, _ = _tile(5, 4, (15,) * 4)
    model = hybrid_rom.inspect(layout)
    x, y, z = model.channels[0].rows[0].hi
    layout["blocks"].append([x + 1, y, z, "observer[facing=west]"])
    with pytest.raises(lvs.RuleError, match="drive an external mechanism"):
        lvs.extract(layout)


def _balanced_tile():
    from rededa.pnr import hex_adc_balanced

    geometry = dict(x=8, y=71, address_z=[0, 6], data_z=[12, 14, 16, 18])
    words = (9, 14, 3, 4)
    tile = hex_program.make(words, partial=True, **geometry)
    tile["hex"]["receiver"] = "balanced"
    (lane,) = tile["hex"]["channels"]
    converter = hex_adc_balanced.build(tuple(lane["bus"]))
    lane.update(adc=[list(p) for p in converter.adc], out=[list(p) for p in converter.out])
    blocks = [row[:4] for row in tile["blocks"]]
    blocks.extend([*p, raw] for p, raw in converter.blocks.items())
    inputs, outputs = {}, {}
    for i, z in enumerate(geometry["address_z"]):
        p = geometry["x"] + 1, geometry["y"], z
        inputs[f"a{i}"] = p
        blocks.append([*p, "lever[face=wall,facing=east]"])
    for i, (x, y, z) in enumerate(converter.outputs):
        p = x - 1, y, z
        outputs[f"v{i}"] = p
        blocks.extend(([*p, "repeater[facing=east]"], [x - 1, y - 1, z, "glass"]))
    return dict(
        format="weave/3",
        inputs=inputs,
        outputs=outputs,
        distributed_io=True,
        blocks=blocks,
        registers={},
        clock=None,
        cells=[],
        program_rom=dict(**geometry, hex=tile["hex"]),
    ), words


def test_delayed_threshold_leg_binds_every_physical_restoration(tmp_path):
    layout, words = _balanced_tile()
    model = hybrid_rom.inspect(layout)
    assert [len(model.restore_chains[0, k]) for k in (8, 4, 2)] == [4, 4, 4]
    mislabeled = deepcopy(layout)
    del mislabeled["program_rom"]["hex"]["receiver"]
    with pytest.raises(ValueError, match="wrong receiver profile"):
        hybrid_rom.inspect(mislabeled)
    baseline = 4 * (8 * len(words) + 17)
    report = hybrid_rom.certify(layout, tmp_path / "balanced")
    assert report["checked_bits"] == baseline + 4 * 9
    assert report == hybrid_rom.certify(layout, tmp_path / "balanced", replay=True)
    phy = lvs.extract(layout)
    for i, w in enumerate(words):
        outputs = phy.values({"a0": i & 1, "a1": i >> 1})["outputs"]
        assert sum(int(outputs[k]) << j for j, k in enumerate(layout["outputs"])) == w
    blocks = lvs.layout_blocks(layout)
    for site in model.restore_chains[0, 4]:
        altered = blocks[site].replace("delay=1", "delay=2")
        with pytest.raises(ValueError, match="restoration leg"):
            hybrid_rom.inspect(layout, blocks | {site: altered})


@pytest.mark.parametrize("width", [4, 5, 6, 7])
def test_direct_final_merge_supplies_two_physical_adc_arms(width):
    from tools.hybrid4 import folded_rom

    layout, words = _tile(width, make=folded_rom.make)
    model = hybrid_rom.inspect(layout)
    c, = model.channels
    assert c.bus == model.points[0, len(words) - 1, "merge"]
    assert {model.points[0, i, "entry"] for i in range(2)} == model.fanout[c.bus]
    assert [model.arr[p] - model.arr[c.bus] for p in c.adc] == [7, 14, 21]
    assert model.stats()["binary_tail"] == width % 4
    physical = lvs.extract(layout)
    for i, expected in enumerate(words):
        drive = {k: i >> j & 1 for j, k in enumerate(layout["inputs"])}
        pins = physical.values(drive)["outputs"]
        assert sum(pins[k] << j for j, k in enumerate(layout["outputs"])) == expected
    wrong = deepcopy(layout)
    wrong["program_rom"]["hex"]["receiver"] = "compact"
    with pytest.raises(ValueError, match="receiver profile"):
        hybrid_rom.inspect(wrong)
    wrong = deepcopy(layout)
    wrong["program_rom"]["hex"]["channels"][0]["bus"][0] += 2
    with pytest.raises(ValueError, match="displaced bus"):
        hybrid_rom.inspect(wrong)
    raw = lvs.layout_blocks(layout)
    for arm in model.fanout[c.bus]:
        with pytest.raises(ValueError):
            hybrid_rom.inspect(layout, raw | {arm: "glass"})
    relay = model.points[0, 4, "restore"]
    with pytest.raises(ValueError, match="restoration"):
        hybrid_rom.inspect(layout, raw | {relay: raw[relay].replace("delay=1", "delay=2")})


def test_two_real_arms_are_proved_at_the_same_free_strength(tmp_path):
    from rededa.verify import hybrid_rom_proof
    from tools.hybrid4 import folded_rom

    layout, words = _tile(4, make=folded_rom.make)
    model = hybrid_rom.inspect(layout)
    c, = model.channels
    _, _, cuts = hybrid_rom_proof.miter(model)
    a, b = sorted(model.fanout[c.bus])
    assert cuts[a][0] == cuts[b][0] == c.bus and cuts[a][1] == cuts[b][1]
    result = hybrid_rom.certify(layout, tmp_path / "direct")
    assert result == hybrid_rom.certify(layout, tmp_path / "direct", replay=True)
    assert result["checked_bits"] == 4 * (len(words) * 8 + 19)
    assert result["cuts"] == len(words) + 1
    assert result["free_content_bits"] == 4 * len(words)
    model.fanout[c.bus].remove(a)
    with pytest.raises(ValueError, match="unbound receiver"):
        hybrid_rom_proof.miter(model)
