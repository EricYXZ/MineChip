"""Read-only Java Edition Anvil readback. No placement tags, no Java process.

Only the Overworld and the requested closed box are read. A missing region
or chunk is an error rather than an implicit all-air chunk. The caller should
use a fully saved, quiescent copy of the world.
"""

from __future__ import annotations

import hashlib
import io
import re
import struct
import zlib
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

import nbtlib as nbt
import numpy as np

Pos = tuple[int, int, int]
_AIR = {"air", "cave_air", "void_air"}
_STEP = {
    "north": (0, 0, -1),
    "south": (0, 0, 1),
    "west": (-1, 0, 0),
    "east": (1, 0, 0),
    "up": (0, 1, 0),
    "down": (0, -1, 0),
}
_EDGES = ("east", "north", "south", "west")
_MAX_CHUNK_BYTES = 32 * 1024 * 1024
_REGION = re.compile(r"r\.-?\d+\.-?\d+\.mca")
_OVERWORLD = "dimensions/minecraft/overworld/region"
_SIGN = re.compile(
    r"(?:acacia|bamboo|birch|cherry|crimson|dark_oak|jungle|mangrove|oak|pale_oak|spruce|warped)_(?:wall_)?(?:hanging_)?sign"
)
# 26.4 stores default states as strings, even inside a mixed NBT list.
_DEFAULTS = {
    "repeater": {
        "delay": "1",
        "facing": "north",
        "locked": "false",
        "powered": "false",
    },
    "comparator": {"facing": "north", "mode": "compare", "powered": "false"},
    "composter": {"level": "0"},
    "observer": {"facing": "south", "powered": "false"},
    "lever": {"face": "wall", "facing": "north", "powered": "false"},
    "redstone_torch": {"lit": "true"},
    "redstone_wall_torch": {"facing": "north", "lit": "true"},
    "redstone_lamp": {"lit": "false"},
    "barrel": {"facing": "north", "open": "false"},
    "redstone_wire": dict(power="0", **dict.fromkeys(_EDGES, "none")),
    "iron_trapdoor": {
        "facing": "north",
        "half": "bottom",
        "open": "false",
        "powered": "false",
        "waterlogged": "false",
    },
    "powered_rail": {
        "shape": "north_south",
        "powered": "false",
        "waterlogged": "false",
    },
    "activator_rail": {
        "shape": "north_south",
        "powered": "false",
        "waterlogged": "false",
    },
}


class AnvilError(ValueError):
    """Invalid or incomplete on-disk data."""


def _pos(value) -> Pos:
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 3
        or any(type(i) != int for i in value)
    ):
        raise AnvilError(f"invalid block coordinates: {value!r}")
    return tuple(value)


def _offset(p, face):
    return tuple(a + b for a, b in zip(p, _STEP[face], strict=True))


def _defaults(name):
    if name.endswith("_wall"):
        return dict(up="true", waterlogged="false", **dict.fromkeys(_EDGES, "none"))
    if name.endswith("copper_bulb"):
        return {"powered": "false", "lit": "false"}
    if name.endswith("_wall_sign"):
        return {"facing": "north", "waterlogged": "false"}
    if name.endswith("_sign"):
        return {"rotation": "0", "waterlogged": "false"}
    return _DEFAULTS.get(name, {})


def _state(name, attrs):
    name = str(name).removeprefix("minecraft:")
    if not name or any(c in name for c in "[] \r\n"):
        raise AnvilError(f"invalid block ID {name!r}")
    merged = {**_defaults(name), **attrs}
    if not merged:
        return name
    return name + "[" + ",".join(f"{k}={v}" for k, v in sorted(merged.items())) + "]"


@lru_cache(maxsize=16384)
def _parse(state):
    name, sep, attrs = state.partition("[")
    name = name.removeprefix("minecraft:")
    if not sep:
        return name, {}
    if not attrs.endswith("]"):
        raise AnvilError(f"malformed block state {state!r}")
    parts = attrs[:-1].split(",")
    kv = dict(i.split("=", 1) for i in parts)
    if len(kv) != len(parts):
        raise AnvilError(f"duplicate properties at {state!r}")
    return name, kv


def _palette_item(raw):
    if isinstance(raw, str):
        return _state(raw, {})
    if not isinstance(raw, dict):
        raise AnvilError(f"invalid block palette entry {raw!r}")
    name = raw.get("id", raw.get("Name", raw.get("")))
    attrs = raw.get("properties", raw.get("Properties", {}))
    if not isinstance(name, str) or not isinstance(attrs, dict):
        raise AnvilError(f"invalid block palette entry {raw!r}")
    values = {}
    for key, item in attrs.items():
        if isinstance(item, nbt.Byte) and key in {
            "lit",
            "powered",
            "locked",
            "open",
            "waterlogged",
            "up",
        }:
            item = "true" if item else "false"
        values[str(key)] = str(item)
    return _state(name, values)


