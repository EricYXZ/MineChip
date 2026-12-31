"""Burn a typed image into a routed board. Export Litematica and NBT before any optional world.

The burner uses no synthesis, placement, simulation, HDL or game engine.
Only --check launches a separate instrumented copy, after the archive has
passed readback. The optional monitor receives pin positions and times only.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import zipfile

from rededa import rv32_assembler, rv32_profile
from rededa.rv32_assembler import source_name
from rededa.pnr.program_rom import Shape
from . import direct_socket


def profile(target):
    """ISA constraints are explicit firmware policy, never a module-name lookup."""
    if target == "raw":
        return direct_socket
    return rv32_profile.load(target)


def contract(project):
    """The all-mask proof permits every word unless the socket narrows its ISA."""
    pins = read(Path(project) / "program-rom.json")
    target = pins.get("firmware_profile", "raw")
    profile(target)
    return target


def archive_name(top):
    if not isinstance(top, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", top):
        raise ValueError("invalid archive identity")
    return top + ".zip"


def read(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, payload):
    Path(path).write_bytes((json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode())


def require(ok, why):
    if not ok:
        raise ValueError(why)


def decode_word(word, i, *, target="rv32-store"):
    """Canonical source for a validated binary, with signed JAL displacements."""
    op = profile(target).kind(word, i)
    if target == "raw" and op is not None:
        return f".word 0x{word:08x}"
    rd, rs1, rs2 = (word >> 7) & 31, (word >> 15) & 31, (word >> 20) & 31
    if op == "addi":
        imm = (word >> 20) - ((word >> 31) << 12)
        return f"addi x{rd}, x{rs1}, {imm}"
    if op == "lw":
        return f"lw x{rd}, 0x{word >> 20:03x}(x0)"
    if op == "add":
        return f"add x{rd}, x{rs1}, x{rs2}"
    if op == "slli":
        return f"slli x{rd}, x{rs1}, {rs2}"
    if op == "sw":
        return f"sw x{rs2}, 0x{((word >> 25) << 5 | rd):03x}(x0)"
    if op == "jal":
        delta = (((word >> 21) & 1023) << 1) | ((word >> 20 & 1) << 11) | (word & 0xFF000)
        return f"jal x0, {delta - ((word >> 31) << 20)}"
    raise ValueError(f"unknown encoding at word {i}")


def load_image(source, *, target="rv32-store"):
    """Accept 1..64 explicit words. Unspecified slots become RV32I NOPs."""
    isa = profile(target)
    source = Path(source)
    require(
        source.is_file() and 0 < source.stat().st_size <= 1024**2, "expected a small firmware file"
    )
    suffix, raw = source.suffix.lower(), source.read_bytes()
    text = None
    if suffix in (".asm", ".s"):
        text = raw.decode("utf-8-sig")
        words = rv32_assembler.assemble(text).words
    elif suffix in (".mem", ".hex"):
        rows = raw.decode("utf-8-sig").splitlines()
        require(
            all(re.fullmatch("[0-9a-fA-F]{8}", row) for row in rows),
            "hex image needs one 8-digit machine word per line",
        )
        words = tuple(int(row, 16) for row in rows)
    elif suffix == ".bin":
        require(
            len(raw) % 4 == 0 and len(raw) <= 256, "binary image expects little-endian 32-bit words"
        )
        words = tuple(int.from_bytes(raw[i : i + 4], "little") for i in range(0, len(raw), 4))
    else:
        raise ValueError("use .S, .asm, .hex, .mem or little-endian .bin")
    count = len(words)
    require(1 <= count <= 64, "firmware must contain 1..64 words")
    words = isa.validate((*words, *([0x00000013] * (64 - count))))
    if text is None:
        text = "".join(decode_word(w, i, target=target) + "\n" for i, w in enumerate(words))
    elif count < 64:
        text = text.rstrip("\n\r") + "\n.pad 64, addi x0, x0, 0\n"
    image = rv32_assembler.assemble(text)
    require(image.words == words, "generated source does not reassemble to the input words")
    return image, text, count


@dataclass(frozen=True)
class MaskImage:
    shape: Shape
    words: tuple[int, ...]

    def hex(self):
        return self.shape.hex(self.words).decode("ascii")

    def binary(self):
        return self.shape.binary(self.words)


def socket_image(project, source):
    """Decode an image against the exact signed bus dimensions.

    A plain data ROM has no instruction encoding or padding semantics, so
    the caller must provide one complete image. High bits beyond the signed
    bus width are checked even in a partially populated final byte.
    """
    shape = Shape.pins(read(project / "program-rom.json"))
    target = contract(project)
    if shape.width == 32 and shape.depth == rv32_assembler.DEPTH:
        return load_image(source, target=target)
    require(target == "raw", "incompatible instruction set for this mask geometry")
    source = Path(source)
    require(source.is_file() and 0 < source.stat().st_size <= 4 * 1024**2, "invalid mask image")
    raw = source.read_bytes()
    if source.suffix.lower() in (".mem", ".hex"):
        rows = raw.decode("utf-8-sig").splitlines()
        require(all(len(row) == shape.digits and re.fullmatch("[a-fA-F0-9]+", row)
                    for row in rows), f"expected {shape.digits} hex digits per word")
        words = tuple(int(row, 16) for row in rows)
    elif source.suffix.lower() == ".bin":
        size = shape.word_bytes
        require(len(raw) == size * shape.depth, "wrong binary image byte count")
        words = tuple(int.from_bytes(raw[i:i + size], "little") for i in range(0, len(raw), size))
    else:
        raise ValueError("a data mask requires a complete .bin, .mem or .hex image")
    return MaskImage(shape, shape.validate(words)), None, len(words)


def archived_image(project, directory):
    firmware = directory / "firmware"
    source = firmware / source_name(firmware)
    if not source.is_file():
        source = firmware / "program.hex"
    return socket_image(project, source)[0]


def _opcodes(image, target):
    if isinstance(image, MaskImage):
        return {}
    return dict(Counter(profile(target).kind(w, i) for i, w in enumerate(image.words)))


def _mask_torches(pins, words):
    shape = Shape.pins(pins)
    first = shape.width // 4 * 4 if shape.strength else 0
    return sum((word >> first).bit_count() for word in words)


def hardware(project, *, world=True):
    """Only a closed, ROM-independent CPU is eligible. Fixed-image proofs are rejected."""
    from .play import check_release

    from rededa import closure

    if world:
        direct = (project / "firmware/socket/binding.json").is_file()
        signed = direct_socket.check_release(project) if direct else check_release(project)
        source_sha = signed["archive"]["sha256"] if signed.get("archive") else None
    else:
        signed = read(project / "closure.json")
        require(
            signed["status"] in ("LAYOUT_PROVED", "CLOSED")
            and signed["signoff_sha256"] == digest(project / "signoff.json"),
            "expected an intact physical signoff",
        )
        source_sha = None
    top = signed["top"]
    archive_name(top)
    require((project / "signoff.json").is_file(), "expected signed, socketed hardware")
    approval = read(project / "signoff.json")
    require(
        approval["top"] == top
        and approval["bindings"] == closure._bindings(project)
        and approval["formal"]["status"] == "PROVED",
        "stale hardware proof or modified project",
    )
    socket = (approval.get("program_rom") or {}).get("socket") or {}
    require(socket.get("status") == "PROVED", "expected a proved firmware socket")
    if socket.get("format") == "minechip/direct-socket-1":
        direct_socket.check_socket(project, approval)
    else:
        _check_phase_socket(project, approval, top)
    return dict(
        top=top,
        source_sha256=source_sha,
        layout_sha256=approval["bindings"]["layout.json"],
        cpu_sha256=socket["cpu_sha256"],
        route_sha256=approval["bindings"]["route.json"],
        socket_miter=socket["miter"],
        pin_map_sha256=approval["bindings"]["program-rom.json"],
    )


def _check_phase_socket(project, approval, top):
    from rededa.pnr import open_program

    rom = approval["program_rom"]
    socket = rom.get("socket", {})
    phase = approval.get("phase") or {}
    bus = phase.get("socket") or {}
    pins = read(project / "program-rom.json")
    address = bus.get("address", ())
    data = bus.get("data", ())
    state = read(project / "phase/state-map.json")
    projected = pins.get("address_q", ())
    shape = Shape(len(address), len(data))
    require(
        socket.get("status") == "PROVED"
        and socket.get("free_instruction_bits") == len(data) == len(set(data))
        and phase.get("top") == top
        and phase.get("status") == "PROVED"
        and socket["cpu_sha256"] == phase["projected_sha256"]
        and socket["checked_bits"] == phase["projected_q"] + phase["outputs"]
        and rom["all_masks_timing"]["contacts"] == shape.contacts
        and phase["inputs"] >= len(data)
        and "rom" not in phase
        and len(address) == len(set(address)) == len(set(projected)) == len(projected)
        and [state.get(name) for name in address] == projected == bus.get("projected_address")
        and data == pins.get("data_signals", list(open_program.DATA)),
        "missing independent instruction-port proof or full-mask timing",
    )


def _save(project, folder, report, image):
    """Write only the vanilla mask, then recover every machine word from disk."""
    from rededa import program_patch, program_readback

    archive = archive_name(report["top"])
    changed = program_patch.patch(
        project / archive, folder / archive, read(folder / "program-rom.json"), image.words
    )
    saved = program_readback.readback(folder, archive=folder / archive)
    require(
        saved["status"] == changed["status"] == "PASS"
        and saved["assembly"] == ("NOT_PROVIDED" if isinstance(image, MaskImage) else "PASS")
        and report["source_sha256"] == changed["source_sha256"]
        and saved["archive_sha256"] == changed["archive_sha256"]
        and saved["hex_sha256"] == changed["hex_sha256"] == report["program_sha256"]
        and saved["words"] == list(image.words)
        and report["changed_bits"] == changed["changed_bits"]
        and report["changed_words"] == changed["changed_words"]
        and report["mask_torches"] == changed["mask_torches"] == saved["mask_torches"],
        "burn readback mismatch",
    )
    write(folder / "changes.json", changed)
    write(folder / "readback.json", saved)
    return dict(
        report,
        status="BURNED",
        archive_sha256=saved["archive_sha256"],
        scheduled_tick_count=changed["scheduled_tick_count"],
    )


def burn(project, source, out, *, world=False):
    """Patch a copy, recover every bit and atomically publish the new directory."""
    from rededa import delivery

    project = Path(project).resolve()
    out = Path(out).absolute()
    require(not out.exists() and not out.is_symlink(), "choose a new burn directory")
    require(not out.resolve().is_relative_to(project), "keep burns outside the verified master")
    identity = hardware(project, world=world)
    top = identity["top"]
    target = contract(project)
    image, text, count = socket_image(project, source)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent, prefix=".minechip-flash-") as scratch:
        folder = Path(scratch) / "image"
        firmware = folder / "firmware"
        firmware.mkdir(parents=True)
        if text is not None:
            assembly = firmware / source_name(project / "firmware")
            assembly.write_bytes(text.encode("utf-8"))
            assembly.with_suffix(".lst").write_bytes(image.listing().encode("utf-8"))
        (firmware / "program.hex").write_bytes(image.hex().encode("ascii"))
        (firmware / "program.bin").write_bytes(image.binary())
        shutil.copyfile(project / "program-rom.json", folder / "program-rom.json")
        require(
            digest(folder / "program-rom.json") == identity["pin_map_sha256"], "modified ROM pins"
        )
        # Export from the unchanged geometry before optionally writing a map.
        files = delivery.export(project, dest=folder / "exports", words=image.words)
        program_sha = digest(firmware / "program.hex")
        require(
            files["top"] == top and files["ports"]["program_rom"]["program_sha256"] == program_sha,
            "projected mask differs from assembled input",
        )
        original = (project / "firmware" / "program.hex").read_text(encoding="ascii").splitlines()
        delta = [int(w, 16) ^ v for w, v in zip(original, image.words, strict=True)]
        count_bits = sum(u.bit_count() for u in delta)
        indices = [i for i, u in enumerate(delta) if u]
        report = dict(
            format="minechip/flash-1",
            status="EXPORTED",
            **identity,
            archive_sha256=None,
            program_sha256=program_sha,
            file=Path(source).name,
            supplied_words=count,
            nop_padding=len(image.words) - count,
            opcodes=_opcodes(image, target),
            mask_torches=_mask_torches(read(folder / "program-rom.json"), image.words),
            changed_bits=count_bits,
            changed_words=indices,
            scheduled_tick_count=0,
            game={"status": "NOT_RUN"},
        )
        if world:
            report = _save(project, folder, report, image)
        write(folder / "flash.json", report)
        folder.rename(out)
    return report


def verify_burn(project, out):
    """Before launch verify the immutable board and re-read the selected world."""
    from rededa import program_readback

    out, project = Path(out), Path(project)
    report = read(out / "flash.json")
    online = report["status"] != "EXPORTED"
    identity = hardware(project, world=online)
    if "layout_sha256" not in report:
        # Early receipts already bind this layout through the verified master ZIP.
        require(online and identity.get("source_sha256"), "missing portable layout identity")
        identity.pop("layout_sha256", None)
    require(
        all(report[k] == v for k, v in identity.items())
        and report["format"] == "minechip/flash-1"
        and digest(out / "program-rom.json") == identity["pin_map_sha256"]
        and report["status"] in ("EXPORTED", "BURNED", "VERIFIED"),
        "firmware belongs to another hardware build",
    )
    top = identity["top"]
    target = contract(project)
    assembly = out / "firmware" / source_name(out / "firmware")
    image = archived_image(project, out)
    require(
        image.binary() == (out / "firmware" / "program.bin").read_bytes()
        and image.hex().encode("ascii") == (out / "firmware" / "program.hex").read_bytes()
        and ((isinstance(image, MaskImage) and not assembly.exists() and not assembly.with_suffix(".lst").exists())
             or (not isinstance(image, MaskImage) and assembly.is_file()
                 and image.listing().encode("utf-8") == assembly.with_suffix(".lst").read_bytes()))
        and digest(out / "firmware" / "program.hex") == report["program_sha256"],
        "firmware differs from the assembled source",
    )
    before = (project / "firmware" / "program.hex").read_text(encoding="ascii").splitlines()
    delta = [int(w, 16) ^ v for w, v in zip(before, image.words, strict=True)]
    require(
        report["changed_words"] == [i for i, u in enumerate(delta) if u]
        and report["changed_bits"] == sum(u.bit_count() for u in delta)
        and report["mask_torches"] == _mask_torches(read(out / "program-rom.json"), image.words)
        and report["opcodes"] == _opcodes(image, target),
        "incorrect ROM change report",
    )
    if not online:
        from rededa import delivery

        proof = delivery.audit(project, out / "exports", words=image.words)
        require(
            proof["ports"]["program_rom"]["program_sha256"] == report["program_sha256"],
            "changed firmware projection",
        )
        return report
    archive = archive_name(top)
    saved = program_readback.readback(out, archive=out / archive)
    require(
        saved == read(out / "readback.json")
        and saved["assembly"] == ("NOT_PROVIDED" if isinstance(image, MaskImage) else "PASS")
        and saved["hex_sha256"] == report["program_sha256"]
        and saved["archive_sha256"] == report["archive_sha256"],
        "changed burn evidence",
    )
    require(list(image.words) == saved["words"], "firmware differs from the installed mask")
    # A different redstone circuit paired with a self-consistent editable
    # receipt must not pass a mask-only update check.
    from rededa import program_patch

    with TemporaryDirectory(prefix="minechip-recheck-") as root:
        rebuilt = program_patch.patch(
            project / archive, Path(root) / archive, read(out / "program-rom.json"), image.words
        )
        require(
            rebuilt == read(out / "changes.json")
            and rebuilt["archive_sha256"] == report["archive_sha256"],
            "the save contains changes outside the firmware patch",
        )
    if report["status"] == "VERIFIED":
        from . import flash_trial

        flash_trial.replay(project, out, report)
    return report


def add_world(project, out):
    """Upgrade an offline export without rerunning layout or rewriting the projections."""
    project, out = Path(project).resolve(), Path(out).resolve()
    require(not out.is_relative_to(project), "keep burns outside the verified master")
    report = verify_burn(project, out)
    if report["status"] != "EXPORTED":
        return report
    online = hardware(project, world=True)
    require(
        all(report[k] == v for k, v in online.items() if k != "source_sha256"),
        "published world belongs to different hardware",
    )
    targets = [archive_name(report["top"]), "changes.json", "readback.json"]
    require(
        not any((out / n).exists() or (out / n).is_symlink() for n in targets),
        "refusing to replace an existing burn file",
    )
    with TemporaryDirectory(dir=out, prefix=".minechip-world-") as scratch:
        folder = Path(scratch)
        (folder / "firmware").mkdir()
        source_file = Path("firmware") / source_name(out / "firmware")
        sources = [source_file, source_file.with_suffix(".lst")] if (out / source_file).is_file() else []
        for name in (
            *sources,
            "firmware/program.hex",
            "firmware/program.bin",
            "program-rom.json",
        ):
            shutil.copyfile(out / name, folder / name)
        image = archived_image(project, folder)
        ready = _save(project, folder, dict(report, **online), image)
        write(folder / "flash.json", ready)
        created = []
        try:
            for name in targets:
                with (out / name).open("xb") as sink:
                    created.append(out / name)
                    with (folder / name).open("rb") as source:
                        shutil.copyfileobj(source, sink)
            require(read(out / "flash.json") == report, "export changed while burning")
            (folder / "flash.json").replace(out / "flash.json")
        except BaseException:
            for file in created:
                file.unlink(missing_ok=True)
            raise
    return ready


def extract(path, dest, *, top):
    """The world must have the same safe member names as a MineChip release."""
    archive_name(top)
    with zipfile.ZipFile(path) as z:
        seen = set()
        for entry in z.infolist():
            name = entry.filename
            parts = name.split("/")
            require(
                len(parts) > 1
                and parts[0].startswith("MineChip-" + top)
                and "\\" not in name
                and ":" not in name
                and all(p and p not in (".", "..") and p == p.rstrip(". ") for p in parts)
                and name.casefold() not in seen
                and not entry.is_dir()
                and (entry.external_attr >> 28) != 10,
                "invalid firmware archive member",
            )
            seen.add(name.casefold())
        require(
            sum(e.file_size for e in z.infolist()) <= 256 * 1024**2,
            "unexpected firmware archive size",
        )
        z.extractall(dest)
    children = list(dest.iterdir())
    require(len(children) == 1 and (children[0] / "level.dat").is_file(), "missing world")
    return children[0]


def install(project, out):
    """Create a distinct playable save. Never edit an existing world or its files."""
    import nbtlib
    from rededa import runtime, program_readback

    report = verify_burn(project, out)
    require(report.get("archive_sha256"), "use --world when burning a playable save")
    tag = report["program_sha256"][:10]
    base = runtime.saves()
    top = report["top"]
    target = base / f"MineChip-{top}-{tag}"
    require(
        base.is_dir() and not target.exists() and not target.is_symlink(),
        f"save directory unavailable or already installed: {target}",
    )
    with TemporaryDirectory(prefix="minechip-burn-", dir=base.parent) as root:
        world = extract(Path(out) / archive_name(top), Path(root), top=top)
        level = nbtlib.load(world / "level.dat")
        label = Path(report["file"]).stem[:32]
        title = "ROM"
        level["Data"]["LevelName"] = nbtlib.String(f"MineChip  ·  {title}  |  {label}  ·  {tag}")
        level.save()
        require(
            program_readback.readback(out, archive=world)["hex_sha256"] == report["program_sha256"],
            "installed mask mismatch",
        )
        world.rename(target)
    return target


def main(argv=None):
    p = argparse.ArgumentParser(prog="minechip flash", description=__doc__)
    p.add_argument(
        "project",
        type=Path,
        help="signed socketed project at LAYOUT_PROVED or CLOSED (CLOSED for worlds)",
    )
    p.add_argument(
        "source", type=Path, nargs="?", help="RV32I .S, .asm, .hex or little-endian .bin"
    )
    p.add_argument(
        "--out",
        type=Path,
        required=True,
        help="new output folder or an existing burn when source omitted",
    )
    p.add_argument(
        "--world", action="store_true", help="also burn a playable copy of the qualified master ZIP"
    )
    p.add_argument(
        "--check",
        type=int,
        metavar="EDGES",
        help="run a clean isolated Java copy and verify 4..4096 edges",
    )
    p.add_argument("--install", action="store_true", help="install as a new named world")
    a = p.parse_args(argv)
    require(a.check is None or 4 <= a.check <= 4096, "choose 4..4096 board edges")
    world = a.world or a.install or a.check is not None
    if a.source:
        report = burn(a.project, a.source, a.out, world=world)
    elif world:
        report = add_world(a.project, a.out)
    else:
        report = verify_burn(a.project, a.out)
    print(f"{report['status']} | {report['supplied_words'] + report['nop_padding']} words | {report['changed_bits']} changed bits", flush=True)
    for item in read(a.out / "exports" / "implementation.json")["files"].values():
        print(a.out / "exports" / item["name"])
    if report.get("archive_sha256"):
        print(a.out / archive_name(report["top"]))
    if a.check is not None:
        from .flash_trial import check

        trial = check(a.project, a.out, a.check)
        print(
            f"PASS | Java 26.4 | {trial['edges']} edges | {trial['updates']} lamp updates",
            flush=True,
        )
    if a.install:
        print(f"Installed {install(a.project, a.out)}")
    return 0
