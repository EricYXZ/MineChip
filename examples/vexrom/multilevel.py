"""Plug a composter ROM into the proven 32-bit port without resynthesizing the CPU.

The output is an experimental physical assembly. It reuses the certified
CPU and checks the memory separately with an exhaustive strength sweep.
It has no full-chip binary LVS claim for analog components.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil

from minechip import flash
from minechip.flash import digest, hardware, read, require, write, source_name
from rededa import composter_adc, composter_socket as port, delivery, lvs, structure_nbt


def _program(folder, top):
    """Check the assembler source, text words and low-byte-first binary together."""
    firmware = folder / "firmware"
    result = flash.load_image(firmware / source_name(firmware), target="raw")[0]
    require(
        (firmware / "program.hex").read_bytes() == result.hex().encode("ascii")
        and (firmware / "program.bin").read_bytes() == result.binary(),
        "firmware does not match the assembled program",
    )
    return result.words


def changes(info, factory, image):
    """Only storage digits are counted here. Parked comparator outputs are regenerated."""
    edits = []
    for index, (row, before, after) in enumerate(zip(info["cells"], factory, image, strict=True)):
        require(len(row) == 11 and 0 <= before < 2**32 and 0 <= after < 2**32, "bad ROM row")
        for lane, pos in enumerate(row):
            old = composter_adc.LEVELS[before >> (3 * lane) & 7]
            level = composter_adc.LEVELS[after >> (3 * lane) & 7]
            if level != old:
                edits.append(dict(word=index, lane=lane, position=pos, old=old, level=level))
    require(len(image) == 64, "incomplete ROM image")
    return edits


def build(project, out, *, burn=None):
    project = Path(project).resolve()
    out = Path(out).resolve()
    require(not out.exists(), "use a new multilevel project path")
    contract = hardware(project, world=False)
    program = project
    factory = _program(project, contract["top"])
    if burn is not None:
        program = Path(burn).resolve()
        receipt = flash.verify_burn(project, program)
        require(
            receipt["cpu_sha256"] == contract["cpu_sha256"]
            and receipt["route_sha256"] == contract["route_sha256"]
            and receipt["program_sha256"] == digest(program / "firmware/program.hex"),
            "ROM image belongs to a different CPU, route or program",
        )
    image = _program(program, contract["top"])
    meta = read(project / "layout.json")
    pins = meta["program_rom"]
    old = {
        tuple(r[:3])
        for r in meta.pop("blocks")
        if r[4].startswith(("ROM.addr[", "ROM.row[", "ROM.data[", "ROM.lift["))
    }
    base = project / "exports"
    manifest = read(base / "implementation.json")
    source = base / manifest["files"]["nbt"]["name"]
    require(
        manifest["state"] in ("parked-layout", "parked-world")
        and manifest["source_layout_sha256"] == contract["layout_sha256"]
        and digest(source) == manifest["files"]["nbt"]["sha256"],
        "parked source template required",
    )
    template = structure_nbt.read(source, origin=manifest["low"])
    blocks = template["blocks"]
    signals = {p: int(entity["OutputSignal"]) for p, entity in template["block_entities"].items()}
    palette = read(project / "process.json")["palette"]
    info, rows = port.connect(pins, image, palette)
    analog = port.verify(info, rows, image)
    new, levels = port.parked(info, rows)
    require(port.recover(new, info) == image, "the composter codes do not match the assembly")
    timing = port.timing(meta, blocks, info, analog["delay_rt"])
    feedback = {}
    extra = port.slow_ring(blocks, meta, palette, timing["half_rt"], audit=feedback)
    require(extra == feedback["added"] - feedback["removed"], "wrong feedback accounting")
    # The retimed binary board is still recognized, with the original Q,
    # data sinks, lamp terminals and unchanged register timing topology.
    digital = lvs.extract(meta, blocks).stats
    require(
        digital["cts"]["source"]["period_gt"] == timing["period_gt"]
        and digital["cts"]["skew_rt"] == 0,
        "clock replacement failed",
    )
    require(old <= blocks.keys(), "incomplete original mask")
    for q in old:
        del blocks[q]
    require(not blocks.keys() & new.keys(), "memory deck collides with CPU")
    blocks.update(new)
    signals.update(levels)
    info.update(
        comparator_signals=[[*p, value] for p, value in signals.items()],
        program_sha256=digest(program / "firmware/program.hex"),
    )
    top = contract["top"] + "_composter"
    layout = dict(
        top=top,
        format="minechip/composter-board-1",
        inputs=meta["inputs"],
        outputs=meta["outputs"],
        oscillator=meta["oscillator"],
        analog_rom=info,
        blocks=[[*q, b] for q, b in blocks.items()],
    )
    del template, blocks
    out.mkdir(parents=True)
    import json

    with (out / "layout.json").open("x", encoding="utf8") as f:
        json.dump(layout, f, separators=(",", ":"))
    del layout
    assembly = Path(source_name(program / "firmware"))
    for file in (assembly, assembly.with_suffix(".lst"), "program.hex", "program.bin"):
        (out / "firmware").mkdir(exist_ok=True)
        shutil.copyfile(program / "firmware" / file, out / "firmware" / file)
    edits = changes(info, factory, image)
    write(
        out / "composter-changes.json",
        dict(
            format="minechip/composter-changes-1",
            origin="board",
            from_program_sha256=digest(project / "firmware/program.hex"),
            program_sha256=info["program_sha256"],
            changed_digits=len(edits),
            digits=edits,
        ),
    )
    write(out / "composter-port.json", info)
    result = delivery.export(out)
    retained = manifest["blocks"] - len(old) - feedback["removed"] - feedback["changed"]
    require(
        result["blocks"] == retained + len(rows) + feedback["added"] + feedback["changed"],
        "inconsistent ROM replacement or clock feedback count",
    )
    report = dict(
        format="minechip/composter-experiment-1",
        top=top,
        hardware=contract,
        status="STATIC_PASS",
        scope="Existing open CPU proof, all 64 addresses, static timing across port",
        analog=analog,
        timing=timing,
        program_sha256=info["program_sha256"],
        changed_digits=len(edits),
        old_rom_and_risers=len(old),
        new_rom_and_risers=len(rows),
        feedback_delta=extra,
        feedback=feedback,
        cpu_blocks_unchanged=retained,
        blocks=result["blocks"],
        size=result["size"],
        template_sha256=result["files"]["nbt"]["sha256"],
    )
    write(out / "assembly.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--burn", type=Path, help="use a verified ROM burn on the same routed board"
    )
    print(build(**vars(parser.parse_args())))