@contextmanager
def _files(world):
    """Yield a region stream opener for a directory or an archive. Never extract."""
    path = Path(world)
    if path.is_dir():
        roots = [p for p in (path / _OVERWORLD, path / "region") if p.is_dir()]
        if path.name == "region":
            roots.append(path)
        if len(roots) != 1:
            raise AnvilError(
                f"expected one Overworld region directory, found {len(roots)}"
            )
        yield lambda name: (roots[0] / name).open("rb")
        return
    with ZipFile(path) as archive:
        roots = set()
        names = {}
        for info in archive.infolist():
            rel = PurePosixPath(info.filename.replace("\\", "/"))
            if rel.is_absolute() or ".." in rel.parts or info.is_dir():
                continue
            if not (_REGION.fullmatch(rel.name) or rel.suffix == ".mcc"):
                continue
            folder = rel.parent
            if folder.parts[-4:] != tuple(_OVERWORLD.split("/")) and (
                folder.name != "region"
                or "dimensions" in folder.parts
                or any(part.startswith("DIM") for part in folder.parts[:-1])
            ):
                continue
            if rel in names:
                raise AnvilError(f"duplicate archive region {rel}")
            if rel.suffix == ".mca":
                roots.add(folder)
            names[rel] = info
        if len(roots) != 1:
            raise AnvilError(f"expected one Overworld in ZIP, found {len(roots)}")
        directory = roots.pop()

        def open_entry(name):
            key = directory / name
            if key not in names:
                raise AnvilError(f"missing archive entry {key}")
            info = names[key]
            if info.file_size > 256 * 1024 * 1024:
                raise AnvilError(f"archive region exceeds memory limit: {key}")
            return io.BytesIO(archive.read(info))

        yield open_entry


def _lz4_stream(data):
    """Java LZ4Block streams use per-block headers, not the LZ4 frame API."""
    try:
        import lz4.block
        import xxhash
    except ImportError as exc:
        raise AnvilError(
            "LZ4 region requires optional lz4 and xxhash packages"
        ) from exc
    out = bytearray()
    cursor = 0
    while cursor + 21 <= len(data):
        magic, token, encoded, size, checksum = struct.unpack_from(
            "<8sBIII", data, cursor
        )
        cursor += 21
        method = token & 0xF0
        if magic != b"LZ4Block" or method not in (0x10, 0x20):
            raise AnvilError("bad LZ4 stream header")
        if encoded == size == 0:
            if cursor != len(data) or checksum:
                raise AnvilError("bad LZ4 terminator")
            return bytes(out)
        if (
            not size
            or not encoded
            or cursor + encoded > len(data)
            or size > 1 << (10 + (token & 15))
            or len(out) + size > _MAX_CHUNK_BYTES
        ):
            raise AnvilError("invalid LZ4 block length")
        block = data[cursor : cursor + encoded]
        cursor += encoded
        if method == 0x20:
            try:
                block = lz4.block.decompress(block, uncompressed_size=size)
            except lz4.block.LZ4BlockError as exc:
                raise AnvilError("invalid LZ4 payload") from exc
        # StreamingXXHash32.asChecksum() exposes the low 28 bits.
        actual = xxhash.xxh32_intdigest(block, seed=0x9747B28C) & 0x0FFFFFFF
        if len(block) != size or actual != checksum:
            raise AnvilError("bad LZ4 payload size or checksum")
        out.extend(block)
    raise AnvilError("truncated LZ4 stream")


def _unpack(data, codec):
    if codec in (1, 2):
        decoder = zlib.decompressobj(31 if codec == 1 else 15)
        plain = decoder.decompress(data, _MAX_CHUNK_BYTES + 1)
        if not decoder.eof or decoder.unused_data or len(plain) > _MAX_CHUNK_BYTES:
            raise AnvilError("truncated, oversized or trailing compressed chunk")
        return plain
    if codec == 3:
        if len(data) > _MAX_CHUNK_BYTES:
            raise AnvilError("oversized raw chunk")
        return data
    if codec == 4:
        return _lz4_stream(data)
    raise AnvilError(f"unsupported region compression type {codec}")


