"""Data-only admission of fixed binary cells. No submitted code or proof is executed."""

from __future__ import annotations

from itertools import product
import json
from pathlib import Path
import re

from .. import cellbook, constraints, lvs, padcheck, redproof
from ..export.transform import GLASS, SOLIDS

FORMAT = "minechip/physical-cell-1"
MAX_BYTES = 4 * 1024**2
FIELDS = {"format", "function", "process_sha256", "size", "keepout", "pins", "blocks", "timing"}


def _need(ok, message):
    if not ok:
        raise ValueError("physical cell: " + message)


def read_bytes(content):
    _need(len(content) <= MAX_BYTES, "file over 4 MiB")
    try:
        doc = json.loads(content.decode("utf-8-sig"), object_pairs_hook=redproof._unique)
        _need(
            isinstance(doc, dict) and doc.keys() == FIELDS and doc["format"] == FORMAT,
            "unknown schema",
        )
        _need(isinstance(doc["function"], str), "invalid function name")
        return doc
    except RecursionError as exc:
        raise ValueError("physical cell: too much nesting") from exc


def read(path):
    with Path(path).open("rb") as stream:
        return read_bytes(stream.read(MAX_BYTES + 1))


def specification(doc, process):
    _need(doc["process_sha256"] == constraints._digest(process), "process differs")
    (spec,) = cellbook._selection(process, [doc["function"]])
    _need(
        spec.name == doc["function"] and spec.family == "compound",
        "expected a supported compound function",
    )
    return spec


def _point(q):
    _need(isinstance(q, list) and len(q) == 3 and all(type(v) is int for v in q), "invalid point")
    return tuple(q)


def _block(value):
    # Only concrete Weave states. In particular, no commands, paths, NBT,
    # tile entities, custom names or unsupported analog power sources.
    _need(
        isinstance(value, str)
        and len(value) <= 128
        and re.fullmatch(r"[a-z_]+(?:\[[a-z_]+=[a-z1-4]+(?:,[a-z_]+=[a-z1-4]+)*\])?", value),
        "invalid block state",
    )
    name, props = lvs.parse(value)
    _need(value.count("=") == len(props), "duplicate block property")
    if name in SOLIDS | GLASS | {"polished_deepslate", "smooth_quartz", lvs.LAMP, "redstone_torch"}:
        _need(not props, "unexpected state on support, torch or lamp")
    else:
        _need(props.get("facing") in lvs.SIDE, "missing or invalid device orientation")
        other = {k: v for k, v in props.items() if k != "facing"}
        allowed = {
            "lever": [{"face": "wall"}],
            "comparator": [{"mode": "subtract"}],
            "repeater": [{"delay": str(v)} for v in range(1, 5)],
            "redstone_wall_torch": [{}],
        }
        _need(other in allowed.get(name, []), "unsupported device or properties")
    return value


def _layout(doc, spec):
    size = _point(doc["size"])
    _need(all(1 <= v <= 128 for v in size), "dimensions must be 1..128")
    _need(
        redproof._bytes(doc["keepout"])
        == redproof._bytes({"low": [0, 0, 0], "high": [v - 1 for v in size]}),
        "keepout must enclose the complete footprint",
    )
    rows = doc["blocks"]
    _need(isinstance(rows, list) and 1 <= len(rows) <= 65536, "invalid block count")
    blocks = {}
    for row in rows:
        _need(isinstance(row, list) and len(row) == 4, "invalid voxel")
        q = _point(row[:3])
        _need(q not in blocks, "duplicate voxel")
        _need(all(0 <= v < n for v, n in zip(q, size, strict=True)), "voxel outside keepout")
        blocks[q] = _block(row[3])
    _need(
        all(
            min(axis) == 0 and max(axis) == n - 1
            for axis, n in zip(zip(*blocks), size, strict=True)
        ),
        "declared box differs from actual bounds",
    )
    pins = doc["pins"]
    _need(
        isinstance(pins, list) and len(pins) == len(spec.inputs) + len(spec.outputs),
        "wrong pin count",
    )
    ports = {"input": {}, "output": {}}
    for pin in pins:
        _need(
            isinstance(pin, dict) and pin.keys() == {"kind", "name", "contact", "socket", "facing"},
            "invalid pad description",
        )
        kind, name = pin["kind"], pin["name"]
        _need(
            isinstance(kind, str)
            and kind in ports
            and isinstance(name, str)
            and name not in ports[kind]
            and isinstance(pin["facing"], str)
            and pin["facing"] in lvs.SIDE,
            "invalid pad or face",
        )
        point = _point(pin["contact"])
        _need(point in blocks and _point(pin["socket"]) in blocks, "missing pad socket")
        ports[kind][name] = point
    _need(
        set(spec.inputs) == ports["input"].keys() and set(spec.outputs) == ports["output"].keys(),
        "pin names differ from cell function",
    )
    return dict(
        inputs=ports["input"],
        outputs=ports["output"],
        clock=None,
        registers={},
        pads=pins,
        blocks=blocks,
        low=(0, 0, 0),
        high=tuple(v - 1 for v in size),
        size=size,
    )


