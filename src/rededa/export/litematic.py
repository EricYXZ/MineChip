"""Litematica v7.1, a sparse world view over a continuous packed bit array.

Interoperability references (the upstream 26.4 branches):
https://github.com/sakura-ryoko/litematica/tree/26.4/src/main/java/fi/dy/masa/litematica/schematic
https://github.com/sakura-ryoko/malilib/blob/26.4/src/main/java/fi/dy/masa/malilib/util/game/BlockUtils.java
https://github.com/sakura-ryoko/malilib/blob/26.4/src/main/java/fi/dy/masa/malilib/util/data/tag/util/DataTypeUtils.java

The writer emits one positive-size region at (0, 0, 0). Placement origin
therefore corresponds to the supplied inclusive lower world corner. The
reader also accepts signed region sizes and reports world coordinates.
Entity positions are relative to the minimum corner of each region.
"""

from __future__ import annotations

from array import array
from collections.abc import Mapping
from functools import lru_cache
import gzip
import hashlib
import io
from math import prod
from pathlib import Path
import re
import struct
import tempfile
import zlib

import nbtlib as n
import numpy as np

from ..export.profiles import BY_VERSION, DEFAULT

VERSION = DEFAULT.schematic_version
SUB_VERSION = 1
_MASK = (1 << 64) - 1
_ID = re.compile(r"(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+")
_PROPERTY = re.compile(r"[a-z0-9_.-]+=[a-z0-9_.-]+")
_AIR = {"air", "cave_air", "void_air"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _point(point):
    if (
        not isinstance(point, (tuple, list))
        or len(point) != 3
        or not all(
            isinstance(i, int) and not isinstance(i, bool) and -(2**31) <= i < 2**31 for i in point
        )
    ):
        raise ValueError(f"expected three integer block coordinates, got {point!r}")
    return tuple(map(int, point))


def _vector(point):
    return n.Compound({k: n.Int(i) for k, i in zip("xyz", point, strict=True)})


def _coordinates(tag):
    _require(
        isinstance(tag, n.Compound) and all(isinstance(tag.get(k), n.Int) for k in "xyz"),
        "invalid Litematica position or size",
    )
    return tuple(int(tag[k]) for k in "xyz")


@lru_cache(maxsize=8192)
def canonical_state(text):
    """Normalize a block ID and sort the explicitly supplied properties."""
    _require(isinstance(text, str), "expected a block state string")
    name, separator, properties = text.partition("[")
    _require(_ID.fullmatch(name), f"invalid block name {name!r}")
    name = name.removeprefix("minecraft:")
    if not separator:
        return name
    fields = properties[:-1].split(",")
    _require(
        properties.endswith("]")
        and all(_PROPERTY.fullmatch(field) for field in fields)
        and len({field.partition("=")[0] for field in fields}) == len(fields),
        f"invalid or duplicate block properties in {text!r}",
    )
    return name + "[" + ",".join(sorted(fields, key=lambda field: field.partition("=")[0])) + "]"


def _palette_entry(text):
    name, sep, props = text.partition("[")
    tag = n.Compound(Name=n.String(name if ":" in name else "minecraft:" + name))
    if sep:
        tag["Properties"] = n.Compound(
            {k: n.String(v) for k, v in (pair.split("=") for pair in props[:-1].split(","))}
        )
    return tag


def _decode_state(tag):
    _require(isinstance(tag, n.Compound), "invalid palette entry")
    # MaLiLib writes Name/Properties, but also accepts the new vanilla keys.
    name = tag.get("Name", tag.get("id"))
    props = tag.get("Properties", tag.get("properties", n.Compound()))
    _require(
        isinstance(name, n.String)
        and _ID.fullmatch(name)
        and isinstance(props, n.Compound)
        and tag.get("id", name) == name
        and tag.get("properties", props) == props
        and all(
            isinstance(value, n.String) and _PROPERTY.fullmatch(f"{key}={value}")
            for key, value in props.items()
        ),
        "inconsistent Litematica block palette",
    )
    if props:
        name = str(name) + "[" + ",".join(f"{k}={v}" for k, v in props.items()) + "]"
    return canonical_state(str(name))


def _utf(text):
    # Java DataInput.readUTF uses two encoded UTF-16 units for a character
    # outside the BMP. A regular UTF-8 four-byte sequence is invalid there.
    raw = text.encode("utf8", "surrogatepass")
    if not text.isascii() and any(ord(c) > 0xFFFF for c in text):
        units = text.encode("utf-16-be", "surrogatepass")
        raw = "".join(chr(v) for (v,) in struct.iter_unpack(">H", units)).encode(
            "utf8", "surrogatepass"
        )
    raw = raw.replace(b"\0", b"\xc0\x80")
    _require(len(raw) <= 65535, "NBT string exceeds the Java UTF length limit")
    return struct.pack(">H", len(raw)) + raw


def _write_payload(stream, value):
    if isinstance(value, n.Compound):
        for key, child in value.items():
            _require(
                isinstance(key, str) and isinstance(child, n.Base) and child.tag_id,
                "block entities require typed NBT values and string keys",
            )
            stream.write(bytes([child.tag_id]) + _utf(key))
            _write_payload(stream, child)
        stream.write(b"\0")
    elif isinstance(value, n.List):
        stream.write(struct.pack(">Bi", value.subtype.tag_id, len(value)))
        for child in value:
            _write_payload(stream, child)
    elif isinstance(value, n.String):
        stream.write(_utf(value))
    elif isinstance(value, (n.ByteArray, n.IntArray, n.LongArray)):
        stream.write(struct.pack(">i", len(value)))
        stream.write(
            memoryview(np.ascontiguousarray(value, dtype=value.item_type["big"])).cast("B")
        )
    else:
        value.write(stream)


class _Reader:
    """NBT with exact reads, duplicate-key rejection and Java string handling."""

    def __init__(self, stream):
        self.stream = stream

    def read(self, length):
        _require(length >= 0, "negative NBT payload size")
        if length > 8 * 1024 * 1024:
            # A malformed signed array length must not trigger an up-front
            # multi-gigabyte allocation before the first missing byte.
            data = bytearray()
            while len(data) < length:
                chunk = self.stream.read(min(1048576, length - len(data)))
                _require(chunk, "truncated Litematica NBT")
                data.extend(chunk)
        else:
            data = self.stream.read(length)
        _require(len(data) == length, "truncated Litematica NBT")
        return data

    def text(self):
        size = struct.unpack(">H", self.read(2))[0]
        raw = self.read(size).replace(b"\xc0\x80", b"\0")
        value = raw.decode("utf8", "surrogatepass")
        if not value.isascii():
            value = value.encode("utf-16-be", "surrogatepass").decode("utf-16-be", "surrogatepass")
        return value

    def tag(self, kind, depth=0):
        _require(depth <= 512 and 1 <= kind <= 12, "invalid NBT tag or depth")
        if kind == 10:
            result = n.Compound()
            while child := self.read(1)[0]:
                key = self.text()
                _require(key not in result, "duplicate Litematica NBT key")
                result[key] = self.tag(child, depth + 1)
            return result
        if kind == 9:
            child, count = struct.unpack(">Bi", self.read(5))
            _require(0 <= count and child <= 12 and (child or not count), "invalid NBT list")
            return n.List[n.Base.get_tag(child)](self.tag(child, depth + 1) for _ in range(count))
        if kind == 8:
            return n.String(self.text())
        return n.Base.get_tag(kind).parse(self)


def _load(path):
    try:
        with gzip.open(path, "rb") as source:
            reader = _Reader(source)
            _require(reader.read(1) == b"\x0a", "expected a compound NBT root")
            reader.text()
            root = reader.tag(10)
            _require(not source.read(1), "trailing schematic data")
            return root
    except (gzip.BadGzipFile, EOFError, zlib.error, RecursionError) as exc:
        raise ValueError("invalid compressed Litematica file") from exc


def _bits(count):
    return max(2, (count - 1).bit_length())


def _pack(blocks, low, size, lookup, bits):
    # Air is zero. Write only non-air entries, without a dense voxel grid.
    words = array("Q", [0]) * ((prod(size) * bits + 63) // 64)
    width, height, length = size
    x0, y0, z0 = low
    for position, text in blocks.items():
        x, y, z = _point(position)
        x, y, z = x - x0, y - y0, z - z0
        if not (0 <= x < width and 0 <= y < height and 0 <= z < length):
            raise ValueError(f"block outside schematic bounds at {position}")
        item = lookup[text]
        word, shift = divmod(((y * length + z) * width + x) * bits, 64)
        words[word] |= (item << shift) & _MASK
        if shift + bits > 64:
            words[word + 1] |= item >> (64 - shift)
    return n.LongArray(np.frombuffer(words, dtype=np.int64))


def _unpack(words, palette, low, size, blocks):
    bits = _bits(len(palette))
    count = prod(size)
    _require(
        isinstance(words, n.LongArray) and len(words) == (count * bits + 63) // 64,
        "incorrect packed block array length",
    )
    packed = np.asarray(words).view(">u8")
    used = (count * bits) % 64
    _require(not used or int(packed[-1]) >> used == 0, "nonzero padding in packed block array")
    # Intern axis coordinates, not just state strings. Large redstone
    # designs reuse the same few hundred integer coordinates many times.
    axes = []
    for start, nvalues in zip(low, size, strict=True):
        values = range(start, start + nvalues)
        axes.append(tuple(values) if nvalues <= 32768 else values)
    xs, ys, zs = axes
    width, _, length = size
    for begin in range(0, count, 65536):
        offsets = np.arange(begin, min(begin + 65536, count), dtype=np.uint64) * bits
        index, shift = offsets >> 6, offsets & 63
        ids = packed[index] >> shift
        crossing = shift > 64 - bits
        if np.any(crossing):
            ids[crossing] |= packed[index[crossing] + 1] << (64 - shift[crossing])
        ids &= (1 << bits) - 1
        _require(int(ids.max()) < len(palette), "block index outside palette")
        for offset in np.flatnonzero(ids):
            yz, x = divmod(begin + int(offset), width)
            y, z = divmod(yz, length)
            pos = xs[x], ys[y], zs[z]
            value = palette[int(ids[offset])]
            if value not in _AIR:
                _require(
                    pos not in blocks or blocks[pos] == value,
                    "overlapping Litematica regions disagree",
                )
                blocks[pos] = value


def _digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _summary(path, *, name, size, data_version, block_count, block_entity_count, palette_size):
    return dict(
        version=BY_VERSION.get(data_version, DEFAULT).schematic_version,
        sub_version=SUB_VERSION,
        data_version=data_version,
        name=name,
        size=list(size),
        volume=prod(size),
        block_count=block_count,
        block_entity_count=block_entity_count,
        palette_size=palette_size,
        bits_per_block=_bits(palette_size),
        bytes=path.stat().st_size,
        sha256=_digest(path),
    )


def write(path, *, name, low, high, blocks, block_entities=None, data_version=DEFAULT.data_version, description=""):
    """Write a deterministic, compressed single-region selection. Bounds include air margins.

    The caller owns the world-space mapping. Only top-level block entity
    coordinates are relocated. Timestamps are zero for reproducible builds.
    """
    path = Path(path)
    low, high = _point(low), _point(high)
    size = tuple(b - a + 1 for a, b in zip(low, high, strict=True))
    _require(min(size) > 0 and prod(size) < 2**31, "invalid or oversized schematic bounds")
    _require(
        isinstance(name, str) and name and isinstance(description, str),
        "invalid schematic name or description",
    )
    _require(
        type(data_version) is int and data_version in BY_VERSION, "invalid Minecraft data version"
    )
    _require(isinstance(blocks, Mapping), "expected a block position mapping")
    block_entities = {} if block_entities is None else block_entities
    _require(isinstance(block_entities, Mapping), "expected a block entity mapping")
    aliases = {state: canonical_state(state) for state in set(blocks.values())}
    _require(
        not any(v.partition("[")[0] in _AIR for v in aliases.values()), "supply only non-air blocks"
    )
    profile = BY_VERSION[data_version]
    palette = ["air", *sorted(set(aliases.values()))]
    for state in palette:
        profile.check(state)
    ids = {text: i for i, text in enumerate(palette)}
    lookup = {raw: ids[text] for raw, text in aliases.items()}
    packed = _pack(blocks, low, size, lookup, _bits(len(palette)))
    tiles = n.List[n.Compound]()
    for position in sorted(block_entities):
        pos = _point(position)
        entity = block_entities[position]
        _require(
            pos in blocks
            and isinstance(entity, n.Compound)
            and isinstance(entity.get("id"), n.String)
            and entity["id"],
            f"invalid or orphan block entity at {position}",
        )
        local = n.Compound(entity)
        local.update(_vector(tuple(v - a for v, a in zip(pos, low, strict=True))))
        tiles.append(local)
    metadata = n.Compound(
        Name=n.String(name),
        Author=n.String("MineChip"),
        Description=n.String(description),
        TimeCreated=n.Long(0),
        TimeModified=n.Long(0),
        RegionCount=n.Int(1),
        TotalBlocks=n.Int(len(blocks)),
        TotalVolume=n.Int(prod(size)),
        EnclosingSize=_vector(size),
    )
    region = n.Compound(
        Position=_vector((0, 0, 0)),
        Size=_vector(size),
        BlockStatePalette=n.List[n.Compound](_palette_entry(t) for t in palette),
        BlockStates=packed,
        TileEntities=tiles,
        Entities=n.List[n.Compound](),
        PendingBlockTicks=n.List[n.Compound](),
        PendingFluidTicks=n.List[n.Compound](),
    )
    root = n.Compound(
        Version=n.Int(profile.schematic_version),
        SubVersion=n.Int(SUB_VERSION),
        MinecraftDataVersion=n.Int(data_version),
        Metadata=metadata,
        Regions=n.Compound({name: region}),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        artifact = Path(temp) / "selection.litematic"
        with artifact.open("wb") as raw:
            with gzip.GzipFile(
                filename="", fileobj=raw, mode="wb", mtime=0, compresslevel=6
            ) as zipped:
                with io.BufferedWriter(zipped, buffer_size=131072) as stream:
                    stream.write(b"\x0a\x00\x00")
                    _write_payload(stream, root)
        artifact.replace(path)
    return _summary(
        path,
        name=name,
        size=size,
        data_version=data_version,
        block_count=len(blocks),
        block_entity_count=len(tiles),
        palette_size=len(palette),
    )


def read(path, *, origin=(0, 0, 0)):
    """Read v2..7 block and block-entity data, translating the schematic origin.

    The returned sparse mapping omits air, drops the default minecraft:
    namespace and keeps explicit properties in sorted order. Free entities
    and scheduled ticks are not part of this placement API.
    """
    path = Path(path)
    origin = _point(origin)
    root = _load(path)
    version = root.get("Version")
    subversion = root.get("SubVersion", n.Int(0))
    data_version = root.get("MinecraftDataVersion")
    meta, regions = root.get("Metadata"), root.get("Regions")
    _require(
        isinstance(version, n.Int)
        and 2 <= version <= VERSION
        and isinstance(subversion, n.Int)
        and isinstance(data_version, n.Int)
        and data_version > 0,
        "unsupported Litematica version",
    )
    _require(
        isinstance(meta, n.Compound) and isinstance(regions, n.Compound) and regions,
        "missing Litematica metadata or regions",
    )
    _require(
        isinstance(meta.get("Name"), n.String)
        and meta.get("RegionCount", len(regions)) == len(regions),
        "invalid Litematica metadata",
    )
    blocks, entities = {}, {}
    lows, highs = [], []
    palette_size = 0
    for region in regions.values():
        _require(isinstance(region, n.Compound), "invalid Litematica region")
        delta = _coordinates(region.get("Position"))
        extent = _coordinates(region.get("Size"))
        size = tuple(map(abs, extent))
        _require(min(size) > 0 and prod(size) < 2**31, "invalid Litematica region size")
        low = tuple(o + d + min(0, v + 1) for o, d, v in zip(origin, delta, extent, strict=True))
        high = tuple(a + b - 1 for a, b in zip(low, size, strict=True))
        lows.append(_point(low))
        highs.append(_point(high))
        entries = region.get("BlockStatePalette")
        _require(isinstance(entries, n.List) and entries, "empty Litematica palette")
        palette = [_decode_state(t) for t in entries]
        _require(palette[0] == "air", "Litematica requires palette entry zero to be air")
        palette_size = max(palette_size, len(palette))
        _unpack(region.get("BlockStates"), palette, low, size, blocks)
        tiles = region.get("TileEntities", n.List[n.Compound]())
        _require(isinstance(tiles, n.List), "invalid TileEntities")
        for entity in tiles:
            local = _coordinates(entity)
            _require(
                all(0 <= v < end for v, end in zip(local, size, strict=True)),
                "block entity outside region",
            )
            pos = tuple(a + b for a, b in zip(low, local, strict=True))
            _require(
                pos in blocks
                and pos not in entities
                and isinstance(entity.get("id"), n.String)
                and entity["id"],
                "invalid or orphan block entity",
            )
            entity.update(_vector(pos))
            entities[pos] = entity
    low = tuple(map(min, zip(*lows, strict=True)))
    high = tuple(map(max, zip(*highs, strict=True)))
    size = tuple(b - a + 1 for a, b in zip(low, high, strict=True))
    _require(_coordinates(meta.get("EnclosingSize")) == size, "wrong schematic enclosing size")
    if len(regions) == 1:
        _require(
            meta.get("TotalVolume", prod(size)) == prod(size)
            and meta.get("TotalBlocks", len(blocks)) == len(blocks),
            "wrong schematic block or volume count",
        )
    result = _summary(
        path,
        name=str(meta["Name"]),
        size=size,
        data_version=int(data_version),
        block_count=len(blocks),
        block_entity_count=len(entities),
        palette_size=palette_size,
    )
    result.update(
        version=int(version),
        sub_version=int(subversion),
        author=str(meta.get("Author", "")),
        description=str(meta.get("Description", "")),
        region_count=len(regions),
        low=list(low),
        high=list(high),
        blocks=blocks,
        block_entities=entities,
    )
    return result