def _chunk(fp, header, cx, cz, open_file):
    ix = 4 * ((cx % 32) + 32 * (cz % 32))
    offset = int.from_bytes(header[ix : ix + 3], "big")
    sectors = header[ix + 3]
    if not sectors or offset < 2:
        raise AnvilError(f"missing or invalid chunk {cx},{cz}")
    fp.seek(offset * 4096)
    record = fp.read(sectors * 4096)
    if len(record) != sectors * 4096:
        raise AnvilError(f"incomplete chunk record {cx},{cz}")
    count = int.from_bytes(record[:4], "big")
    if count < 1 or count + 4 > len(record):
        raise AnvilError(f"invalid chunk size {cx},{cz}")
    flag = record[4]
    if flag & 128:
        if count != 1:
            raise AnvilError(f"unexpected external chunk header {cx},{cz}")
        with open_file(f"c.{cx}.{cz}.mcc") as src:
            data = src.read(_MAX_CHUNK_BYTES + 1)
        if len(data) > _MAX_CHUNK_BYTES:
            raise AnvilError(f"oversized external chunk {cx},{cz}")
    else:
        data = record[5 : 4 + count]
    stream = io.BytesIO(_unpack(data, flag & 127))
    try:
        root = nbt.File.parse(stream)
    except (KeyError, TypeError, IndexError, ValueError, EOFError, struct.error) as exc:
        raise AnvilError(f"invalid chunk NBT at {cx},{cz}") from exc
    if stream.read(1):
        raise AnvilError(f"unexpected data after chunk NBT {cx},{cz}")
    x, z = int(root["xPos"]), int(root["zPos"])
    if (x, z) != (cx, cz):
        raise AnvilError(f"chunk location mismatch: expected {cx},{cz}, got {x},{z}")
    status = root.get("status", root.get("Status", ""))
    if status and status not in ("minecraft:full", "full"):
        raise AnvilError(f"unfinished chunk {cx},{cz}: {status}")
    return root


def _decode(states):
    """Read non-straddling longs in section order Y, Z, X (X fastest)."""
    palette = [_palette_item(x) for x in states["palette"]]
    n = len(palette)
    if not 1 <= n <= 4096:
        raise AnvilError(f"invalid section palette size {n}")
    raw = states.get("data", [])
    if n == 1:
        if any(raw):
            raise AnvilError("nonzero palette index in a uniform section")
        if palette[0] in _AIR:
            return None, None
        return palette, np.zeros((16, 16, 16), dtype=np.uint16)
    width = max(4, (n - 1).bit_length())
    per = 64 // width
    if len(raw) != (4096 + per - 1) // per:
        raise AnvilError(f"bad section data length {len(raw)} for {n} palette entries")
    words = np.asarray(raw, dtype=np.int64).view(np.uint64)
    values = (
        (words[:, None] >> (np.arange(per, dtype=np.uint64) * width))
        & ((1 << width) - 1)
    ).ravel()[:4096]
    if values.max() >= n:
        raise AnvilError("palette index out of range")
    return palette, values.reshape(16, 16, 16)


@dataclass
class Snapshot:
    blocks: dict[Pos, str] = field(default_factory=dict)
    comparators: dict[Pos, int] = field(default_factory=dict)
    empty_barrels: set[Pos] = field(default_factory=set)
    ticks: list = field(default_factory=list)
    versions: Counter = field(default_factory=Counter)
    chunks: int = 0


def _section(out, sec, x0, y0, z0, lo, hi):
    if "block_states" not in sec:
        return
    palette, values = _decode(sec["block_states"])
    if palette is None:
        return
    ax, ay, az = max(lo[0], x0), max(lo[1], y0), max(lo[2], z0)
    sl = values[
        ay - y0 : hi[1] - y0 + 1, az - z0 : hi[2] - z0 + 1, ax - x0 : hi[0] - x0 + 1
    ]
    keep = np.array([name not in _AIR for name in palette], dtype=bool)[sl]
    yy, zz, xx = np.nonzero(keep)
    for x, y, z, id_ in zip(
        (xx + ax).tolist(),
        (yy + ay).tolist(),
        (zz + az).tolist(),
        sl[keep].tolist(),
        strict=True,
    ):
        out.blocks[x, y, z] = palette[id_]


