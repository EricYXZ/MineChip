"""Stream sparse Java structure templates, including whole-chip files.

Only the palette and optional block entities need NBT object trees. There
is no volume-sized array or Python Compound per ordinary block. The 48-block
limit belongs to the vanilla structure block, not to StructureTemplate.
"""

from __future__ import annotations

from collections.abc import Mapping
import gzip
import hashlib
import io
from pathlib import Path
import re
import struct
from tempfile import NamedTemporaryFile
import zlib

import nbtlib as nbt
import numpy as np

from ..export.profiles import BY_VERSION, DEFAULT

DATA_VERSION = DEFAULT.data_version
MAX_SIZE_PER_AXIS = 48
_MAX_INT = (1 << 31) - 1
_BLOCK_ID = re.compile(r"[a-z0-9_.-]+(?:/[a-z0-9_.-]+)*")
_PROPERTY = re.compile(r"[a-z0-9_]+")
_POS = b"\x09\x00\x03pos\x03\x00\x00\x00\x03"
_STATE = b"\x03\x00\x05state"
_RECORD = struct.Struct(">11siii8siB")
_NUMERIC = {i: struct.Struct(">" + fmt) for i, fmt in enumerate("bhiqfd", 1)}
_ARRAY = {7: np.dtype("i1"), 11: np.dtype(">i4"), 12: np.dtype(">i8")}


def _need(ok, detail):
    if not ok:
        raise ValueError(f"Java structure: {detail}")


def _xyz(point):
    _need(
        isinstance(point, (tuple, list)) and len(point) == 3 and all(type(x) is int for x in point),
        "expected three integer coordinates",
    )
    return tuple(point)


def _utf(text):
    """DataOutput.writeUTF uses modified UTF-8, including for sign text."""
    _need(isinstance(text, str), "expected a string tag name")
    if text.isascii():
        raw = text.encode("ascii")
    else:
        units = struct.iter_unpack(">H", text.encode("utf-16-be", "surrogatepass"))
        raw = "".join(chr(code) for (code,) in units).encode("utf-8", "surrogatepass")
    raw = raw.replace(b"\0", b"\xc0\x80")
    _need(len(raw) <= 65535, "string exceeds Java's 65535-byte limit")
    return struct.pack(">H", len(raw)) + raw


def _tag_id(value):
    code = getattr(value, "tag_id", None)
    _need(isinstance(value, nbt.Base) and code in range(1, 13), "expected a typed NBT value")
    return code


def _payload(out, value, depth=0):
    """Encode nested block entities without losing Java UTF-16 surrogates."""
    _need(depth <= 128, "excessive NBT nesting")
    kind = _tag_id(value)
    if kind == 10:
        for key, child in value.items():
            out.write(bytes([_tag_id(child)]) + _utf(key))
            _payload(out, child, depth + 1)
        out.write(b"\0")
    elif kind == 9:
        out.write(struct.pack(">Bi", value.subtype.tag_id, len(value)))
        for child in value:
            _payload(out, child, depth + 1)
    elif kind == 8:
        out.write(_utf(value))
    else:
        value.write(out, byteorder="big")


def _state(raw, profile):
    profile.check(raw)
    id_key, props_key = profile.palette
    name, sep, attrs = raw.removeprefix("minecraft:").partition("[")
    _need(_BLOCK_ID.fullmatch(name), f"invalid vanilla block id {name!r}")
    result = nbt.Compound({id_key: nbt.String("minecraft:" + name)})
    if sep:
        _need(attrs.endswith("]"), "unterminated state properties")
        props = nbt.Compound()
        for item in attrs[:-1].split(","):
            key, eq, value = item.partition("=")
            _need(
                eq and _PROPERTY.fullmatch(key) and _PROPERTY.fullmatch(value) and key not in props,
                f"bad or duplicate block property {item!r}",
            )
            props[key] = nbt.String(value)
        result[props_key] = props
    return result


def _label(item, profile):
    id_key, props_key = profile.palette
    # NbtUtils.readBlockState reads id/properties in 26.4 and silently
    # substitutes air for the old Name/Properties encoding.
    _need(
        isinstance(item, nbt.Compound)
        and set(item) <= {id_key, props_key}
        and isinstance(item.get(id_key), nbt.String),
        f"expected a Java {profile.java} palette entry with {id_key}",
    )
    name = str(item[id_key]).removeprefix("minecraft:")
    profile.check(name)
    _need(_BLOCK_ID.fullmatch(name), "invalid vanilla palette id")
    props = item.get(props_key)
    if props is None:
        return name
    _need(
        isinstance(props, nbt.Compound)
        and all(
            _PROPERTY.fullmatch(key)
            and isinstance(value, nbt.String)
            and _PROPERTY.fullmatch(value)
            for key, value in props.items()
        ),
        "invalid palette properties",
    )
    if not props:
        return name
    return name + "[" + ",".join(f"{key}={value}" for key, value in props.items()) + "]"


