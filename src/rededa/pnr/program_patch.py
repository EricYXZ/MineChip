"""Offline, mask-only reprogramming for a clean, stopped Java 26.4 board.

The source archive is read-only. No level settings, players, wiring, lamps,
CPU registers, entities, or command infrastructure are created or modified.
Only changed data torches, signed reference pairs, and their vanilla wake-up
ticks can differ. The caller is responsible for parking and qualifying the clock.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import tempfile
from zipfile import BadZipFile, ZipFile
import zlib

import nbtlib as nbt

from .. import anvil, program_readback, program_rom


_OFF = "redstone_torch[lit=false]"
_SECTOR = 4096
_VERSION = 5136


def _need(ok, why):
    if not ok:
        raise ValueError("program patch: " + why)


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _settled(blocks, pins, words, *, comparators=None):
    """Recover the live address and check every mismatch and data line."""
    x, y = pins["x"], pins["y"]
    address, data = pins["address_z"], pins["data_z"]
    shape = program_rom.Shape.pins(pins)
    first = (shape.width // 4) * 4 if shape.strength else 0

    def flag(a, h, z, field="powered"):
        _, props = anvil._parse(blocks[a, y + h, z])
        value = props.get(field)
        _need(value in ("true", "false"), f"missing {field} at {(a, y + h, z)}")
        return value == "true"

    selected = 0
    for bit, z in enumerate(address):
        lo, hi = flag(x - 1, 2, z), flag(x - 1, 2, z + 2)
        _need(lo != hi, f"unsettled address rails at bit {bit}")
        _need(
            flag(x, 1, z, "lit") == lo
            and flag(x, 0, z + 1, "lit") == lo
            and flag(x, 1, z + 2, "lit") == hi,
            f"unstable address driver at bit {bit}",
        )
        for lane, level in ((z, lo), (z + 2, hi)):
            # decode() proved each lane is continuous to its last consumer.
            for a in range(x - 3, x - 2 * len(words), -2):
                if (a, y + 2, lane) not in blocks:
                    break
                _need(flag(a, 2, lane) == level, f"unstable address track at bit {bit}")
        selected |= int(hi) << bit
    for z in data[first:]:
        _need(not flag(x - 1, 6, z), "powered zero source at start of data line")
    for row, word in enumerate(words):
        a = x - 2 * (row + 1)
        taps = {}
        for bit, z in enumerate(address):
            lane = z + 2 * ((row >> bit) & 1)
            mismatch = bool((row ^ selected) >> bit & 1)
            _need(flag(a, 3, lane, "lit") == mismatch, f"unstable decoder at row {row}, bit {bit}")
            taps[lane] = mismatch
        # Check partial ORs upstream of the mask as well. A latent wave on
        # an address or word line can otherwise invalidate the wake-up plan.
        mismatch = False
        end = data[-1] if first < shape.width else data[first - 4] + 4 * (row % 2)
        for z in range(min(taps), end, 2):
            mismatch |= taps.get(z, False)
            _need(flag(a, 4, z + 1) == mismatch, f"unstable word line at row {row}")
        for bit, z in enumerate(data[first:], first):
            if word >> bit & 1:
                _need(
                    flag(a, 5, z, "lit") == (row == selected),
                    f"unstable mask torch at row {row}, bit {bit}",
                )
            # A westbound bit line is powered only after passing its selected
            # lit torch. This also checks the repeater scheduled on removal.
            expected = row >= selected and bool(words[selected] >> bit & 1)
            _need(flag(a - 1, 6, z) == expected, f"unstable data line at row {row}, bit {bit}")
    if shape.strength:
        from ..verify import hybrid_rom

        model = hybrid_rom.inspect(pins, blocks)
        values = model.levels({
            cell.select: int(row == selected)
            for lane in model.channels for row, cell in enumerate(lane.rows)
        })
        for q, value in values.items():
            kind, props = anvil._parse(blocks[q])
            if kind == "comparator":
                _need(comparators is not None and comparators.get(q) == value,
                      f"stale comparator strength at {q}")
            if kind in ("redstone_torch", "redstone_wall_torch", "comparator", "repeater"):
                field = "lit" if kind.endswith("torch") else "powered"
                _need(props.get(field) == str(bool(value)).lower(), f"unstable Hex device at {q}")
        for bit, z in enumerate(data[first:], first):
            expected = bool(words[selected] >> bit & 1)
            for u in range(2 * shape.depth + 1, shape.span, 2):
                _need(flag(x-u, 6, z) == expected, f"unstable binary tail at bit {bit}")
    return selected


def _hex_changes(pins, before, after, selected, blocks):
    """Wake only the actual comparators reading edited reference blocks.

    Unselected rows also need to update their stored reference voltage.
    No block entity output or intermediate data signal is patched directly.
    """
    from . import hex_program
    from ..verify import hybrid_rom

    receivers = {}
    for channel in hybrid_rom.inspect(pins, blocks).channels:
        for cell in channel.rows:
            receivers[cell.hi] = ("hi", cell.ref)
            receivers[cell.lo] = ("lo", cell.sense)
    edits, ticks = [], []
    for (row, bit, p), (old_point, old), (new_point, new) in zip(
        hex_program.contacts(pins), hex_program.edits(pins, before),
        hex_program.edits(pins, after), strict=True,
    ):
        _need(p == old_point == new_point, "changed reference coordinates")
        if old == new:
            continue
        if p in receivers:
            role, target = receivers[p]
            device, priority = "minecraft:comparator", 0
        else:
            role = "binary"
            if new == "redstone_torch":
                target, device, priority = p, "minecraft:redstone_torch", 0
            else:
                target = p[0] - 1, p[1] + 1, p[2]
                device, priority = "minecraft:repeater", -2
        edits.append(dict(row=row, bit=bit, position=list(p), role=role, before=old, after=new))
        if role != "binary" or row == selected:
            # Let a simultaneously changed lower reference arrive at the
            # subtractor before it reads both new inputs.
            delay = 4 if role == "hi" else 2
            ticks.append(dict(i=device, x=target[0], y=target[1], z=target[2], t=delay, p=priority))
    return edits, ticks


def _replacement(edit):
    value = edit["after"]
    if type(value) is int:
        return _OFF if value else "air"
    return _OFF if value == "redstone_torch" else value


def _changes(pins, before, after, selected):
    edits, ticks = [], []
    x, y = pins["x"], pins["y"]
    for row, (old, new) in enumerate(zip(before, after, strict=True)):
        for bit, z in enumerate(pins["data_z"]):
            if not (old ^ new) >> bit & 1:
                continue
            pos = x - 2 * (row + 1), y + 5, z
            add = (new >> bit) & 1
            edits.append(dict(row=row, bit=bit, position=list(pos), before=1 - add, after=add))
            if row != selected:
                # Unselected word lines hold all the added torches off.
                # A tick on an unpowered diode can generate an unwanted
                # pulse in vanilla DiodeBlock.tick, even with no input.
                continue
            if add:
                target, device, priority = pos, "minecraft:redstone_torch", 0
            else:
                target, device, priority = (pos[0] - 1, y + 6, z), "minecraft:repeater", -2
            ticks.append(dict(i=device, x=target[0], y=target[1], z=target[2], t=2, p=priority))
    return edits, ticks


def _plan(edits, ticks):
    """The first repeater west of a torch can lie in the adjacent chunk."""
    regions = defaultdict(dict)

    def chunk(x, z):
        key = x // 16, z // 16
        name = f"r.{x // 512}.{z // 512}.mca"
        return regions[name].setdefault(key, ({}, []))

    for edit in edits:
        x, y, z = edit["position"]
        chunk(x, z)[0][x, y, z] = _replacement(edit)
    for tick in ticks:
        chunk(tick["x"], tick["z"])[1].append(tick)
    return dict(regions)


def _bytes(root):
    stream = io.BytesIO()
    root.write(stream)
    return stream.getvalue()


def _section(root, sy):
    found = [s for s in root["sections"] if int(s["Y"]) == sy]
    _need(len(found) == 1 and "block_states" in found[0], "missing or duplicate mask section")
    return found[0]["block_states"]


def _slot(pos):
    x, y, z = pos
    return ((y & 15) << 8) | ((z & 15) << 4) | (x & 15)


def _palette_state(new):
    if new == "air":
        return nbt.Compound({"": nbt.String("minecraft:air")})
    if new == "redstone_block":
        return nbt.Compound({"": nbt.String("minecraft:redstone_block")})
    if match := re.fullmatch(r"composter\[level=([0-68])\]", new):
        return nbt.Compound(
            id=nbt.String("minecraft:composter"),
            properties=nbt.Compound(level=nbt.String(match[1])),
        )
    _need(new == _OFF, "invalid replacement block")
    return nbt.Compound(
        id=nbt.String("minecraft:redstone_torch"),
        properties=nbt.Compound(lit=nbt.String("false")),
    )


def _change_mask(root, edits):
    # A binary tail and a reference pair can straddle a section boundary.
    for sy in sorted({p[1] // 16 for p in edits}):
        _change_section(root, sy, {p: v for p, v in edits.items() if p[1] // 16 == sy})


def _change_section(root, sy, edits):
    states = _section(root, sy)
    palette, decoded = anvil._decode(states)
    _need(palette is not None, "empty mask section")
    values = decoded.reshape(-1).tolist()
    for pos, new in edits.items():
        _need(pos[1] // 16 == sy, "unexpected second mask layer")
        i = _slot(pos)
        old = palette[values[i]].partition("[")[0]
        if new in ("air", _OFF):
            _need(old in anvil._AIR if new == _OFF else old == "redstone_torch",
                  f"non-mask mutation at {pos}")
        else:
            _need(old in ("composter", "redstone_block")
                  and (new == "redstone_block" or re.fullmatch(r"composter\[level=[0-68]\]", new)),
                  f"non-reference mutation at {pos}")
        if new not in palette:
            _need(len(palette) < 4096, "full chunk palette")
            entries = states["palette"]
            if entries.subtype is nbt.String:
                entries = nbt.List[nbt.Compound]([nbt.Compound({"": s}) for s in entries])
                states["palette"] = entries
            entries.append(_palette_state(new))
            palette.append(new)
        values[i] = palette.index(new)
    # Java section storage never splits a palette index across two longs.
    # Repack if adding an unlit torch crosses a palette width boundary.
    width = max(4, (len(palette) - 1).bit_length())
    per = 64 // width
    packed = [0] * ((len(values) + per - 1) // per)
    for i, index in enumerate(values):
        packed[i // per] |= index << (width * (i % per))
    states["data"] = nbt.LongArray([v if v < (1 << 63) else v - (1 << 64) for v in packed])


def _append_ticks(root, ticks):
    if not ticks:
        return
    prior = root.get("block_ticks", ())
    items = nbt.List[nbt.Compound](list(prior))
    positions = {(int(t["x"]), int(t["y"]), int(t["z"])) for t in prior}
    for tick in ticks:
        pos = (tick["x"], tick["y"], tick["z"])
        _need(pos not in positions, "a wake-up tick overlaps an existing pending tick")
        positions.add(pos)
        items.append(
            nbt.Compound({k: nbt.String(v) if k == "i" else nbt.Int(v) for k, v in tick.items()})
        )
    root["block_ticks"] = items


def _chunk(stream, header, key):
    def external(name):
        raise ValueError(f"program patch: external changed chunk is unsupported ({name})")

    root = anvil._chunk(stream, header, *key, external)
    _need(int(root["DataVersion"]) == _VERSION, "expected a Java 26.4 chunk")
    return root


def _offset(key):
    return 4 * ((key[0] & 31) + 32 * (key[1] & 31))


def _sectors(body, i):
    first = int.from_bytes(body[i : i + 3], "big")
    count = body[i + 3]
    _need(
        first >= 2 and count and (first + count) * _SECTOR <= len(body), "invalid region allocation"
    )
    return first, count


def _patch_region(original, chunks):
    """Keep every unrelated sector and the timestamp table byte-for-byte."""
    _need(len(original) >= 8192 and len(original) % _SECTOR == 0, "incomplete region")
    result = bytearray(original)
    used = set()
    for i in range(0, 4096, 4):
        if original[i : i + 4] == b"\0\0\0\0":
            continue
        first, count = _sectors(original, i)
        slots = range(first, first + count)
        _need(used.isdisjoint(slots), "overlapping chunk sectors")
        used.update(slots)
    stream = io.BytesIO(original)
    for key, (edits, ticks) in sorted(chunks.items()):
        entry = _offset(key)
        first, count = _sectors(original, entry)
        root = _chunk(stream, original[:8192], key)
        _change_mask(root, edits)
        _append_ticks(root, ticks)
        raw = _bytes(root)
        codec = original[first * _SECTOR + 4]
        if codec == 1:
            data = gzip.compress(raw, mtime=0)
        elif codec == 3:
            data = raw
        else:
            codec, data = 2, zlib.compress(raw)
        packet = struct.pack(">IB", len(data) + 1, codec) + data
        needed = (len(packet) + _SECTOR - 1) // _SECTOR
        _need(needed < 256, "edited chunk requires external storage")
        if needed > count:
            result[first * _SECTOR : (first + count) * _SECTOR] = b"\0" * (count * _SECTOR)
            first, count = len(result) // _SECTOR, needed
            _need(first < 1 << 24, "region address overflow")
            result[entry : entry + 4] = struct.pack(">I", (first << 8) | count)
        result[first * _SECTOR : (first + count) * _SECTOR] = packet.ljust(count * _SECTOR, b"\0")
    return result


def _verify_region(original, patched, chunks):
    """Independently re-read each affected chunk and compare all 4096 cells."""
    before, after = io.BytesIO(original), io.BytesIO(patched)
    changed = {_offset(key) for key in chunks}
    _need(original[4096:8192] == patched[4096:8192], "changed chunk timestamps")
    for i in range(0, 4096, 4):
        if i in changed:
            continue
        _need(original[i : i + 4] == patched[i : i + 4], "unrelated chunk relocated")
        if original[i + 3]:
            first, count = _sectors(original, i)
            region = slice(first * _SECTOR, (first + count) * _SECTOR)
            _need(original[region] == patched[region], "unrelated chunk payload changed")
    for key, (edits, ticks) in chunks.items():
        ref = _chunk(before, original[:8192], key)
        got = _chunk(after, patched[:8192], key)
        for sy in sorted({p[1] // 16 for p in edits}):
            a, b = _section(ref, sy), _section(got, sy)
            labels, old = anvil._decode(a)
            names, new = anvil._decode(b)
            expected = [labels[i] for i in old.reshape(-1).tolist()]
            for pos, value in edits.items():
                if pos[1] // 16 == sy:
                    expected[_slot(pos)] = value
            _need(
                expected == [names[i] for i in new.reshape(-1).tolist()],
                f"unexpected edited section contents in chunk {key}",
            )
            # Normalize the two permitted palette fields only. Unknown
            # fields, sky light, block light and all other tags must survive.
            b["palette"], b["data"] = a["palette"], a["data"]
        _append_ticks(ref, ticks)
        _need(_bytes(ref) == _bytes(got), f"unrelated NBT changed in chunk {key}")


def _catalog(archive, plan, world_name):
    level = [PurePosixPath(n) for n in archive.namelist() if PurePosixPath(n).name == "level.dat"]
    _need(len(level) == 1, "expected one level.dat")
    root = level[0].parent
    destination = root
    if world_name is not None:
        _need(
            isinstance(world_name, str)
            and re.fullmatch(r"[\w .·-]{1,100}", world_name)
            and world_name.strip(". ") == world_name,
            "invalid world directory alias",
        )
        destination = PurePosixPath(world_name)
    seen, touched, entries = set(), set(), []
    for info in archive.infolist():
        path = PurePosixPath(info.filename)
        _need(
            not path.is_absolute()
            and path.is_relative_to(root)
            and "\\" not in info.filename
            and ":" not in info.filename
            and ".." not in path.parts
            and path not in seen
            and not stat.S_ISLNK(info.external_attr >> 16)
            and not (info.flag_bits & 1),
            "invalid or duplicate world ZIP path",
        )
        seen.add(path)
        rel = path.relative_to(root)
        if rel.parts and not info.is_dir():
            _need(
                rel.parts[0].lower() not in ("players", "playerdata", "session.lock", "datapacks"),
                "expected a clean world without player files, world locks or packs",
            )
        target = str(destination / rel) + ("/" if info.is_dir() else "")
        region = None
        if str(rel.parent) in (anvil._OVERWORLD, "region") and rel.name in plan:
            _need(
                rel.name not in touched and info.file_size <= 256 * 1024**2,
                "duplicate or oversized region",
            )
            touched.add(rel.name)
            region = plan[rel.name]
        entries.append((info, target, region))
    _need(touched == plan.keys(), "missing edited Overworld region")
    return entries


def _rewrite(src, dst, plan, world_name):
    with ZipFile(src) as source:
        entries = _catalog(source, plan, world_name)
        with ZipFile(dst, "x") as dest:
            dest.comment = source.comment
            for item, name, chunks in entries:
                header = copy(item)
                header.filename = header.orig_filename = name
                if chunks is not None:
                    payload = _patch_region(source.read(item), chunks)
                    dest.writestr(header, payload)
                    del payload
                else:
                    with source.open(item) as original, dest.open(header, "w") as clone:
                        shutil.copyfileobj(original, clone, length=128 * 1024)
        with ZipFile(dst) as saved:
            _need(saved.namelist() == [name for _, name, _ in entries], "archive member mismatch")
            for item, name, chunks in entries:
                if chunks is not None:
                    _verify_region(source.read(item), saved.read(name), chunks)
                else:
                    with source.open(item) as a, saved.open(name) as b:
                        _need(
                            hashlib.file_digest(a, "sha256").digest()
                            == hashlib.file_digest(b, "sha256").digest(),
                            f"unrelated archive member changed: {item.filename}",
                        )
    return len(entries) - len(plan)


def _publish(temporary, dest):
    """Expose the verified file without replacing any existing path."""
    try:
        os.link(temporary, dest)
    except FileExistsError:
        raise
    except OSError:
        # A filesystem without hard links still has exclusive-create mode.
        with temporary.open("rb") as src, dest.open("xb") as dst:
            shutil.copyfileobj(src, dst, length=128 * 1024)


def patch(source_zip, dest_zip, pins, words, *, world_name=None):
    """Burn a mask image into a new ZIP and return the offline evidence.

    pins is the parsed program-rom.json of the original board. The optional
    world_name changes only the ZIP's top directory. The only edits are mask
    contacts and vanilla ticks for their directly affected receivers.
    """
    src, dest = Path(source_zip), Path(dest_zip)
    _need(src.is_file() and not src.is_symlink(), "expected an original clean world ZIP")
    _need(not dest.exists() and not dest.is_symlink(), "destination ZIP must be new")
    _need(isinstance(pins, dict), "expected a program ROM pin manifest")
    geo, low, high = program_readback._pins(json.dumps(pins).encode())
    shape = program_rom.Shape.pins(geo)
    image = shape.validate(words)
    source_sha = _sha(src)
    try:
        level = program_readback._zip_level(src)
        packs = program_readback._enabled(level)
        _need(packs == ["vanilla"], "expected vanilla level data")
        config = nbt.File.parse(io.BytesIO(gzip.decompress(level)))["Data"]
        _need(not {"Player", "singleplayer_uuid"} & config.keys(), "world has player data")
        original = anvil._scan(src, low, high, 1)
    except BadZipFile as exc:
        raise ValueError("program patch: invalid source ZIP") from exc
    _need(set(original.versions) == {_VERSION}, "unsupported world version (requires Java 26.4)")
    _need(
        not any(
            all(a <= v <= b for a, v, b in zip(low, p, high, strict=True))
            for p, _, _ in original.ticks
        ),
        "pending updates in the parked ROM",
    )
    _need(
        not any(
            anvil._parse(s)[0] in program_readback._COMMAND_BLOCKS for s in original.blocks.values()
        ),
        "command block in ROM box or halo",
    )
    before = program_readback._decode(original.blocks, geo)
    selected = _settled(original.blocks, geo, before, comparators=original.comparators)
    if shape.strength:
        edits, ticks = _hex_changes(geo, before, image, selected, original.blocks)
    else:
        edits, ticks = _changes(geo, before, image, selected)
    plan = _plan(edits, ticks)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".mask-") as tmp:
        candidate = Path(tmp) / "verified.zip"
        untouched = _rewrite(src, candidate, plan, world_name)
        after = anvil._scan(candidate, low, high, 1)
        _need(
            program_readback._decode(after.blocks, geo) == image,
            "readback differs from requested program",
        )
        expected = dict(original.blocks)
        for edit in edits:
            pos = tuple(edit["position"])
            replacement = _replacement(edit)
            if replacement != "air":
                expected[pos] = replacement
            else:
                del expected[pos]
        _need(expected == after.blocks, "unexpected block delta in the ROM or its halo")
        _need(after.comparators == original.comparators, "direct comparator state mutation")
        wake = [((v["x"], v["y"], v["z"]), v["i"], v["t"]) for v in ticks]
        _need(Counter(after.ticks) == Counter([*original.ticks, *wake]), "unexpected wake-up ticks")
        _need(_sha(src) == source_sha, "source world was modified during verification")
        archive_sha = _sha(candidate)
        _publish(candidate, dest)
    first = shape.width // 4 * 4 if shape.strength else 0
    added = sum((b & ~a).bit_count() for a, b in zip(before, image, strict=True))
    removed = sum((a & ~b).bit_count() for a, b in zip(before, image, strict=True))
    return dict(
        format="minechip/program-patch-1",
        status="PASS",
        runtime="NOT_RUN",
        scope="Offline Java 26.4 mask edit. Wait for vanilla propagation before starting the clock.",
        source_sha256=source_sha,
        archive_sha256=archive_sha,
        before_hex_sha256=hashlib.sha256(shape.hex(before)).hexdigest(),
        hex_sha256=hashlib.sha256(shape.hex(image)).hexdigest(),
        binary_sha256=hashlib.sha256(shape.binary(image)).hexdigest(),
        selected_address=selected,
        changed_words=sorted({item["row"] for item in edits}),
        changed_bits=added + removed,
        changes=edits,
        added=added,
        removed=removed,
        scheduled_ticks=ticks,
        scheduled_tick_count=len(ticks),
        mask_torches=sum((w >> first).bit_count() for w in image),
        before_mask_torches=sum((w >> first).bit_count() for w in before),
        **(dict(changed_contacts=len(edits), first_binary_bit=first) if shape.strength else {}),
        changed_regions=len(plan),
        changed_chunks=sum(map(len, plan.values())),
        preserved_members=untouched,
        enabled_datapacks=packs,
        data_version=_VERSION,
        level_dat_sha256=hashlib.sha256(level).hexdigest(),
        command_blocks_in_scanned_box=0,
    )
