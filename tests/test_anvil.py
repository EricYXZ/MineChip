"""Build tiny independent region fixtures plus optional real-world readback checks."""

import gzip
import io
import json
import struct
import zlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import nbtlib as n
import numpy as np
import pytest

from rededa.anvil import AnvilError, _lz4_stream, _parse, audit, read_blocks

ROOT = Path(__file__).resolve().parents[1]
C, S, I = n.Compound, n.String, n.Int


def state(text, old):
    name, _, props = text.partition("[")
    attributes = {
        k: S(v) for k, v in (pair.split("=") for pair in props[:-1].split(",") if pair)
    }
    if old:
        return C(Name=S("minecraft:" + name), Properties=C(attributes))
    if not attributes:
        return C({"": S("minecraft:" + name)})
    return C(id=S("minecraft:" + name), properties=C(attributes))


def write_fixture(
    path,
    blocks,
    *,
    cx=0,
    cz=0,
    codec=2,
    old=False,
    external=False,
    entities=(),
    ticks=(),
    pad=0,
    truncated=False,
    bad_x=False,
    uniform=None,
):
    """One region/chunk. Build non-straddling longs without the reader's NumPy code."""
    section_y = next(iter(blocks))[1] // 16
    order = ["air", *dict.fromkeys(blocks.values())]
    order.extend(f"placeholder{i}" for i in range(pad))
    palette = [state(k, old) for k in order]
    width = max((len(order) - 1).bit_length(), 4)
    per = 64 // width
    packed = [0] * ((4096 + per - 1) // per)
    for (x, y, z), kind in blocks.items():
        assert (x // 16, y // 16, z // 16) == (cx, section_y, cz)
        idx = (y % 16) * 256 + (z % 16) * 16 + (x % 16)
        packed[idx // per] |= order.index(kind) << (width * (idx % per))
    if truncated:
        packed.pop()
    states = C(
        palette=n.List[C](palette),
        data=n.LongArray(np.array(packed, dtype="u8").view("i8")),
    )
    if uniform:
        states = C(palette=n.List[S]([S("minecraft:" + uniform)]))
    sec = C(Y=n.Byte(section_y), block_states=states)
    record = C(
        DataVersion=I(3953 if old else 5136),
        xPos=I(cx + int(bad_x)),
        zPos=I(cz),
        sections=n.List[C]([sec]),
        block_entities=n.List[C](entities),
        block_ticks=n.List[C](ticks),
    )
    record["Status" if old else "status"] = S("minecraft:full")
    stream = io.BytesIO()
    n.File(record).write(stream)
    raw = stream.getvalue()
    data = {1: gzip.compress, 2: zlib.compress, 3: bytes}.get(codec, bytes)(raw)
    folder = path / ("region" if old else "dimensions/minecraft/overworld/region")
    folder.mkdir(parents=True, exist_ok=True)
    if external:
        (folder / f"c.{cx}.{cz}.mcc").write_bytes(data)
        data = b""
        codec |= 128
    payload = struct.pack(">IB", len(data) + 1, codec) + data
    sectors = (len(payload) + 4095) // 4096
    meta = bytearray(8192)
    at = 4 * (cx % 32 + 32 * (cz % 32))
    meta[at : at + 4] = struct.pack(">I", 2 * 256 + sectors)
    region = folder / f"r.{cx // 32}.{cz // 32}.mca"
    region.write_bytes(meta + payload.ljust(sectors * 4096, b"\0"))
    return region


def as_zip(world, path):
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as z:
        for file in sorted(world.rglob("*")):
            if file.is_file():
                z.write(file, "Copy/" + file.relative_to(world).as_posix())


def spec(blocks):
    return {
        "format": "weave/2",
        "inputs": {},
        "outputs": {},
        "blocks": [
            [*q, b, "untrusted-net", "not-a-real-tag"] for q, b in blocks.items()
        ],
    }


@pytest.mark.parametrize(
    "old,codec,external,pad",
    [
        (True, 1, False, 16),
        (True, 3, False, 32),
        (False, 2, False, 0),
        (False, 2, True, 256),
        (False, 1, True, 64),
    ],
)
def test_region_formats_and_signed_coordinates(tmp_path, old, codec, external, pad):
    world = tmp_path / "world"
    a = (-516, -14, -18)
    b = (-514, -13, -17)
    expected = {
        a: "observer[facing=down,powered=false]",
        b: "repeater[delay=1,facing=north,locked=false,powered=false]",
    }
    write_fixture(
        world,
        {a: "observer[facing=down]", b: "repeater"},
        cx=-33,
        cz=-2,
        codec=codec,
        old=old,
        external=external,
        pad=pad,
    )
    archive = tmp_path / "world.zip"
    as_zip(world, archive)
    assert read_blocks(world, a, b, margin=0) == expected
    assert read_blocks(archive, a, b, margin=0) == expected
    assert read_blocks(world, a, a, margin=0) == {a: expected[a]}
    assert audit(world, spec(expected), margin=0)["status"] == "PASS"


def test_single_name_26_4_uniform_section_and_air_filter(tmp_path):
    world = tmp_path / "world"
    p = (8, 64, 8)
    write_fixture(world, {p: "stone"}, uniform="white_concrete")
    got = read_blocks(world, (5, 68, 5), (6, 69, 6), margin=1)
    assert len(got) == 64 and set(got.values()) == {"white_concrete"}
    write_fixture(world, {p: "stone"}, uniform="cave_air")
    assert read_blocks(world, p, p, margin=0) == {}


def test_wrong_type_delay_direction_and_bad_margin_conductor(tmp_path):
    world = tmp_path / "world"
    want = {
        (5, 65, 5): "repeater[facing=east,delay=2]",
        (6, 65, 5): "orange_concrete",
        (7, 65, 5): "cyan_stained_glass",
        (8, 65, 5): "powered_rail[shape=east_west]",
    }
    actual = {
        (5, 65, 5): "repeater[facing=west,delay=1,powered=true]",
        (7, 65, 5): "stone",
        (8, 65, 5): "powered_rail[shape=north_south]",
        (9, 65, 5): "redstone_block",
    }
    write_fixture(world, actual)
    report = audit(world, spec(want))
    assert report["status"] == "FAIL"
    assert report["counts"] == {
        "property": 3,
        "missing": 1,
        "replacement": 1,
        "extra": 1,
    }
    assert {
        d["property"] for d in report["differences"] if d["kind"] == "property"
    } == {"facing", "delay", "shape"}
    assert {
        tuple(d["position"]) for d in report["differences"] if d["kind"] == "extra"
    } == {(9, 65, 5)}
    assert "extra" not in audit(world, spec(want), margin=0)["counts"]
    json.dumps(report)


def test_static_shape_while_permitting_operating_levels(tmp_path):
    world = tmp_path / "world"
    expected = {
        (4, 66, 4): "redstone_torch",
        (5, 66, 4): "repeater[facing=west,delay=2]",
        (6, 66, 4): "redstone_lamp",
        (7, 66, 4): "deepslate_brick_wall[north=low,south=low,up=false]",
        (7, 67, 4): "deepslate_brick_wall[north=low,south=low,up=false]",
    }
    actual = {
        **expected,
        (4, 66, 4): "redstone_torch[lit=false]",
        (5, 66, 4): "repeater[facing=west,delay=2,powered=true]",
        (6, 66, 4): "redstone_lamp[lit=true]",
        (7, 66, 4): "deepslate_brick_wall[south=tall,north=tall,up=false]",
    }
    write_fixture(world, actual)
    assert audit(world, spec(expected))["status"] == "PASS"
    actual[7, 66, 4] = "deepslate_brick_wall[north=tall,south=none,up=true]"
    write_fixture(world, actual)
    assert audit(world, spec(expected))["counts"] == {"property": 2}


def test_dust_shape_is_inferred_from_real_neighbors(tmp_path):
    world = tmp_path / "world"
    want = {(6, 66, 4): "redstone_wire", (7, 66, 4): "redstone_wire"}
    correct = "redstone_wire[power=10,east=side,west=side]"
    write_fixture(world, dict.fromkeys(want, correct))
    assert audit(world, spec(want))["status"] == "PASS"
    write_fixture(world, {(6, 66, 4): correct, (7, 66, 4): "redstone_wire[power=2]"})
    assert audit(world, spec(want))["counts"] == {"property": 2}


def test_retained_copper_bulb_comparator_and_pending_tick(tmp_path):
    world = tmp_path / "world"
    want = {
        (2, 65, 5): "lever[face=wall,facing=west]",
        (3, 65, 5): "observer[facing=east]",
        (4, 65, 5): "waxed_copper_bulb",
        (5, 65, 5): "comparator[facing=west,mode=compare]",
    }
    actual = {
        (2, 65, 5): "lever[face=wall,facing=west,powered=true]",
        (3, 65, 5): "observer[facing=east,powered=true]",
        (4, 65, 5): "waxed_copper_bulb[lit=true,powered=true]",
        (5, 65, 5): "comparator[facing=west,mode=compare,powered=false]",
    }
    entity = C(x=I(5), y=I(65), z=I(5), id=S("minecraft:comparator"), OutputSignal=I(7))
    tick = C(x=I(3), y=I(65), z=I(5), t=I(2), i=S("minecraft:observer"))
    write_fixture(world, actual, entities=[entity], ticks=[tick])
    l = spec(want)
    l["inputs"] = {"clk": [2, 65, 5]}
    result = audit(world, l)
    assert result["status"] == "FAIL"
    assert result["counts"] == {
        "input_not_clear": 1,
        "observer_in_flight": 1,
        "bulb_in_flight": 1,
        "bulb_phase": 1,
        "comparator_phase": 1,
        "comparator_output": 1,
        "pending_tick": 1,
    }
    write_fixture(world, want)
    assert audit(world, l)["counts"] == {"comparator_entity": 1}
    entity["OutputSignal"] = I(0)
    write_fixture(world, want, entities=[entity])
    assert audit(world, l)["status"] == "PASS"


@pytest.mark.parametrize(
    "kwargs", [{"truncated": True}, {"bad_x": True}, {"codec": 12}]
)
def test_corrupt_region_cannot_silently_pass(tmp_path, kwargs):
    p = (6, 67, 8)
    world = tmp_path / "world"
    src = {p: "redstone_lamp"}
    write_fixture(world, src, **kwargs)
    with pytest.raises(AnvilError):
        read_blocks(world, p, p)
    assert audit(world, spec(src))["status"] == "FAIL"


def test_missing_chunk_duplicate_coordinate_and_ambiguous_zip(tmp_path):
    world = tmp_path / "world"
    p = (6, 67, 8)
    src = {p: "redstone_lamp"}
    reg = write_fixture(world, src)
    with pytest.raises(AnvilError, match="missing"):
        read_blocks(world, p, (20, 68, 8))
    duplicate = spec(src)
    duplicate["blocks"] *= 2
    assert audit(world, duplicate)["status"] == "FAIL"
    zpath = tmp_path / "multizip.zip"
    with ZipFile(zpath, "w") as z:
        z.write(reg, "A/region/r.0.0.mca")
        z.write(reg, "B/region/r.0.0.mca")
    with pytest.raises(AnvilError, match="one Overworld"):
        read_blocks(zpath, p, p)


def test_optional_java_lz4block(tmp_path):
    del tmp_path
    codec = pytest.importorskip("lz4.block")
    xxhash = pytest.importorskip("xxhash")
    raw = b"valid region" * 350
    payload = codec.compress(raw, store_size=False)
    head = struct.pack(
        "<8sBIII",
        b"LZ4Block",
        0x26,
        len(payload),
        len(raw),
        xxhash.xxh32_intdigest(raw, seed=0x9747B28C) & 0x0FFFFFFF,
    )
    terminator = struct.pack("<8sBIII", b"LZ4Block", 0x16, 0, 0, 0)
    assert _lz4_stream(head + payload + terminator) == raw
    with pytest.raises(AnvilError):
        _lz4_stream(head + payload)


@pytest.mark.parametrize("top", ["full_adder", "add4", "alu", "counter"])
def test_legacy_delivery_zip_when_available(top):
    d = ROOT / "build" / top
    archive = d / (top + ".zip")
    if not archive.exists() or not (d / "layout.json").exists():
        pytest.skip("optional original delivery fixture is unavailable")
    layout = json.loads((d / "layout.json").read_text(encoding="utf8"))
    r = audit(archive, layout)
    assert r["status"] == "PASS", r["differences"][:3]
    if (d / "readback.txt").exists():
        actual = read_blocks(archive, r["box"]["low"], r["box"]["high"])
        for line in (d / "readback.txt").read_text().splitlines():
            position, state = line.split(" Block{minecraft:")
            p = tuple(map(int, position.split(", ")))
            assert _parse(actual[p]) == _parse(state.replace("}", ""))


def test_column_chain_with_buffer_and_margin_sign(tmp_path):
    world = tmp_path / "world"
    device = {
        (8, 72, 4): "iron_trapdoor[half=bottom,facing=east]",
        (8, 65, 4): "waxed_copper_bulb",
        (7, 65, 4): "comparator[facing=east,mode=compare]",
        (6, 65, 4): "repeater[delay=1,facing=east]",
        (5, 65, 4): "redstone_lamp",
    }
    for y in range(66, 72):
        device[(8, y, 4)] = "observer[facing=up]"
    layout = spec(device)
    layout["events"] = [
        {
            "kind": "column",
            "source": [8, 72, 4],
            "receiver": [8, 65, 4],
            "destination": [5, 65, 4],
        }
    ]
    actual = {**device, (4, 65, 4): "birch_wall_sign[facing=west]"}
    entity = C(x=I(7), y=I(65), z=I(4), id=S("minecraft:comparator"), OutputSignal=I(0))
    write_fixture(world, actual, entities=[entity])
    good = audit(world, layout)
    assert good["status"] == "PASS", good
    assert len(good["allowed_extras"]) == 1
    actual[(8, 68, 4)] = "observer[facing=down]"
    actual[(6, 65, 4)] = "repeater[facing=west]"
    actual[(4, 65, 4)] = "birch_wall_sign[facing=west,waterlogged=true]"
    write_fixture(world, actual, entities=[entity])
    bad = audit(world, layout)
    assert bad["status"] == "FAIL"
    assert bad["counts"] == {
        "property": 2,
        "column_gap": 1,
        "event_buffer": 1,
        "extra": 1,
    }


def test_real_socket_and_run_clock_quiescence(tmp_path):
    world = tmp_path / "world"
    parts = {
        (3, 65, 3): "lever[face=wall,facing=north]",
        (3, 65, 4): "red_concrete",
        (6, 65, 3): "lever[face=wall,facing=north]",
        (6, 65, 4): "orange_concrete",
        (5, 65, 6): "repeater[facing=east]",
        (8, 65, 3): "redstone_lamp",
        (8, 65, 4): "yellow_concrete",
    }
    data = spec(parts)
    data["inputs"] = {"clk": [3, 65, 3]}
    data["clock"] = "clk"
    data["outputs"] = {"q": [8, 65, 3]}
    data["oscillator"] = {"run": [6, 65, 3], "root": [5, 65, 6], "period_gt": 60}
    data["pads"] = [
        {
            "kind": kind,
            "name": name,
            "contact": [x, 65, 3],
            "socket": [x, 65, 4],
            "facing": "north",
        }
        for kind, name, x in [
            ("clock", "clk", 3),
            ("run", "RUN", 6),
            ("output", "q", 8),
        ]
    ]
    write_fixture(world, parts)
    ok = audit(world, data)
    assert ok["status"] == "PASS", ok
    assert ok["idle"]["run"] == ok["idle"]["clock_root"] == 0
    changed = {
        **parts,
        (6, 65, 3): "lever[face=wall,facing=north,powered=true]",
        (5, 65, 6): "repeater[facing=east,powered=true]",
        (8, 65, 4): "glass",
        (8, 65, 2): "redstone_block",
    }
    write_fixture(world, changed)
    bad = audit(world, data)
    assert bad["status"] == "FAIL"
    assert {"run_active", "clock_root_active", "socket_material", "pad_access"} <= bad[
        "counts"
    ].keys()


def test_controller_nonzero_cut_is_separate_from_column_destination(tmp_path):
    """A retained controller has a high locked Q at the top, not at the low tap."""
    world = tmp_path / "world"
    q = [8, 72, 4]
    parts = {
        tuple(q): "repeater[facing=north,locked=true,powered=true]",
        (9, 72, 4): "repeater[facing=east,powered=true]",
        (8, 72, 5): "cyan_concrete",
        (8, 72, 6): "iron_trapdoor[half=bottom,facing=south]",
        **{(8, y, 6): "observer[facing=up]" for y in range(66, 72)},
        (8, 65, 6): "waxed_copper_bulb[lit=true]",
        (8, 65, 5): "comparator[facing=south,mode=compare,powered=true]",
        (8, 65, 4): "repeater[facing=south,powered=true]",
        (8, 65, 3): "cyan_concrete",
    }
    layout = spec(parts)
    layout.update(
        memories={"peripheral_bits": 1, "bits": 1},
        registers={"phase": {"q": q, "slave": q, "lock": [9, 72, 4], "d": [8, 72, 3]}},
        idle_state={"phase": 1},
        events=[
            {
                "kind": "column",
                "state": "phase",
                "source": [8, 72, 6],
                "receiver": [8, 65, 6],
                "destination": [8, 65, 3],
            }
        ],
    )
    comparator = C(
        x=I(8), y=I(65), z=I(5), id=S("minecraft:comparator"), OutputSignal=I(15)
    )
    door = "iron_trapdoor[half=bottom,facing=south,open=true,powered=true]"
    parts[8, 72, 6] = door
    write_fixture(world, parts, entities=[comparator])
    good = audit(world, layout)
    assert good["status"] == "PASS", good
    assert good["idle"]["registers"] == {"phase": 1}
    parts[8, 72, 6] = door.replace("open=true", "open=false")
    write_fixture(world, parts, entities=[comparator])
    assert audit(world, layout)["counts"] == {"door_phase": 1}
    parts[8, 72, 6] = door
    # No pulse remains in flight. A single stale bulb must still be detected.
    parts[8, 65, 6] = "waxed_copper_bulb[lit=false]"
    write_fixture(world, parts, entities=[comparator])
    bad = audit(world, layout)
    assert bad["status"] == "FAIL"
    assert {"bulb_phase", "event_buffer_phase", "comparator_output"} <= bad[
        "counts"
    ].keys()
@pytest.mark.parametrize("active",[True,False])
@pytest.mark.parametrize("temporary",[True,False])
def test_wall_actuator_changes_only_the_driven_top_face(tmp_path,active,temporary):
    world=tmp_path/"world"
    bit=str(active).lower()
    q=(8,72,4)
    segment="deepslate_brick_wall[east=low,west=low,up=false]"
    parts={
        q:"repeater[facing=north,locked=true,powered="+bit+"]",
        (9,72,4):"repeater[facing=east,powered=true]",
        (8,72,5):"iron_trapdoor[half=bottom,facing=north]",
        **{(8,y,6):segment for y in range(67,73)},
        (8,66,6):"observer[facing=up]",
        (8,65,6):"waxed_copper_bulb[lit="+bit+"]",
        (8,65,5):"comparator[facing=south,mode=compare,powered="+bit+"]",
        (8,65,4):"repeater[facing=south,powered="+bit+"]",
        (8,65,3):"cyan_concrete"
    }
    layout=spec(parts)
    reg={"q":q,"slave":q,"lock":[9,72,4],"d":[8,72,3]}
    layout.update(memories={"peripheral_bits":int(not temporary),"capture_bits":int(temporary)},
                  registers={} if temporary else {"phase":reg},
                  captures={"phase":reg} if temporary else {},
                  idle_state={} if temporary else {"phase":int(active)},
                  events=[{"kind":"wall","state":"phase","source":[8,72,5],
                           "receiver":[8,65,6],"destination":[8,65,3]}])
    comparator=C(x=I(8),y=I(65),z=I(5),id=S("minecraft:comparator"),OutputSignal=I(int(active)*15))
    parts[8,72,5]=f"iron_trapdoor[half=bottom,facing=north,open={bit},powered={bit}]"
    for y in range(67,73):
        arm="low" if y==72 else "tall"
        north="low" if active and y==72 else "none"
        parts[8,y,6]=f"deepslate_brick_wall[east={arm},west={arm},north={north},up={bit}]"
    write_fixture(world,parts,entities=[comparator])
    result=audit(world,layout)
    assert result["status"]=="PASS",result
    top=(8,72,6)
    errors=[(top,parts[top].replace("north=low" if active else "north=none",
                                   "north=none" if active else "north=low")),
            (top,parts[top].replace("east=low","east=none")),
            ((8,70,6),parts[8,70,6].replace("north=none","north=low")),
            ((8,68,6),parts[8,68,6].replace("up="+bit,"up="+str(not active).lower()))]
    for loc,bad in errors:
        write_fixture(world,{**parts,loc:bad},entities=[comparator])
        report=audit(world,layout)
        assert report["status"]=="FAIL" and report["counts"]["property"]==1
