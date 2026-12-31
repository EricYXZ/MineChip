"""Real Anvil sectors and delivery formats for a mixed 16-by-17 program socket."""

from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json

import nbtlib as nbt
import pytest

from minechip import flash
from rededa import anvil, delivery, program_patch, program_readback
from rededa.export.transform import rotate
from rededa.pnr import hex_program, program_bus, program_rom
from rededa.verify import hybrid_rom
from test_program_readback import save_level, state, write_region, write_zip


def _tile(width=17, *, x=172, y=70, words=None, bits=4, balanced=False, folded=False):
    if words is None:
        words = tuple(((i & 1) << 16) | ((0x1111 * i) & 0xFFFF) for i in range(16))
    address = [20 + 6 * i for i in range(bits)]
    data = [address[-1] + 4 + 2 * i for i in range(width)]
    tile = hex_program.make(
        words, x=x, y=y, address_z=address, data_z=data, balanced=balanced, folded=folded
    )
    info = dict(
        format="minechip/program-rom-1",
        x=x,
        y=y,
        address_z=address,
        data_z=data,
        direct=True,
        socket=True,
        mask_bits=len(words) * width,
        address_probes=tile["inputs"],
        data_probes=tile["outputs"],
        **{name: tile[name] for name in ("size", "hex", "inputs", "outputs")},
    )
    info["mask"] = program_bus.mask_map(info)
    inputs = {f"a{j}": (u + 1, h, z) for j, (u, h, z) in enumerate(tile["inputs"])}
    outputs = {f"q{j}": (u - 1, h, z) for j, (u, h, z) in enumerate(tile["outputs"])}
    rows = [*tile["blocks"]]
    rows.extend([*p, "lever[face=wall,facing=east]"] for p in inputs.values())
    rows.extend([*p, "redstone_lamp"] for p in outputs.values())
    layout = dict(
        format="weave/3",
        top="socket_fixture",
        inputs=inputs,
        outputs=outputs,
        registers={},
        events=[],
        program_rom=info,
        blocks=rows,
    )
    return layout, tuple(words)