def _encode(out, origin, size, blocks, entities, profile):
    out.write(b"\x0a\0\0")
    out.write(b"\x09" + _utf("size") + struct.pack(">Biiii", 3, 3, *size))
    out.write(b"\x09" + _utf("entities") + b"\0" * 5)
    out.write(b"\x09" + _utf("blocks") + struct.pack(">Bi", 10, len(blocks)))
    palette = []
    indices = {}
    ox, oy, oz = origin
    w, h, d = size
    for point, raw in blocks.items():
        x, y, z = _xyz(point)
        x, y, z = x - ox, y - oy, z - oz
        if not (0 <= x < w and 0 <= y < h and 0 <= z < d):
            raise ValueError(f"Java structure: block outside inclusive box at {point}")
        _need(isinstance(raw, str), "expected a block state string")
        label = raw.removeprefix("minecraft:")
        index = indices.get(label)
        if index is None:
            value = _state(raw, profile)
            _need(
                value[profile.palette[0]] not in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air"),
                "omit air from the sparse block map",
            )
            indices[label] = index = len(palette)
            palette.append(value)
        entity = entities.get(point)
        out.write(_RECORD.pack(_POS, x, y, z, _STATE, index, 10 if entity is not None else 0))
        if entity is not None:
            out.write(b"\0\x03nbt")
            _payload(out, entity)
            out.write(b"\0")
    out.write(b"\x09" + _utf("palette") + struct.pack(">Bi", 10, len(palette)))
    for entry in palette:
        _payload(out, entry)
    out.write(b"\x03" + _utf("DataVersion") + struct.pack(">i", profile.data_version) + b"\0")
    return len(palette)


def write(path, *, name, low, high, blocks, block_entities=None, data_version=DATA_VERSION):
    """Write a gzip template using inclusive world bounds and sparse non-air cells.

    The name identifies the artifact in the returned report. Vanilla resolves
    templates by resource path and does not serialize a template name. Supply
    block-entity payloads as native Compound tags, without world coordinates.
    No free-moving entities, commands or placement offsets are synthesized.
    """
    _need(
        type(data_version) is int and data_version in BY_VERSION,
        "unsupported Java structure DataVersion",
    )
    _need(isinstance(name, str) and bool(name), "expected a nonempty structure name")
    origin, end = _xyz(low), _xyz(high)
    size = [b - a + 1 for a, b in zip(origin, end, strict=True)]
    _need(all(0 < n <= _MAX_INT for n in size), "expected ordered, inclusive structure bounds")
    entities = {} if block_entities is None else block_entities
    _need(
        isinstance(blocks, Mapping) and len(blocks) <= _MAX_INT and isinstance(entities, Mapping),
        "expected coordinate mappings",
    )
    for point, entity in entities.items():
        _xyz(point)
        _need(
            point in blocks and isinstance(entity, nbt.Compound), "orphaned or invalid block entity"
        )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never expose a partial template in the export directory.
    tmp = NamedTemporaryFile(dir=path.parent, prefix=".structure-", delete=False)
    staging = Path(tmp.name)
    try:
        with tmp:
            with gzip.GzipFile(
                filename="", mode="wb", fileobj=tmp, compresslevel=6, mtime=0
            ) as stream:
                with io.BufferedWriter(stream, buffer_size=128 * 1024) as out:
                    count = _encode(out, origin, size, blocks, entities, BY_VERSION[data_version])
            length = tmp.tell()
            tmp.seek(0)
            digest = hashlib.file_digest(tmp, "sha256").hexdigest()
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)
    return dict(
        name=name,
        size=size,
        blocks=len(blocks),
        block_entities=len(entities),
        palette=count,
        structure_block_compatible=max(size) <= MAX_SIZE_PER_AXIS,
        data_version=data_version,
        sha256=digest,
        bytes=length,
    )


