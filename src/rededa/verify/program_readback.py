"""Read a real saved Java Edition instruction tile without loading the game.

Only the Overworld ROM and a one-block halo are scanned. The project supplies
the pin coordinates and the images to compare *after* physical decoding.
No layout, annotated block list, simulation trace or saved Java code is used.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import struct
import zlib
from zipfile import BadZipFile, ZipFile

import nbtlib

from .. import anvil, program_rom


_LEVEL_LIMIT = 8 * 1024**2
_COMMAND_BLOCKS = {"command_block", "chain_command_block", "repeating_command_block"}


def _bytes(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"missing, redirected or excessive readback file {path.name}")
    return path.read_bytes()


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"duplicate program ROM field {k!r}")
        result[k] = v
    return result


def _pins(raw):
    meta = json.loads(raw, object_pairs_hook=_unique)
    names = ("x", "y", "address_z", "data_z")
    if (
        type(meta) is not dict
        or not all(k in meta for k in names)
        or meta.get("format", "minechip/program-rom-1") != "minechip/program-rom-1"
        or type(meta["address_z"]) is not list
        or type(meta["data_z"]) is not list
    ):
        raise ValueError("expected the four instruction ROM pin coordinates")
    pins = {k: meta[k] for k in names}
    address, data = program_rom._geometry(**pins, translated=True)
    shape = program_rom.Shape.pins(meta)
    x, y = pins["x"], pins["y"]
    if shape.strength:
        from ..pnr import hex_program, program_bus

        expected_size = [shape.span + 1, 7, data[-1] - address[0] + 1]
        if (
            type(meta["hex"]) is not dict
            or meta.get("direct") is not True or meta.get("socket") is not True
            or meta.get("size") != expected_size
            or meta.get("mask") != program_bus.mask_map(meta)
            or meta.get("mask_bits") != shape.contacts
            or len(data) < 4
            or any(b - a != 2 for a, b in zip(data, data[1:]))
        ):
            raise ValueError("invalid Hex geometry or program mask map")
        pins = meta
        size = pins["size"]
        low = x - size[0] + 1, y, address[0]
        high = x, y + size[1] - 1, address[0] + size[2] - 1
        points = set()
        try:
            for _, _, p in hex_program.contacts(pins):
                if len(p) != 3 or p in points or not all(
                    type(v) is int and a <= v <= b for v, a, b in zip(p, low, high, strict=True)
                ):
                    raise ValueError("aliased or off-tile Hex contact")
                points.add(p)
        except (TypeError, KeyError, IndexError, AttributeError) as exc:
            raise ValueError("malformed Hex program contact") from exc
    else:
        low, high = (x - shape.span, y, address[0]), (x, y + 6, data[-1])
    if meta.get("direct"):
        mask = meta.get("mask") or {}
        if (
            meta["direct"] is not True
            or meta.get("socket") is not True
            or type(mask) is not dict
            or mask.get("word_0_x") != x - 2
            or mask.get("word_step_x") != -2
            or mask.get("mask_y") != y + 5
            or mask.get("bit_z") != list(data)
            or mask.get("width") != shape.width or mask.get("depth") != shape.depth
            or mask.get("zero") != "air" or mask.get("one") != "redstone_torch"
            or mask.get("byte_order") != "little" or mask.get("word_bytes") != shape.word_bytes
            or mask.get("data_direction") != "west"
        ):
            raise ValueError("program mask map differs from the socket")
    for name, expected in (
        ("inputs", [[x, y, z] for z in address]),
        ("outputs", [[x - shape.span, y + 6, z] for z in data]),
    ):
        if name in meta and meta[name] != expected:
            raise ValueError(f"program ROM {name} and socket coordinates disagree")
    return pins, low, high


def _decode(blocks, pins):
    if "hex" in pins:
        from ..pnr import hex_program

        return hex_program.decode(blocks, pins)
    return program_rom.decode(blocks, **pins)


def _world(project, archive, meta=None):
    if archive is not None:
        return Path(archive)
    # Prefer the published ROM/closure identity. Legacy standalone pin maps
    # can omit it, in which case only an unambiguous local ZIP is acceptable.
    top = (meta or {}).get("top")
    for receipt in ("flash.json", "closure.json"):
        path = project / receipt
        if path.exists() or path.is_symlink():
            identity = json.loads(_bytes(path, 16 * 1024**2), object_pairs_hook=_unique)
            other = identity.get("top")
            if top is not None and top != other:
                raise ValueError("conflicting board identities for ROM readback")
            top = other
    if top is None:
        candidates = project.glob("*.zip")
    else:
        if not isinstance(top, str) or not re.fullmatch(r"[\w$-][\w$.-]*", top):
            raise ValueError("invalid board identity for ROM readback")
        candidates = [project / f"{prefix}{top}.zip" for prefix in ("", "MineChip-")]
    found = [path for path in candidates if path.is_file() and not path.is_symlink()]
    if len(found) != 1:
        raise ValueError("expected one instruction board ZIP, or specify archive explicitly")
    return found[0]


def _zip_level(path):
    """Inspect the same Overworld root as the region reader, without extracting."""
    with ZipFile(path) as archive:
        roots = set()
        members = {}
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = PurePosixPath(info.filename.replace("\\", "/"))
            if name.is_absolute() or ".." in name.parts or name in members:
                raise ValueError("ambiguous or unsafe world ZIP entry")
            members[name] = info
            if not anvil._REGION.fullmatch(name.name):
                continue
            parts = name.parent.parts
            if parts[-4:] == tuple(anvil._OVERWORLD.split("/")):
                roots.add(PurePosixPath(*parts[:-4]))
            elif (
                name.parent.name == "region"
                and "dimensions" not in parts
                and not any(p.startswith("DIM") for p in parts[:-1])
            ):
                roots.add(name.parent.parent)
        if len(roots) != 1:
            raise ValueError("expected one Overworld region root in the world ZIP")
        world = roots.pop()
        if any(name.is_relative_to(world / "datapacks") for name in members):
            raise ValueError("world ZIP contains files under datapacks")
        level = members.get(world / "level.dat")
        if level is None:
            return None
        if level.file_size > _LEVEL_LIMIT:
            raise ValueError("oversized level.dat")
        return archive.read(level)


def _dir_level(path):
    packs = path / "datapacks"
    if packs.is_symlink() or (
        packs.exists()
        and (not packs.is_dir() or any(p.is_symlink() or p.is_file() for p in packs.rglob("*")))
    ):
        raise ValueError("world contains files or links under datapacks")
    level = path / "level.dat"
    if not level.exists() and not level.is_symlink():
        return None
    return _bytes(level, _LEVEL_LIMIT)


def _enabled(level):
    if level is None:
        return None
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(level), mode="rb") as stream:
            raw = stream.read(_LEVEL_LIMIT + 1)
        if len(raw) > _LEVEL_LIMIT:
            raise ValueError("oversized level.dat")
        stream = io.BytesIO(raw)
        data = nbtlib.File.parse(stream)["Data"]
        if not isinstance(data, dict) or stream.read(1):
            raise ValueError("invalid level data")
        if "DataPacks" not in data:
            return None
        enabled = data["DataPacks"]["Enabled"]
        if not isinstance(enabled, nbtlib.List) or any(not isinstance(v, str) for v in enabled):
            raise ValueError("invalid enabled pack list")
        packs = [str(name) for name in enabled]
    except (
        OSError,
        EOFError,
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        struct.error,
        zlib.error,
    ) as exc:
        raise ValueError("invalid level.dat or data pack record") from exc
    if packs != ["vanilla"]:
        raise ValueError(f"unexpected enabled data packs: {packs!r}")
    return packs


def _compare(words, reference, source):
    if len(reference) != len(words):
        raise ValueError(f"{source} must contain exactly {len(words)} words")
    for index, (got, want) in enumerate(zip(words, reference, strict=True)):
        if got != want:
            raise ValueError(
                f"saved ROM word {index} is 0x{got:x}, "
                f"{source} expects 0x{want:x}"
            )


def _firmware(project):
    """The reusable CPU phase omits the image. Never mix two software records."""
    from ..synth.rv32_assembler import source_name

    available = []
    for tag in ("firmware", "phase"):
        folder = project / tag
        if folder.is_symlink():
            raise ValueError(f"redirected program {tag} directory")
        src, image = folder / source_name(folder), folder / "program.hex"
        if not any(p.exists() or p.is_symlink() for p in (src, image)):
            continue
        content = _bytes(image, 4 * 1024**2)
        text = _bytes(src, 1024**2) if src.exists() or src.is_symlink() else None
        available.append((tag, content, text, src.name))
    if not available:
        raise ValueError("missing firmware/program.hex or legacy phase/program.hex")
    if len(available) > 1 and available[0][1:3] != available[1][1:3]:
        raise ValueError("conflicting firmware and phase program files")
    return available[0]


def readback(project, *, archive=None, out=None):
    """Verify saved ROM bytes against firmware/ or legacy phase/ program material.

    An omitted output directory performs a read-only check. On request create
    a new directory, outside the save, only after all comparisons succeed.
    """
    project = Path(project)
    raw_pins = _bytes(project / "program-rom.json", 1024**2)
    pins, low, high = _pins(raw_pins)
    world = _world(project, archive, json.loads(raw_pins))
    target = None if out is None else Path(out)
    if target is not None and (
        target.exists()
        or target.is_symlink()
        or (world.is_dir() and target.resolve().is_relative_to(world.resolve()))
    ):
        raise ValueError("choose a new readback output directory outside the world")
    directory = world.is_dir()
    if not directory and not world.is_file():
        raise ValueError("expected a world directory or world ZIP")
    try:
        level = _dir_level(world) if directory else _zip_level(world)
        enabled = _enabled(level)
        blocks = anvil.read_blocks(world, low, high, margin=1)
    except BadZipFile as exc:
        raise ValueError("invalid saved-world ZIP") from exc
    for pos, state in blocks.items():
        if state.removeprefix("minecraft:").partition("[")[0] in _COMMAND_BLOCKS:
            raise ValueError(f"command block within the scanned ROM box at {pos}")
    words = _decode(blocks, pins)
    shape = program_rom.Shape.pins(pins)
    first = shape.width // 4 * 4 if shape.strength else 0
    hex_data = shape.hex(words)
    binary = shape.binary(words)
    tag, expected, text, src_name = _firmware(project)
    lines = expected.splitlines()
    if any(len(row) != shape.digits or not re.fullmatch(rb"[a-fA-F0-9]+", row) for row in lines):
        raise ValueError(f"{tag}/program.hex must use {shape.digits} hexadecimal digits per word")
    _compare(words, [int(row, 16) for row in lines], f"{tag}/program.hex")

    assembly_sha = None
    if text is not None:
        from ..synth.rv32_assembler import assemble

        assembled = assemble(text.decode("utf-8-sig"))
        _compare(words, assembled.words, f"{tag}/{src_name}")
        assembly_sha = hashlib.sha256(text).hexdigest()
    archive_sha = None
    if not directory:
        with world.open("rb") as fp:
            archive_sha = hashlib.file_digest(fp, "sha256").hexdigest()
    report = dict(
        format="minechip/program-readback-1",
        status="PASS",
        scope="Saved Overworld ROM mask and one-block halo only. No CPU execution checked.",
        archive_kind="directory" if directory else "zip",
        archive_sha256=archive_sha,
        pin_map_sha256=hashlib.sha256(raw_pins).hexdigest(),
        low=list(low),
        high=list(high),
        margin=1,
        scanned_nonair_blocks=len(blocks),
        command_blocks_in_scanned_box=0,
        world_datapack_files=0,
        enabled_datapacks=enabled,
        level_dat_checked=level is not None,
        word_count=shape.depth,
        width=shape.width,
        mask_torches=sum((w >> first).bit_count() for w in words),
        words=list(words),
        hex_sha256=hashlib.sha256(hex_data).hexdigest(),
        binary_sha256=hashlib.sha256(binary).hexdigest(),
        program_source=f"{tag}/program.hex",
        **{f"{tag}_hex_sha256": hashlib.sha256(expected).hexdigest()},
        assembly="PASS" if assembly_sha else "NOT_PROVIDED",
        assembly_sha256=assembly_sha,
    )
    if target is not None:
        target.mkdir(parents=True, exist_ok=False)
        (target / "program.hex").write_bytes(hex_data)
        (target / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--archive", type=Path, help="Java save directory or ZIP")
    parser.add_argument("--out", type=Path, help="new directory for program.hex and report.json")
    args = parser.parse_args(argv)
    try:
        result = readback(args.project, archive=args.archive, out=args.out)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