def _world(tmp_path, *, stale=False, **geometry):
    layout, words = _tile(**geometry)
    info = layout["program_rom"]
    blocks, entities, *_ = delivery._snapshot(dict(layout))
    assert {int(e["OutputSignal"]) for e in entities.values()} == set(range(16))
    if stale:
        q = next(q for q, v in entities.items() if int(v["OutputSignal"]) == 3)
        entities[q]["OutputSignal"] = nbt.Int(12)

    def extra(cx, cz):
        saved = [
            nbt.Compound(**v, x=nbt.Int(x), y=nbt.Int(y), z=nbt.Int(z))
            for (x, y, z), v in entities.items()
            if (x // 16, z // 16) == (cx, cz)
        ]
        return dict(
            block_entities=nbt.List[nbt.Compound](saved),
            block_ticks=nbt.List([]),
            fluid_ticks=nbt.List([]),
        )

    d = tmp_path / "world"
    write_region(d, blocks, extra=extra)
    save_level(d)
    src = tmp_path / "boot.zip"
    write_zip(d, src)
    return src, info, words


@pytest.mark.parametrize("changed", ["all", "all-balanced", "all-folded", "unselected", "no-op"])
def test_mixed_reference_pairs_and_the_binary_tail_are_the_only_editable_cells(tmp_path, changed):
    balanced = changed in ("all-balanced", "all-folded")
    src, info, words = _world(tmp_path, balanced=balanced, folded=changed == "all-folded")
    before = sha256(src.read_bytes()).hexdigest()
    original, lo, hi = program_readback._pins(json.dumps(info).encode())
    assert (lo, hi) == ((108 if changed == "all-balanced" else 118, 70, 20), (172, 76, 74))
    image = list(words)
    if changed in ("all", "all-balanced", "all-folded"):
        image = [w ^ 0x1FFFF for w in words]
    elif changed == "unselected":
        image[8] ^= 0x1000B
    out = tmp_path / "burn.zip"
    result = program_patch.patch(src, out, info, image)
    assert sha256(src.read_bytes()).hexdigest() == before == result["source_sha256"]
    assert result["selected_address"] == 0
    assert result["changed_bits"] == sum(
        (a ^ b).bit_count() for a, b in zip(words, image, strict=True)
    )
    assert result["mask_torches"] == sum(w >> 16 for w in image) == flash._mask_torches(info, image)
    assert result["before_mask_torches"] == 8
    a, b = (anvil._scan(p, lo, hi, 1) for p in (src, out))
    assert a.comparators == b.comparators
    delta = {q for q in a.blocks.keys() | b.blocks.keys() if a.blocks.get(q) != b.blocks.get(q)}
    applied = {tuple(e["position"]) for e in result["changes"]}
    expected = {
        p
        for (p, u), (q, v) in zip(
            hex_program.edits(info, words), hex_program.edits(info, image), strict=True
        )
        if p == q and u != v
    }
    assert delta == applied == expected
    assert len(delta) == result["changed_contacts"]
    assert hex_program.decode(a.blocks, original) == words
    assert hex_program.decode(b.blocks, original) == tuple(image)
    model = hybrid_rom.inspect(info, a.blocks)
    readers = {
        p: q
        for c in model.channels
        for cell in c.rows
        for p, q in ((cell.hi, cell.ref), (cell.lo, cell.sense))
    }
    got = {
        (tick["x"], tick["y"], tick["z"])
        for tick in result["scheduled_ticks"]
        if tick["i"] == "minecraft:comparator"
    }
    assert got == {readers[p] for p in delta if p in readers}
    if changed in ("all", "all-balanced", "all-folded"):
        assert result["changed_bits"] == 272 and 0 < result["changed_contacts"] <= 144
        assert sum(t["i"] == "minecraft:redstone_torch" for t in result["scheduled_ticks"]) == 1
    elif changed == "unselected":
        assert got and all(t["i"] == "minecraft:comparator" for t in result["scheduled_ticks"])
    else:
        assert not delta and not result["scheduled_ticks"]
    project = tmp_path / "program"
    (project / "firmware").mkdir(parents=True)
    (project / "firmware/program.hex").write_bytes(program_rom.Shape.pins(info).hex(image))
    (project / "program-rom.json").write_text(json.dumps(info))
    saved = program_readback.readback(project, archive=out)
    assert saved["words"] == image and saved["mask_torches"] == result["mask_torches"]
    assert saved["hex_sha256"] == result["hex_sha256"]
    assert flash.socket_image(project, project / "firmware/program.hex")[0].words == tuple(image)
    if got:
        with pytest.raises(ValueError, match="pending updates"):
            program_patch.patch(out, tmp_path / "before-settling.zip", info, words)


def test_mixed_writer_rejects_stale_analog_state_before_issuing_any_edit(tmp_path):
    src, info, image = _world(tmp_path, stale=True)
    outfile = tmp_path / "no.zip"
    with pytest.raises(ValueError, match="stale comparator strength"):
        program_patch.patch(src, outfile, info, image)
    assert not outfile.exists()


@pytest.mark.parametrize("fault", ["alias", "foreign", "missing", "shape", "order", "null"])
def test_mixed_mask_requires_all_typed_contacts_and_the_complete_adc_extent(fault):
    layout, _ = _tile()
    pins = layout["program_rom"]
    cell = pins["hex"]["channels"][0]["rows"][0]
    if fault == "alias":
        cell["hi"] = cell["lo"]
    elif fault == "foreign":
        cell["lo"][0] += 100
    elif fault == "missing":
        pins["hex"]["channels"].pop()
    elif fault == "shape":
        pins["size"][0] -= 1
    elif fault == "null":
        pins["hex"] = None
    else:
        pins["mask"]["reference_order"].reverse()
    with pytest.raises(ValueError):
        program_readback._pins(json.dumps(pins).encode())


def test_schematic_and_tiled_exports_preserve_actual_strengths_and_rotate_contacts(tmp_path):
    layout, words = _tile()
    fresh = [(w ^ 0x1FFFF) for w in words]
    (tmp_path / "layout.json").write_text(json.dumps(layout), encoding="utf8")
    original = json.loads(json.dumps(layout))
    result = delivery.export(tmp_path, words=fresh, rotate=90)
    assert delivery.audit(tmp_path, tmp_path / "exports", words=fresh) == result
    assert json.loads((tmp_path / "layout.json").read_bytes()) == original
    raw, states, lo, hi = delivery._snapshot(original, words=fresh)
    info = layout["program_rom"]
    assert hex_program.decode(raw, info) == tuple(fresh)
    assert {int(v["OutputSignal"]) for v in states.values()} == set(range(16))
    meta = result["ports"]["program_rom"]
    actual = meta["contacts"]
    assert Counter(c["role"] for c in actual) == {"hi": 64, "lo": 64, "binary": 16}
    size = tuple(h - l + 1 for h, l in zip(hi, lo, strict=True))
    for row, (addr, bit, p) in zip(actual, hex_program.contacts(info), strict=True):
        assert row["row"] == addr and row["bit"] == bit
        relative = tuple(a - b for a, b in zip(p, lo, strict=True))
        assert row["position"] == list(rotate(relative, size, 1))
    assert meta["first_binary_bit"] == 16 and len(meta["word_0_bits"]) == 1
    assert {"litematic", "nbt", "parts", "datapack"} <= result["files"].keys()


def test_reference_and_tail_edits_across_a_vertical_section_boundary():
    def section(index, material):
        states = nbt.Compound(
            palette=nbt.List[nbt.Compound]([state(material), state("stone")]),
            data=nbt.LongArray([0] * 256),
        )
        return nbt.Compound(Y=nbt.Byte(index), block_states=states)

    pieces = [section(4, "air"), section(5, "composter"), section(6, "dirt")]
    root = nbt.File({"sections": nbt.List[nbt.Compound](pieces)})
    frozen = deepcopy(pieces[2])
    edits = {(1, 79, 2): "redstone_torch[lit=false]", (1, 80, 1): "redstone_block"}
    program_patch._change_mask(root, edits)
    for p, replacement in edits.items():
        labels, q = anvil._decode(program_patch._section(root, p[1] // 16))
        assert labels[q.ravel()[program_patch._slot(p)]] == replacement
        assert (q != 0).sum() == 1
    assert pieces[2] == frozen
    with pytest.raises(ValueError, match="non-reference"):
        program_patch._change_mask(root, {(1, 80, 1): "composter[level=7]"})
    with pytest.raises(ValueError, match="non-reference"):
        program_patch._change_mask(root, {(1, 96, 1): "redstone_block"})


@pytest.mark.parametrize("folded", [False, True])
def test_full_width_blind_replacement_binds_logical_bits_to_real_wakes(tmp_path, folded):
    from examples.picorv32 import firmware, verify_flash

    old = firmware.boot().words
    program, _, _ = flash.load_image(firmware.HERE / "ram.S", target="raw")
    src, pins, _ = _world(
        tmp_path, x=186, bits=6, width=32, words=old, balanced=folded, folded=folded
    )
    dest = tmp_path / "replacement.zip"
    patch = program_patch.patch(src, dest, pins, program.words)
    burn = {
        k: patch[k]
        for k in ("changed_words", "changed_bits", "scheduled_tick_count", "mask_torches")
    }
    verify_flash._verify_hex_patch(pins, old, program.words, patch, burn)
    assert patch["changed_bits"] == 378
    assert 0 < patch["changed_contacts"] < patch["changed_bits"]
    assert {e["role"] for e in patch["changes"]} == {"hi", "lo"}
    assert all(t["i"] == "minecraft:comparator" for t in patch["scheduled_ticks"])
    for change in ("contact", "tick", "bits", "old_image"):
        bad = deepcopy(patch)
        if change == "contact":
            bad["changes"][0]["position"][0] += 1
        elif change == "tick":
            bad["scheduled_ticks"][0]["t"] += 1
        elif change == "bits":
            bad["changed_bits"] -= 1
        else:
            bad["before_hex_sha256"] = "0" * 64
        with pytest.raises(ValueError, match="physical Hex"):
            verify_flash._verify_hex_patch(pins, old, program.words, bad, burn)