def _scan(world, low, high, margin):
    low, high = _pos(low), _pos(high)
    if (
        type(margin) != int
        or margin < 0
        or any(a > b for a, b in zip(low, high, strict=True))
    ):
        raise AnvilError(
            "expected ordered inclusive X,Y,Z bounds and a nonnegative margin"
        )
    lo = tuple(a - margin for a in low)
    hi = tuple(b + margin for b in high)
    out = Snapshot()

    def inside(p):
        return all(l <= a <= h for l, a, h in zip(lo, p, hi, strict=True))

    with _files(world) as open_file:
        for rz in range(lo[2] // 512, hi[2] // 512 + 1):
            for rx in range(lo[0] // 512, hi[0] // 512 + 1):
                with open_file(f"r.{rx}.{rz}.mca") as fp:
                    header = fp.read(8192)
                    if len(header) != 8192:
                        raise AnvilError(f"missing region header {rx},{rz}")
                    for cz in range(
                        max(lo[2] // 16, 32 * rz), min(hi[2] // 16 + 1, 32 * rz + 32)
                    ):
                        for cx in range(
                            max(lo[0] // 16, 32 * rx),
                            min(hi[0] // 16 + 1, 32 * rx + 32),
                        ):
                            root = _chunk(fp, header, cx, cz, open_file)
                            out.versions[int(root["DataVersion"])] += 1
                            out.chunks += 1
                            seen = set()
                            for sec in root["sections"]:
                                sy = int(sec["Y"])
                                if sy in seen:
                                    raise AnvilError(
                                        f"duplicate section {cx},{sy},{cz}"
                                    )
                                seen.add(sy)
                                if lo[1] // 16 <= sy <= hi[1] // 16:
                                    _section(
                                        out, sec, 16 * cx, 16 * sy, 16 * cz, lo, hi
                                    )
                            for category in (
                                "block_entities",
                                "block_ticks",
                                "fluid_ticks",
                            ):
                                for item in root.get(category, []):
                                    p = tuple(int(item[k]) for k in ("x", "y", "z"))
                                    if not inside(p):
                                        continue
                                    if category.endswith("ticks"):
                                        out.ticks.append(
                                            (
                                                p,
                                                str(item.get("i", "?")),
                                                int(item.get("t", -1)),
                                            )
                                        )
                                    elif (
                                        str(item["id"]).removeprefix("minecraft:")
                                        == "comparator"
                                    ):
                                        if p in out.comparators:
                                            raise AnvilError(
                                                f"duplicate comparator block entity {p}"
                                            )
                                        out.comparators[p] = int(item["OutputSignal"])
                                    elif str(item["id"]).removeprefix("minecraft:") == "barrel":
                                        if not item.get("Items") and "LootTable" not in item:
                                            if p in out.empty_barrels:
                                                raise AnvilError(f"duplicate input barrel {p}")
                                            out.empty_barrels.add(p)
    return out


def read_blocks(world: Path, low: Pos, high: Pos, *, margin=1) -> dict[Pos, str]:
    """All non-air blocks in the inclusive XYZ box with its margin, without filtering."""
    return _scan(world, low, high, margin).blocks


_OPPOSITE = {
    "north": "south",
    "south": "north",
    "east": "west",
    "west": "east",
    "up": "down",
    "down": "up",
}


def _dust_shape(pos, blocks):
    """Legacy dust topology in the supported stack palette. Power is dynamic."""

    def at(p):
        return _parse(blocks.get(p, "air"))

    def solid(p):
        b = at(p)[0]
        return b.endswith("_concrete") or b in (
            "redstone_lamp",
            "smooth_quartz",
            "polished_deepslate",
        )

    shape = {}
    for face in _EDGES:
        q = _offset(pos, face)
        kind, attrs = at(q)
        if not solid(_offset(pos, "up")) and at(_offset(q, "up"))[0] == "redstone_wire":
            shape[face] = "up"
        elif (
            kind
            in (
                "redstone_wire",
                "redstone_block",
                "lever",
                "redstone_torch",
                "redstone_wall_torch",
            )
            or (
                kind == "repeater"
                and (attrs["facing"] in ("east", "west")) == (face in ("east", "west"))
            )
            or (not solid(q) and at(_offset(q, "down"))[0] == "redstone_wire")
        ):
            shape[face] = "side"
    if not shape:
        return dict.fromkeys(_EDGES, "side")
    if len(shape) == 1:
        shape[_OPPOSITE[next(iter(shape))]] = "side"
    return {f: shape.get(f, "none") for f in _EDGES}


def _legacy_trim(layout):
    # Version 1 placed label backings after layout.json had been generated.
    # Exempt just those coordinates and kinds, never generic material classes.
    decor = {}
    if "format" not in layout:
        for key, group in (
            ("inputs", layout["inputs"]),
            ("outputs", layout["outputs"]),
        ):
            for x, y, z in group.values():
                if key == "inputs":
                    decor[x + 1, y - 1, z + 1] = "smooth_quartz"
                    decor[x + 1, y, z + 1] = "birch_sign"
                else:
                    for dx, dz in ((-1, 0), (0, -1), (0, 1)):
                        decor[x + dx, y, z + dz] = "birch_wall_sign"
                if x == 16:
                    decor[x, y, z + 1] = "polished_deepslate"
                    decor[x + 1, y, z + 1] = "birch_wall_sign"
    return decor


def _idle_contract(layout):
    projection = {}
    values = layout.get("idle_state", {})
    regs = layout.get("registers", {})
    unknown = set(values) - set(regs)
    if unknown:
        raise AnvilError(f"unmatched idle register names: {sorted(unknown)[:10]}")
    for name, reg in regs.items():
        bit = values.get(name, 0)
        if bit not in (0, 1):
            raise AnvilError(f"invalid idle value for {name!r}")
        projection[_pos(reg["q"])] = int(bit)
    event_values = {_pos(r["q"]): projection[_pos(r["q"])] for r in regs.values()
                    if r.get("storage")=="copper_bulb"}
    for event in layout.get("events", []):
        bit = (values.get(event["state"], 0) if "state" in event else
               projection.get(_pos(event["destination"]), 0))
        event_values[_pos(event["receiver"])] = bit
        event_values[_pos(event["source"])] = bit
        if event["kind"] == "wall":
            x, y, z = _pos(event["receiver"])
            for h in range(y + 2, event["source"][1] + 1):
                event_values[x, h, z] = bit
    return projection, event_values


def _check_events(layout, at, issue):
    for event in layout.get("events", []):
        kind = event["kind"]
        start, bulb, end = (
            _pos(event[k]) for k in ("source", "receiver", "destination")
        )
        if not at(bulb)[0].endswith("copper_bulb"):
            issue("event_receiver", bulb, "copper_bulb", at(bulb)[0])
        if kind in ("wall", "column") and at(start)[0] != "iron_trapdoor":
            issue("event_source", start, "iron_trapdoor", at(start)[0])
        if kind == "column":
            x, y, z = bulb
            if start[0] != x or start[2] != z or start[1] < y + 2:
                issue(
                    "column_geometry",
                    start,
                    "continuous vertical descent to bulb",
                    list(bulb),
                )
                continue
            for h in range(y + 1, start[1]):
                p = x, h, z
                block, props = at(p)
                if block != "observer" or props.get("facing") != "up":
                    issue("column_gap", p, "observer[facing=up]", _state(block, props))
        # Both horizontal input rails and vertical returns decode a latched
        # level through a single comparator. Check the persisted block entity
        # separately from this orientation check.
        for direction in _EDGES:
            reader = _offset(bulb, direction)
            tap = _offset(reader, direction)
            if end == tap:
                break
            if (kind == "column" or (kind=="wall" and (layout.get("memories") or event.get("folded")))) and end == _offset(tap, direction):
                block, props = at(tap)
                if block != "repeater" or _offset(tap, props["facing"]) != reader:
                    issue(
                        "event_buffer",
                        tap,
                        "repeater driven by comparator",
                        _state(block, props),
                    )
                elif props["powered"] != at(bulb)[1].get("lit"):
                    issue(
                        "event_buffer_phase",
                        tap,
                        at(bulb)[1].get("lit"),
                        props["powered"],
                    )
                break
        else:
            issue(
                "event_destination",
                end,
                "comparator followed by optional column repeater",
                list(bulb),
            )
            continue
        block, props = at(reader)
        if (
            block != "comparator"
            or props.get("mode") != "compare"
            or _offset(reader, props["facing"]) != bulb
        ):
            issue(
                "event_comparator",
                reader,
                "read bulb in compare mode",
                _state(block, props),
            )


def _controls(layout, at, issue):
    idle = {}
    distributed = layout.get("distributed_io") is True
    osc = layout.get("oscillator") or {}
    run = None
    if osc:
        run, root = _pos(osc["run"]), _pos(osc["root"])
        for key, pos, device in (
            ("run", run, "lever"),
            ("clock_root", root, "repeater"),
        ):
            b, props = at(pos)
            if b != device:
                issue(key + "_binding", pos, device, b)
            if props.get("powered") != "false":
                issue(key + "_active", pos, "powered=false", props.get("powered"))
            idle[key] = int(props.get("powered") == "true")
        if type(osc.get("period_gt")) != int or osc["period_gt"] <= 0:
            issue("clock_period", root, "positive GT", osc.get("period_gt"))
    contacts = set()
    for pad in layout.get("pads", []):
        term = _pos(pad["contact"])
        name, kind = pad["name"], pad["kind"]
        if term in contacts:
            issue("pad_duplicate", term, "one terminal per contact", name)
        contacts.add(term)
        if kind == "run":
            target = run
        elif kind in ("input", "clock", "output"):
            port_group = "outputs" if kind == "output" else "inputs"
            target = layout[port_group].get(name)
            if kind == "clock" and name != layout.get("clock"):
                issue("clock_name", term, layout.get("clock"), name)
        else:
            raise AnvilError(f"invalid pad role {kind!r}")
        if target is None or term != _pos(target):
            issue("pad_binding", term, target, name)
        want = ("repeater" if distributed else "redstone_lamp") if kind == "output" else "lever"
        if at(term)[0] != want:
            issue("pad_device", term, want, at(term)[0])
        facing = pad["facing"]
        if facing not in _EDGES:
            issue("pad_normal", term, "horizontal", facing)
        else:
            edge = _offset(term, facing)
            if at(edge)[0] != "air":
                issue("pad_access", edge, "air", at(edge)[0])
        socket = _pos(pad["socket"])
        b = at(socket)[0]
        if not (
            b.endswith(("_terracotta", "_concrete", "_wool")) and b != "black_terracotta"
            or b in ("polished_deepslate", "smooth_quartz", "redstone_lamp")
        ):
            issue("socket_material", socket, "conductive pad", b)
    if contacts or distributed:
        required = {
            _pos(p) for group in ("inputs", "outputs") for p in layout[group].values()
        }
        if run is not None:
            required.add(run)
        for p in sorted(required - contacts):
            issue("missing_pad", p, "external terminal", "missing")
    return idle


def _distributed_ports(layout, blocks, lo, hi, projection, issue, check_flag):
    """Read each buffered output and its physical driver from the saved world."""
    from ..verify import lvs, padcheck

    if layout.get("display") or layout.get("lamp_panel"):
        issue("die_display", None, "no display on a distributed die", "display present")
    surface = padcheck._Surface({**layout, "blocks": blocks}, bounds=(lo, hi))
    for pad in layout.get("pads", []):
        try:
            pin = surface.inspect(pad)
        except lvs.RuleError as err:
            issue("pad_electrical", err.info["position"], "valid distributed contact",
                  err.info["reason"], rule=err.info["rule"])
            continue
        if pin["kind"] != "output":
            continue
        contact = _pos(pin["contact"])
        if pin["tap"] == "logic":
            # The last driver is the original logic torch. A package may
            # have put one or more repeaters between it and the outside pin.
            driver = surface.logic_paths[contact][-1]
            expected = surface.at(driver)[1].get("lit") == "true"
            check_flag(contact, "powered", expected, "combinational_output")
        else:
            reg = layout["registers"][pin["register"]]
            expected = projection[_pos(reg["q"])]
            check_flag(contact, "powered", expected, "registered_output")
        # A forged output level cannot hide a broken branch. Every level
        # must agree with its independently recovered polarity at this site.
        for point, inverted in surface.paths[contact]:
            field = "lit" if surface.at(point)[0] in lvs.TORCH else "powered"
            check_flag(point, field, bool(expected) ^ inverted, "output_driver_phase")


def _wall_contacts(layout):
    """Return exactly the side of each top wall touched by its own door.

    Java forms one low connection to the open vertical trapdoor at the
    top. A closed door removes that connection. Lower blocks only change
    their central post. No other side is allowed to change.
    """
    contacts={}
    for event in layout.get("events",()):
        if event.get("kind")!="wall":continue
        x,_,z=_pos(event["receiver"])
        door=_pos(event["source"])
        head=(x,door[1],z)
        faces=[face for face in _EDGES if _offset(head,face)==door]
        if len(faces)!=1 or head in contacts:
            raise AnvilError(f"invalid wall actuator at {head}")
        contacts[head]=faces[0]
    return contacts


def _audit(snapshot, layout, expected, lo, hi, margin):
    blocks = snapshot.blocks
    changes = []
    allowed = []
    input_bits, register_bits, output_bits = {}, {}, {}
    projection, events = _idle_contract(layout)
    contacts = _wall_contacts(layout)
    distributed = layout.get("distributed_io", False)
    if type(distributed) is not bool:
        raise AnvilError("invalid distributed IO selector")

    def issue(kind, pos, before, after, **fields):
        changes.append(
            {
                "kind": kind,
                "position": list(pos),
                "expected": before,
                "actual": after,
                **fields,
            }
        )

    def at(q):
        return _parse(blocks.get(q, "air"))

    def check_flag(p, field, bit, kind):
        value = at(p)[1].get(field)
        want = "true" if bit else "false"
        if value != want:
            issue(kind, p, want, value, property=field)

    # A temporary capture is overwritten before every commit. On cold
    # reload its value may be either level, but the full shaft must agree
    # with the physical repeater and no observer may be in flight.
    captures=layout.get("captures",{})
    if captures:
        ports={e.get("state"):e for e in layout["events"]}
        for name,reg in captures.items():
            q=_pos(reg["q"])
            bit=int(at(q)[1].get("powered")=="true") if "idle_state" in layout else 0
            check_flag(q,"locked",True,"capture_lock")
            check_flag(q,"powered",bit,"capture_bit")
            for k in ("source","receiver"):
                events[_pos(ports[name][k])]=bit
            if ports[name]["kind"]=="wall":
                x,y,z=_pos(ports[name]["receiver"])
                for h in range(y+2,ports[name]["source"][1]+1):
                    events[x,h,z]=bit

    for p, design in expected.items():
        actual = blocks.get(p)
        if actual is None:
            issue("missing", p, design, "air")
            continue
        kind, partial = _parse(design)
        observed, now = at(p)
        if observed != kind:
            issue("replacement", p, design, actual)
            continue
        props = {**_defaults(kind), **partial}
        if kind.endswith("_wall") and p in events:
            props["up"] = "true" if events[p] else "false"
            if p in contacts:
                props[contacts[p]] = "low" if events[p] else "none"
        if kind == "redstone_wire":
            props.update(_dust_shape(p, blocks))
            if not 0 <= int(now["power"]) <= 15:
                issue("signal_range", p, "0..15", now["power"])
        for key, value in props.items():
            if key in ("lit", "powered", "locked", "power"):
                continue
            # The closed construction state is not the retained Q. Both
            # door fields are checked against the event phase below.
            if kind == "iron_trapdoor" and key == "open":
                continue
            # The segment above can automatically raise the wall's sides.
            # A missing side is still a fault.
            if (
                kind.endswith("_wall")
                and key in _EDGES
                and value == "low"
                and now.get(key) == "tall"
                and at(_offset(p, "up"))[0].endswith("_wall")
            ):
                continue
            if now.get(key) != value:
                issue("property", p, value, now.get(key), block=kind, property=key)
        if distributed and kind == "redstone_lamp":
            issue("die_lamp", p, "no lamp on a distributed die", actual)
        elif kind == "lever":
            check_flag(p, "powered", 0, "input_not_clear")
        elif kind == "observer":
            check_flag(p, "powered", 0, "observer_in_flight")
        elif kind in ("powered_rail", "activator_rail"):
            check_flag(p, "powered", 0, "rail_not_clear")
        elif kind == "iron_trapdoor":
            for key in ("open", "powered"):
                check_flag(p, key, events.get(p, 0), "door_phase")
        elif kind.endswith("copper_bulb"):
            check_flag(p, "powered", 0, "bulb_in_flight")
            check_flag(p, "lit", events.get(p, 0), "bulb_phase")
        elif kind == "comparator":
            signal = snapshot.comparators.get(p)
            if signal is None or not 0 <= signal <= 15:
                issue("comparator_entity", p, "OutputSignal 0..15", signal)
            else:
                check_flag(p, "powered", signal > 0, "comparator_phase")
                rear = _offset(p, now["facing"])
                if at(rear)[0].endswith("copper_bulb"):
                    want = 15 if at(rear)[1].get("lit") == "true" else 0
                    if signal != want:
                        issue("comparator_output", p, want, signal)
        elif kind == "repeater":
            # Lock status is dynamic. Check it against an actual side driver,
            # not the default state of a newly placed repeater.
            sides = (
                ("east", "west")
                if now["facing"] in ("north", "south")
                else ("north", "south")
            )
            lock = False
            for face in sides:
                neighbor, values = at(_offset(p, face))
                if (
                    neighbor in ("repeater", "comparator")
                    and values["facing"] == face
                    and values["powered"] == "true"
                ):
                    lock = True
            check_flag(p, "locked", lock, "inconsistent_lock")

    _check_events(layout, at, issue)
    controls = _controls(layout, at, issue)
    if distributed:
        _distributed_ports(layout, blocks, lo, hi, projection, issue, check_flag)
    trimmed = _legacy_trim(layout)
    for p, state in blocks.items():
        if p in expected:
            continue
        name = at(p)[0]
        x, y, z = p
        # The original flat-world template ends at Y=58. Do not excuse any
        # conductor inside the actual device box or a power source below it.
        floor = (
            y == 58
            and y < lo[1]
            and name in {"white_concrete", "smooth_quartz", "polished_deepslate"}
        )
        outside = any(not l <= v <= h for l, v, h in zip(lo, p, hi, strict=True))
        dry_sign = (
            outside and _SIGN.fullmatch(name) and at(p)[1].get("waterlogged") == "false"
        )
        if floor or dry_sign or trimmed.get(p) == name:
            allowed.append([x, y, z, state])
            continue
        issue("extra", p, "air", state)
    for p, signal in snapshot.comparators.items():
        if at(p)[0] != "comparator":
            issue("orphan_comparator", p, "comparator", at(p)[0], signal=signal)
    for p, block, tick in snapshot.ticks:
        issue("pending_tick", p, "none", block, delay=tick)
    for name, pos in layout["inputs"].items():
        p = _pos(pos)
        if at(p)[0] != "lever":
            issue("input_binding", p, "lever", at(p)[0], name=name)
        input_bits[name] = int(at(p)[1].get("powered") == "true")
    for name, pos in layout["outputs"].items():
        p = _pos(pos)
        device, field = ("repeater", "powered") if distributed else ("redstone_lamp", "lit")
        if at(p)[0] != device:
            issue("output_binding", p, device, at(p)[0], name=name)
        output_bits[name] = int(at(p)[1].get(field) == "true")
        if name in layout.get("idle_outputs", {}):
            check_flag(p, field, layout["idle_outputs"][name], "idle_output")
    for name, reg in layout.get("registers", {}).items():
        if reg.get("storage")=="copper_bulb":
            q=_pos(reg["q"])
            if at(q)[0]!="waxed_copper_bulb":
                issue("storage_device",q,"waxed_copper_bulb",at(q)[0])
            check_flag(q,"lit",projection[q],"stored_bit")
            check_flag(q,"powered",False,"gate_phase")
            register_bits[name]=int(at(q)[1].get("lit")=="true")
            continue
        slave, q = (_pos(reg[k]) for k in ("slave", "q"))
        if layout.get("sram") or layout.get("memories") or reg.get("storage")=="locked_repeater":
            if slave != q or at(slave)[0] != "repeater":
                issue("word_cell", slave, "Q at storage repeater", q)
        else:
            check_flag(_pos(reg["master"]), "locked", False, "master_phase")
        check_flag(slave, "locked", True, "slave_phase")
        check_flag(slave, "powered", projection[q], "stored_bit")
        register_bits[name] = int(at(slave)[1].get("powered") == "true")
        if at(q)[0] == "redstone_lamp":
            check_flag(q, "lit", projection[q], "q_phase")
    digest = hashlib.sha256()
    for (x, y, z), state in sorted(blocks.items()):
        digest.update(f"{x},{y},{z} {state}\n".encode())
    return {
        "status": "FAIL" if changes else "PASS",
        "box": {"low": list(lo), "high": list(hi), "margin": margin},
        "chunks": snapshot.chunks,
        "versions": dict(snapshot.versions),
        "blocks_checked": len(expected),
        "blocks_read": len(blocks),
        "snapshot_sha256": digest.hexdigest(),
        "differences": changes,
        "difference_count": len(changes),
        "counts": dict(Counter(d["kind"] for d in changes)),
        "allowed_extras": allowed,
        "idle": {
            "inputs": input_bits,
            "registers": register_bits,
            "outputs": output_bits,
            **controls,
            "comparator_entities": len(snapshot.comparators),
            "pending_ticks": len(snapshot.ticks),
        },
    }


def audit(world: Path, layout: dict, *, margin=1):
    """Complete geometry diff and quiescent-state checks. No labels are trusted."""
    try:
        expected = {}
        for x, y, z, block, *_ in layout["blocks"]:
            p = _pos((x, y, z))
            if p in expected:
                raise AnvilError(f"multiple intended blocks at {p}")
            expected[p] = block
        if not expected:
            raise AnvilError("empty layout")
        # Don't spread all voxel coordinates into a giant Python argument list.
        lo = tuple(min(p[i] for p in expected) for i in range(3))
        hi = tuple(max(p[i] for p in expected) for i in range(3))
        snapshot = _scan(world, lo, hi, margin)
        return _audit(snapshot, layout, expected, lo, hi, margin)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        EOFError,
        zlib.error,
        BadZipFile,
        RuntimeError,
    ) as error:
        return {
            "status": "FAIL",
            "reason": f"{type(error).__name__}: {error}",
            "difference_count": 1,
            "counts": {"incomplete": 1},
            "differences": [{"kind": "incomplete", "detail": str(error)}],
        }
