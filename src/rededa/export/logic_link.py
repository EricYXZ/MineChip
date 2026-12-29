"""Portable, independently replayable logic hard macros and physical views."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import zipfile

from .. import lvs, macro_export as views
from ..pnr import logic_link as pnr
from ..verify import device_lab as lab

FORMAT = "minechip/logic-macro-1"


def _text(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf8")


def _liberty(view):
    name = view["name"]
    width, _, depth = view["size"]
    lines = [
        "/* MineChip at nominal 20 GT/s. 1 RT = 100000000 ns. Voxel timing only. */",
        f"library (minechip_{name}) {{",
        '  time_unit : "1ns";',
        "  delay_model : table_lookup;",
    ]
    for edge in ("rise", "fall"):
        for threshold, value in (
            ("input_threshold", 50),
            ("output_threshold", 50),
            ("slew_lower_threshold", 20),
            ("slew_upper_threshold", 80),
        ):
            lines.append(f"  {threshold}_pct_{edge} : {value}.0;")
    lines.extend([f"  cell ({name}) {{", "    dont_use : true;", f"    area : {width * depth}.0;"])
    for pin in view["pins"]:
        lines.extend([f'    pin ("{pin["name"]}") {{', f"      direction : {pin['direction']};"])
        if pin["use"] == "clock":
            lines.append("      clock : true;")
        for arc in view["timing"]["arcs"]:
            if arc["target"] != pin["name"]:
                continue
            ns = views._ns(arc["delay_rt"])
            lines.extend(
                [
                    "      timing () {",
                    f'        related_pin : "{arc["source"]}";',
                    "        timing_type : rising_edge;"
                    if arc["source"] == view.get("clock")
                    else "        timing_type : combinational;",
                    "        timing_sense : non_unate;",
                ]
            )
            for edge in ("rise", "fall"):
                lines.extend(
                    [
                        f'        cell_{edge} (scalar) {{ values ("{ns}"); }}',
                        f'        {edge}_transition (scalar) {{ values ("0.0"); }}',
                    ]
                )
            lines.append("      }")
        lines.append("    }")
    return "\n".join([*lines, "  }", "}", ""])


def _drawing(view, blocks):
    # Draw the actual top (XZ) and east (YZ) surfaces. Keeping the coordinates
    # in block units gives even the smallest design an exact 1:1 grid.
    x, y, z = view["size"]
    low = view["low"]
    width, height = x + y + 7, z + 4
    scale = min(80, 1400 / width, 850 / height)
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" shape-rendering="crispEdges" '
        f'viewBox="0 0 {width} {height}" width="{width * scale:.2f}" height="{height * scale:.2f}">',
        f"<title>{view['name']} | XZ + YZ | {x} x {y} x {z} blocks</title>",
        '<rect width="100%" height="100%" fill="#22252a"/>',
    ]
    for axis, offset, label in ((0, 2, "XZ"), (1, x + 5, "YZ")):
        lines.extend(
            [
                f'<g transform="translate({offset} 2)"><title>{label}</title>',
                f'<rect width="{view["size"][axis]}" height="{z}" fill="#363d44"/>',
            ]
        )
        for color, path in views._pixels(blocks, low, axis):
            lines.append(f'<path d="{path}" fill="{color}"/>')
        for pin in view["pins"]:
            point = pin["position"]
            u, v = point[axis] - low[axis], point[2] - low[2]
            hue = "#a5e76d" if pin["direction"] == "input" else "#ffce5a"
            lines.append(
                f'<rect x="{u}" y="{v}" width="1" height="1" fill="{hue}" stroke="#101214" stroke-width=".08">'
                f"<title>{pin['name']} ({pin['direction']}) | {point} | {pin['face']}</title></rect>"
            )
        lines.append("</g>")
    return "\n".join([*lines, "</svg>", ""])


def exchange(master):
    layout = master.layout
    blocks = lvs.layout_blocks(layout)
    outline = pnr.box(blocks)
    counts = Counter(lvs.parse(raw)[0] for raw in blocks.values())
    pins = [
        dict(
            name=pin["name"],
            direction="output" if pin["kind"] == "output" else "input",
            use="clock"
            if pin["kind"] == "clock"
            else "control"
            if pin["kind"] == "run"
            else "data",
            position=pin["contact"],
            face=pin["facing"],
            socket=pin["socket"],
        )
        for pin in layout["pads"]
    ]
    size = [b - a + 1 for a, b in zip(outline["low"], outline["high"], strict=True)]
    view = dict(
        format=FORMAT,
        name=master.top,
        kind="sequential" if layout.get("clock") else "combinational",
        brand="MineChip",
        **outline,
        size=size,
        die=outline,
        obstructions=[outline],
        pins=pins,
        placement=dict(orientations=["R0", "R90", "R180", "R270"]),
        timing=dict(delay_rt=master.physical.stats["delay_rt"], arcs=master.arcs),
        materials=dict(counts),
        signoff_sha256=master.seal,
    )
    if layout.get("clock"):
        view.update(
            clock=layout["clock"],
            registers=len(layout["registers"]),
            initial_state=layout.get("initial_state", {}),
            capture=master.physical.stats["timing"],
            placement=dict(orientations=["R0"], fixed=True),
        )
    declarations = []
    for name, port in master.ports.items():
        lower = port.get("offset", 0)
        upper = lower + len(port["bits"]) - 1
        left, right = (lower, upper) if port.get("upto") else (upper, lower)
        extent = f"[{left}:{right}] " if left != right else ""
        declarations.append(f"    {port['direction']} wire {extent}{name}")
    declarations = ",\n".join(declarations)
    verilog = f"(* blackbox *) module {master.top} (\n{declarations}\n);\nendmodule\n"
    return {
        "abstract.json": _text(view),
        "macro.lef": views._lef(view).encode(),
        "macro.lib": _liberty(view).encode(),
        "macro.blackbox.v": verilog.encode(),
        "outline.svg": _drawing(view, blocks).encode(),
        "bom.csv": views._bom(counts).encode(),
    }


def package(folder, *, replay):
    """Derive each view from the verified data. Never trust an editable timing file."""
    folder = Path(folder)
    master = pnr.read_master(folder)
    data = exchange(master)
    files = {
        name: lab.digest(lab.local(folder, name))
        for name in pnr.master_files(lab.read(folder, "formal/rtl/manifest.json"))
    }
    files.update({name: hashlib.sha256(blob).hexdigest() for name, blob in data.items()})
    manifest = dict(format=FORMAT, top=master.top, files=files)
    data["package.json"] = _text(manifest)
    for name, blob in data.items():
        if replay:
            pnr.require(
                lab.local(folder, name).read_bytes() == blob, f"changed package view {name}"
            )
        else:
            with (folder / name).open("xb") as stream:
                stream.write(blob)
    return manifest


def verify_zip(path, destination=None):
    """Read only fixed names into a private directory. Entries never choose output paths."""
    expected = set(pnr.MASTER_FILES) | {
        "abstract.json",
        "package.json",
        "macro.lef",
        "macro.lib",
        "macro.blackbox.v",
        "outline.svg",
        "bom.csv",
    }
    path = Path(path)
    limit = 768 * 1024**2
    pnr.require(path.stat().st_size <= limit, "package archive over 768 MiB")
    try:
        with TemporaryDirectory() as temp, zipfile.ZipFile(path) as z:
            root = Path(temp)
            entries = z.infolist()
            index = "formal/rtl/manifest.json"
            index_entries = [item for item in entries if item.filename == index]
            pnr.require(
                len(index_entries) == 1
                and index_entries[0].file_size <= 8 * 1024**2
                and not (index_entries[0].flag_bits & 1)
                and index_entries[0].compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                "invalid macro package member index",
            )
            from ..redproof import _read

            expected.update(pnr.master_files(_read(z.read(index))))
            pnr.require(
                len(entries) == len(expected)
                and {item.orig_filename for item in entries} == expected
                and sum(item.file_size for item in entries) <= limit
                and all(
                    not (item.flag_bits & 1)
                    and item.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                    and (item.external_attr >> 28) in (0, 8)
                    for item in entries
                ),
                "unexpected, missing, duplicated or oversized macro package member",
            )
            for name in sorted(expected):
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(z.read(name))
            manifest = package(root, replay=True)
            if destination is not None:
                pnr.copy_master(root, destination)
            return manifest
    except (zipfile.BadZipFile, EOFError) as exc:
        raise ValueError("logic link: corrupt macro package") from exc


def pack(parent, folder):
    folder = Path(folder).resolve()
    if folder.suffix.lower() == ".zip":
        pnr.require(not folder.exists(), "choose a fresh archive path")
        folder.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder.parent) as temp:
            root = Path(temp) / "macro"
            archive = Path(temp) / "checked.zip"
            manifest = pack(parent, root)
            with zipfile.ZipFile(archive, "x") as z:
                for name in sorted([*manifest["files"], "package.json"]):
                    item = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                    z.writestr(
                        item, lab.local(root, name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED
                    )
            verify_zip(archive)
            with folder.open("xb") as stream:
                stream.write(archive.read_bytes())
            return manifest
    lab.fresh(folder)
    pnr.archive(parent, folder)
    return package(folder, replay=False)