def characterize(doc, process, *, check_timing=True):
    """Derive all truth rows and endpoint arcs from the blocks, including real pad wiring."""
    spec = specification(doc, process)
    layout = _layout(doc, spec)
    e = lvs.Extractor(layout, layout["blocks"])
    actual = e.extract()
    pins = padcheck.verify(layout, actual)
    _need(not pins["nc"] and not e.locks, "floating input or unplanned state")
    live = set()
    stack = list(e.outputs.values())
    while stack:
        site = stack.pop()
        if site not in live:
            live.add(site)
            stack.extend(e.inputs_by_device[site])
    _need(live == set(e.inputs_by_device), "device outside output cones")
    rows = []
    for bits in product((0, 1), repeat=len(spec.inputs)):
        inputs = dict(zip(spec.inputs, bits, strict=True))
        outputs, _ = spec.function(inputs, {})
        _need(actual.values(inputs)["outputs"] == outputs, f"wrong {spec.name} function at {bits}")
        rows.append(dict(inputs=inputs, outputs=outputs, state={}, next={}))
    arcs = [
        {k: row[k] for k in ("source", "target", "path_rt", "sense")}
        for row in cellbook._arcs(e, rows)
    ]
    timing = dict(
        delay_rt=actual.stats["delay_rt"],
        arcs=sorted(arcs, key=lambda a: (a["source"], a["target"])),
    )
    if check_timing:
        _need(
            redproof._bytes(timing) == redproof._bytes(doc["timing"]),
            "timing differs from extracted paths",
        )
    return spec, layout, timing


def populate(chip, doc, process, base):
    spec, layout, _ = characterize(doc, process)
    _need(chip.name == spec.name, "RTL function is different from the requested cell")
    names = dict(zip((*spec.inputs, *spec.outputs), (*chip.arguments, *chip.results), strict=True))

    def lift(q):
        return q[0], q[1] + base, q[2]

    for q, b in layout["blocks"].items():
        chip.put(lift(q), b)
    for pin in layout["pads"]:
        name = names[pin["name"]]
        p = lift(pin["contact"])
        chip.pads.append({**pin, "name": name, "contact": p, "socket": lift(pin["socket"])})
        target = chip.inputs if pin["kind"] == "input" else chip.outputs
        target[name] = p
        chip.classes[p] = "pad_in" if pin["kind"] == "input" else "pad_out"
        chip.tags[p] = name
        if pin["kind"] == "output":
            behind = lvs.shift(p, lvs.SIDE[pin["facing"]], -1)
            if lvs.parse(chip.blocks[behind])[0] == "repeater":
                chip.cells.append(
                    dict(
                        stage=1,
                        id=len(chip.cells) + 1,
                        kind=chip.name,
                        pos=behind,
                        pins=list(chip.arguments),
                        output=name,
                        bypass=False,
                    )
                )


def describe(layout, netlist, process):
    """Normalize an extracted footprint, translating arbitrary RTL names to the function's ABI."""
    cells = list(netlist["cells"].values())
    _need(len(cells) == 1, "select a fixed compound cell project")
    (gate,) = cells
    template = dict(format=FORMAT, function=gate["op"], process_sha256=constraints._digest(process))
    spec = specification(template, process)
    lookup = {}
    for role, pins, labels in (
        ("inputs", gate["pins"], spec.inputs),
        ("outputs", gate["outputs"], spec.outputs),
    ):
        ids = {v: n for n, v in netlist[role].items()}
        lookup.update({ids[k]: label for k, label in zip(pins, labels, strict=True)})
    low = layout["low"]

    def local(p):
        return [v - a for v, a in zip(p, low, strict=True)]

    pins = []
    for pad in layout["pads"]:
        pins.append(
            dict(
                kind=pad["kind"],
                name=lookup[pad["name"]],
                facing=pad["facing"],
                contact=local(pad["contact"]),
                socket=local(pad["socket"]),
            )
        )
    cells = sorted([*local(row[:3]), row[3]] for row in layout["blocks"])
    doc = dict(
        **template,
        pins=pins,
        size=layout["size"],
        blocks=cells,
        keepout={"low": [0, 0, 0], "high": local(layout["high"])},
    )
    doc["timing"] = characterize(doc, process, check_timing=False)[2]
    return doc


def audit(out, layout, report, recipe):
    doc = read(out / "submitted-cell.json")
    process = redproof._read(out / "process.json")
    _need(recipe["physical"].get("cell") == "submitted-cell.json", "missing cell binding")
    spec, _, timing = characterize(doc, process)
    _need(report["core"].get("cell_sha256") == constraints._digest(doc), "changed cell source")
    actual = describe(layout, redproof._read(out / "netlist.json"), process)
    _need(
        redproof._bytes(actual) == redproof._bytes({**doc, "blocks": sorted(doc["blocks"])}),
        "cell geometry differs from submitted footprint",
    )
    return dict(
        function=spec.name,
        blocks=len(doc["blocks"]),
        delay_rt=timing["delay_rt"],
        truth_rows=1 << len(spec.inputs),
        status="PASS",
    )