class _Reader:
    """Strict big-endian NBT reader with one record of lookahead."""

    def __init__(self, stream):
        self.stream = stream
        self.pending = b""

    def take(self, n):
        prefix = self.pending[:n]
        if prefix:
            self.pending = self.pending[n:]
        data = prefix + self.stream.read(n - len(prefix))
        _need(len(data) == n, "truncated NBT")
        return data

    def text(self):
        n = int.from_bytes(self.take(2), "big")
        raw = self.take(n)
        if raw.isascii():
            return raw.decode("ascii")
        units = raw.replace(b"\xc0\x80", b"\0").decode("utf-8", "surrogatepass")
        return units.encode("utf-16-be", "surrogatepass").decode("utf-16-be", "surrogatepass")

    def list_header(self):
        kind, count = struct.unpack(">Bi", self.take(5))
        _need(kind <= 12 and count >= 0 and (kind or not count), "invalid NBT list")
        return kind, count

    def value(self, kind, depth=0):
        _need(depth <= 128 and 1 <= kind <= 12, "bad NBT tag or excessive nesting")
        tag = nbt.Base.get_tag(kind)
        if kind in _NUMERIC:
            fmt = _NUMERIC[kind]
            return tag(fmt.unpack(self.take(fmt.size))[0])
        if kind in _ARRAY:
            length = struct.unpack(">i", self.take(4))[0] * _ARRAY[kind].itemsize
            _need(0 <= length <= 64 * 1024**2, "invalid entity array length")
            return tag(np.frombuffer(self.take(length), dtype=_ARRAY[kind]))
        if kind == 8:
            return tag(self.text())
        if kind == 9:
            subtype, count = self.list_header()
            _need(count <= 1024**2, "oversized non-block NBT list")
            return nbt.List[nbt.Base.get_tag(subtype)](
                self.value(subtype, depth + 1) for _ in range(count)
            )
        result = nbt.Compound()
        while child := self.take(1)[0]:
            key = self.text()
            _need(key not in result, "duplicate NBT key")
            result[key] = self.value(child, depth + 1)
        return result

    def blocks(self, origin):
        kind, count = self.list_header()
        _need(kind == 10 or (kind == count == 0), "expected a list of block compounds")
        cells, entities = {}, {}
        ox, oy, oz = origin
        for _ in range(count):
            raw = self.stream.read(_RECORD.size)
            _need(len(raw) == _RECORD.size, "truncated block record")
            tag, x, y, z, key, index, end = _RECORD.unpack(raw)
            entity = None
            if tag != _POS or key != _STATE or end:
                # Vanilla also emits nbt before pos. Decode any field order
                # as a normal NBT compound, replaying only the lookahead.
                self.pending = raw
                entry = self.value(10)
                _need(
                    not self.pending
                    and set(entry) <= {"pos", "state", "nbt"}
                    and isinstance(entry.get("state"), nbt.Int),
                    "invalid structure block",
                )
                x, y, z = _triplet(entry.get("pos"))
                index = int(entry["state"])
                entity = entry.get("nbt")
                _need(
                    entity is None or isinstance(entity, nbt.Compound), "invalid block-entity NBT"
                )
            pos = (ox + x, oy + y, oz + z)
            _need(pos not in cells, "duplicate block position")
            cells[pos] = index
            if entity is not None:
                entities[pos] = entity
        return cells, entities


def _triplet(value):
    _need(
        isinstance(value, nbt.List) and value.subtype is nbt.Int and len(value) == 3,
        "expected a list of three TAG_Int coordinates",
    )
    return tuple(map(int, value))


def _decode(stream, origin):
    reader = _Reader(stream)
    _need(reader.take(1) == b"\x0a", "expected a compound root")
    reader.text()
    root = {}
    while kind := reader.take(1)[0]:
        name = reader.text()
        _need(name not in root, "duplicate root tag")
        if name == "blocks":
            _need(kind == 9, "expected a blocks list")
            root[name] = reader.blocks(origin)
        else:
            root[name] = reader.value(kind)
    _need(not stream.read(1), "trailing data after structure root")
    version = root.get("DataVersion")
    _need(
        isinstance(version, nbt.Int) and int(version) in BY_VERSION,
        "unsupported Java structure DataVersion",
    )
    size = _triplet(root.get("size"))
    _need(min(size) > 0, "invalid structure dimensions")
    _need("blocks" in root and "palettes" not in root, "expected a single-palette structure")
    ids = root.get("palette")
    _need(isinstance(ids, nbt.List) and (ids.subtype is nbt.Compound or not ids), "invalid palette")
    palette = [_label(item, BY_VERSION[int(version)]) for item in ids]
    other = root.get("entities")
    _need(
        isinstance(other, nbt.List) and (other.subtype is nbt.Compound or not other),
        "invalid entities",
    )
    cells, entities = root["blocks"]
    ox, oy, oz = origin
    w, h, d = size
    for pos, index in cells.items():
        x, y, z = pos
        _need(
            ox <= x < ox + w and oy <= y < oy + h and oz <= z < oz + d,
            "block outside structure bounds",
        )
        _need(0 <= index < len(palette), "palette index out of range")
        cells[pos] = palette[index]
    return dict(
        blocks=cells,
        block_entities=entities,
        size=list(size),
        data_version=int(version),
        entities=other,
        palette=palette,
        structure_block_compatible=max(size) <= MAX_SIZE_PER_AXIS,
    )


def read(path, *, origin=(0, 0, 0)):
    """Read one Java palette and map its local zero to the world origin.

    Returned labels omit the minecraft: namespace. The reader preserves
    property order, explicit air, and optional typed block-entity payloads.
    Structures with randomized alternative palettes are ambiguous for LVS.
    """
    origin = _xyz(origin)
    try:
        with (
            gzip.open(path, "rb") as compressed,
            io.BufferedReader(compressed, 128 * 1024) as stream,
        ):
            return _decode(stream, origin)
    except (gzip.BadGzipFile, EOFError, zlib.error, struct.error, UnicodeError) as exc:
        raise ValueError("Java structure: corrupt gzip or NBT data") from exc
