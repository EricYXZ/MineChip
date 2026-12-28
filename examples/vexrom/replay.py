"""Instruction-ROM evidence and the ROM-first entry point for the Vex viewer."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling.replay import _manifest
from examples.vexriscv.observe import require
from examples.vexrom import assembler, source
from rededa import program_rom

TOP = source.TOP


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def describe(original, assembled):
    return dict(
        words=[f"{word:08x}" for word in assembled.words],
        lines=assembled.lines,
        source=original,
        hexSHA256=hashlib.sha256(assembled.hex().encode("ascii")).hexdigest(),
        binSHA256=hashlib.sha256(assembled.binary()).hexdigest(),
        ones=sum(word.bit_count() for word in assembled.words),
    )


def image():
    original = assembler.SOURCE.read_text(encoding="utf-8-sig")
    assembled = assembler.assemble(original)
    require(assembled.words == source.words(), "assembler and selected ROM differ")
    return describe(original, assembled)


def check_binding(folder, binding, mapping):
    rom = binding["rom"]
    program = folder / "program.hex"
    require(
        rom["words"] == list(source.words())
        and rom["address"] == list(source.ADDRESS_Q)
        and rom["projected_address"] == [mapping.get(k) for k in source.ADDRESS_Q]
        and None not in rom["projected_address"]
        and rom["data"] == [f"rom_data[{i}]" for i in range(32)]
        and rom["open_sources"]
        == [dict(name=f.name, sha256=_sha(f)) for f in source.open_sources()]
        and _sha(folder / "core.sv") == rom["core_sha256"]
        and program.read_bytes() == source.HEX.read_bytes()
        and rom["program_sha256"] == _sha(program),
        "the projected ROM address, data, or assembled program was changed",
    )
    if (folder / "well.S").exists() or (folder / "well.lst").exists():
        recorded_source = (folder / "well.S").read_text(encoding="utf-8-sig")
        assembled = assembler.assemble(recorded_source)
        require(
            recorded_source == assembler.SOURCE.read_text(encoding="utf-8-sig")
            and assembled.listing().encode("utf8") == (folder / "well.lst").read_bytes(),
            "stored assembly or listing differs",
        )


def _members(stream):
    """Stream top-level array items; never materialize the full physical layout."""
    decoder = json.JSONDecoder()
    text = ""
    pos = 0

    def refill():
        nonlocal text, pos
        block = stream.read(128 * 1024)
        if not block:
            return False
        text = text[pos:] + block
        pos = 0
        return True

    def peek():
        nonlocal pos
        while True:
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos < len(text):
                return text[pos]
            if not refill():
                return ""

    def take(char):
        nonlocal pos
        require(peek() == char, "malformed physical layout")
        pos += 1

    def value():
        nonlocal pos
        peek()
        while True:
            try:
                item, end = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                require(len(text) - pos < 16 * 1024 * 1024 and refill(), "incomplete layout member")
                continue
            if end == len(text) and refill():
                continue
            pos = end
            return item

    names = set()
    take("{")
    while peek() != "}":
        if names:
            take(",")
        key = value()
        require(type(key) is str and key not in names, "duplicate layout key")
        names.add(key)
        take(":")
        if peek() == "[":
            take("[")
            if peek() != "]":
                while True:
                    yield key, value()
                    if peek() == "]":
                        break
                    take(",")
            take("]")
        else:
            yield key, value()
    take("}")
    require(not peek(), "trailing layout data")


def decode_layout(layout, meta, mapping):
    """Reconstruct the 2,048 sites from actual blocks, never from SVGs or photos."""
    require(meta.get("format") == "minechip/program-rom-1", "wrong program ROM format")
    x, y, az, dz = [meta[k] for k in ("x", "y", "address_z", "data_z")]
    require(
        type(x) is type(y) is int
        and len(az) == 6
        and len(dz) == 32
        and all(type(v) is int for v in [*az, *dz])
        and meta["address_q"] == [mapping[k] for k in source.ADDRESS_Q]
        and meta["inputs"] == [[x, y, z] for z in az]
        and meta["outputs"] == [[x - 130, y + 6, z] for z in dz]
        and meta["address_probes"] == [[x + 1, y, z] for z in az]
        and meta["data_probes"] == [[x - 129, y + 6, z] for z in dz]
        and meta["mask_bits"] == 2048
        and meta["size"] == [131, 7, dz[-1] - az[0] + 1],
        "physical program inputs, output tracks, or PC bits differ",
    )
    for name, count in (("address_probes", 6), ("data_probes", 32)):
        pads = meta[name]
        require(
            len(pads) == count
            and all(len(p) == 3 and all(type(c) is int for c in p) for p in pads)
            and len(set(map(tuple, pads))) == count,
            "wrong physical program probes",
        )
    blocks = {}
    matched = False
    with layout.open(encoding="utf-8-sig") as stream:
        for key, value in _members(stream):
            if key == "program_rom":
                require(value == meta, "layout program ROM differs from its coordinates")
                matched = True
            if key != "blocks":
                continue
            a, b, c, material = value[:4]
            if x - 131 <= a <= x + 1 and y - 1 <= b <= y + 7 and az[0] - 1 <= c <= dz[-1] + 1:
                require((a, b, c) not in blocks, "duplicate physical ROM coordinate")
                blocks[a, b, c] = material
    require(matched, "layout has no physical ROM")
    actual = program_rom.decode(blocks, x=x, y=y, address_z=az, data_z=dz)
    require(tuple(actual) == source.words(), "physical torches differ from assembled words")
    return dict(
        x=x,
        y=y,
        addressZ=az,
        dataZ=dz,
        addressQ=meta["address_q"],
        addressProbes=meta["address_probes"],
        dataProbes=meta["data_probes"],
        words=[f"{word:08x}" for word in actual],
        torches=sum(w.bit_count() for w in actual),
    )


def physical(project, signoff, mapping):
    layout = project / "layout.json"
    record = project / "program-rom.json"
    require(_sha(layout) == signoff["bindings"]["layout.json"], "layout differs from signed world")
    if record.name in signoff["bindings"]:
        require(_sha(record) == signoff["bindings"][record.name], "program ROM record hash differs")
    mask = decode_layout(layout, _manifest(record), mapping)
    if "program_rom" in signoff:
        proof = signoff["program_rom"]
        require(
            proof["status"] == "PASS"
            and proof["depth"] == 64
            and proof["width"] == 32
            and proof["program_sha256"] == _sha(source.HEX)
            and proof["read_bits"] == 2048
            and proof["address_pins"] == 6
            and proof["data_pins"] == 32
            and proof["mask_torches"] == mask["torches"],
            "signed ROM readback differs",
        )
    return mask


def bus(summary, rows, program=None):
    """Post-edge Q selects the ROM output which can be captured at the next rise."""
    ids = [summary["q_order"].index(k) for k in source.ADDRESS_Q]
    post = [sum(int(row["q_after"][index]) << i for i, index in enumerate(ids)) for row in rows]
    reads = summary["rom_reads"]
    program = source.words() if program is None else program
    require(len(reads) == len(summary["fetches"]), "missing accepted instruction reads")
    for item, event in zip(reads, summary["fetches"], strict=True):
        edge = item["edge"]
        addr = post[edge - 1] if edge else 0
        require(
            addr == item["address"] == ((event["pc"] >> 2) & 63)
            and item["pc"] == event["pc"]
            and edge == event["edge"]
            and item["instruction"] == event["word"]
            and item["raw"] == f"{program[addr]:08x}",
            "ROM read and the actual CPU fetch differ",
        )
    return dict(reads=reads, post=post)


def observed(project, names, physical, run, *, count=94):
    """Bind every physical ROM data line to the stable Q and the same Java tick."""
    path = project / "rom-reads.csv"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        require(
            reader.fieldnames == ["edge", "sample_gt", "address", "word"], "wrong ROM read columns"
        )
        sampled = list(reader)
    with (project / "run-trace.csv").open(encoding="utf-8-sig", newline="") as stream:
        clock = list(csv.DictReader(stream))
    require(
        len(sampled) == len(clock) == len(run["rom"]["post"]) == count,
        "missing physical ROM samples",
    )
    q_indices = [names.index(k) for k in physical["addressQ"]]
    records = []
    for edge, (state, row) in enumerate(zip(clock, sampled, strict=True)):
        q = state["observed_q"]
        address = sum(int(q[k]) << i for i, k in enumerate(q_indices))
        require(
            None not in row
            and row["edge"] == state["edge"] == str(edge)
            and row["sample_gt"] == state["sample_gt"]
            and state["status"] == "PASS"
            and row["address"] == str(address)
            and address == run["rom"]["post"][edge]
            and re.fullmatch("[0-9a-f]{8}", row["word"])
            and row["word"] == physical["words"][address],
            f"physical ROM sample differs at edge {edge + 1}",
        )
        records.append([address, row["word"], int(row["sample_gt"])])
    for read in run["rom"]["reads"]:
        i = read["edge"] - 1
        require(
            i >= 0 and records[i][:2] == [read["address"], read["raw"]],
            "no matching preceding physical ROM sample for accepted fetch",
        )
    run["rom"]["observed"] = records
    return dict(
        status="PASS",
        samples=len(records),
        fetches=len(run["rom"]["reads"]),
        sha256=_sha(path),
        addresses=sorted({row[0] for row in records}),
        program_sha256=hashlib.sha256(
            ("".join(w + "\n" for w in physical["words"])).encode("ascii")
        ).hexdigest(),
    )


def replacement(project, folder, ctx):
    """Bind an independently read-back mask to the immutable socket and factory zip."""
    from . import socket

    manifest = _manifest(folder / "flash.json")
    saved = _manifest(folder / "readback.json")
    edits = _manifest(folder / "changes.json")
    sealed = _manifest(project / "signoff.json")
    master = ctx["closure"]
    fw = folder / "firmware"
    raw = (fw / "well.S").read_bytes()
    text = raw.decode("utf-8-sig")
    program = assembler.assemble(text)
    socket.validate(program.words)
    info = describe(text, program)
    pins = _sha(project / "program-rom.json")
    zipname = socket.TOP + ".zip"
    require(
        master["status"] == "CLOSED"
        and manifest["top"] == socket.TOP
        and manifest["format"] == "minechip/flash-1"
        and manifest["status"] in ("BURNED", "VERIFIED")
        and manifest["source_sha256"] == master["archive_sha256"] == _sha(project / zipname)
        and manifest["archive_sha256"] == saved["archive_sha256"] == _sha(folder / zipname)
        and manifest["cpu_sha256"] == ctx["board"]["projected"]["cpuSHA256"]
        and manifest["route_sha256"]
        == sealed["bindings"]["route.json"]
        == _sha(project / "route.json")
        and manifest["socket_miter"] == sealed["program_rom"]["socket"]["miter"]
        and manifest["pin_map_sha256"]
        == saved["pin_map_sha256"]
        == pins
        == _sha(folder / "program-rom.json"),
        "firmware archive, socket, route or readback identity differs",
    )
    require(
        saved["status"] == "PASS"
        and saved["format"] == "minechip/program-readback-1"
        and saved["archive_kind"] == "zip"
        and saved["program_source"] == "firmware/program.hex"
        and saved["firmware_hex_sha256"] == info["hexSHA256"]
        and saved["command_blocks_in_scanned_box"] == saved["world_datapack_files"] == 0
        and saved["word_count"] == 64
        and saved["width"] == 32
        and saved["words"] == list(program.words)
        and saved["assembly"] == "PASS"
        and saved["assembly_sha256"] == hashlib.sha256(raw).hexdigest()
        and saved["hex_sha256"]
        == manifest["program_sha256"]
        == info["hexSHA256"]
        == _sha(fw / "program.hex")
        and saved["binary_sha256"] == info["binSHA256"] == _sha(fw / "program.bin")
        and (fw / "well.lst").read_bytes() == program.listing().encode("utf8")
        and saved["mask_torches"] == manifest["mask_torches"] == info["ones"],
        "burn source, stored image or world readback differs",
    )
    previous = source.words()
    xor = [a ^ b for a, b in zip(previous, program.words, strict=True)]
    changed = [i for i, v in enumerate(xor) if v]
    ticks = manifest["scheduled_tick_count"]
    mask = ctx["board"]["rom"]
    modifications = [
        dict(
            row=i,
            bit=j,
            position=[mask["x"] - 2 * (i + 1), mask["y"] + 5, z],
            before=(previous[i] >> j) & 1,
            after=(program.words[i] >> j) & 1,
        )
        for i in changed
        for j, z in enumerate(mask["dataZ"])
        if xor[i] >> j & 1
    ]
    require(
        edits["format"] == "minechip/program-patch-1"
        and edits["status"] == "PASS"
        and edits["source_sha256"] == manifest["source_sha256"]
        and edits["archive_sha256"] == manifest["archive_sha256"]
        and edits["before_hex_sha256"] == _sha(source.HEX)
        and edits["hex_sha256"] == info["hexSHA256"]
        and edits["binary_sha256"] == info["binSHA256"]
        and edits["before_mask_torches"] == mask["torches"]
        and edits["mask_torches"] == info["ones"]
        and manifest["changed_words"] == edits["changed_words"] == changed
        and manifest["changed_bits"] == edits["changed_bits"] == len(modifications)
        and edits["changes"] == modifications
        and edits["added"] == sum(m["after"] for m in modifications)
        and edits["removed"] == sum(m["before"] for m in modifications)
        and type(ticks) is int
        and 0 <= edits["selected_address"] < 64
        and ticks
        == edits["scheduled_tick_count"]
        == len(edits["scheduled_ticks"])
        == xor[edits["selected_address"]].bit_count(),
        "firmware bit or word difference is inconsistent",
    )
    game = manifest["game"]
    measured = game["status"] == "PASS"
    require(
        (manifest["status"] == "VERIFIED" and measured)
        or (manifest["status"] == "BURNED" and game["status"] == "NOT_RUN"),
        "inconsistent burned world run state",
    )
    count = game.get("edges", 98)
    require(type(count) is int and 4 <= count <= 4096, "invalid firmware trial length")
    return (
        program,
        info,
        dict(
            archive=manifest["archive_sha256"],
            cpuSHA256=manifest["cpu_sha256"],
            programSHA256=info["hexSHA256"],
            routeSHA256=manifest["route_sha256"],
            changedBits=manifest["changed_bits"],
            changedWords=changed,
            added=edits["added"],
            removed=edits["removed"],
            torches=info["ones"],
            scheduled=ticks,
            edges=count,
            verified=measured,
            readbackSHA256=_sha(folder / "readback.json"),
            changesSHA256=_sha(folder / "changes.json"),
        ),
    )


def dataset(**kwargs):
    from examples.vexriscv import replay

    return replay.dataset(rom=True, **kwargs)


if __name__ == "__main__":
    from examples.vexriscv.replay import main

    main()
