"""Rigid world placement for an already wired and trimmed package.

The phase search uses occupied columns and physical diode directions only.
Each classified clock diode has the same weight. No timing trace, register
value, firmware digit, RTL identifier or Java result is consulted. The
mechanical glass edging can adapt to chunk notches; the functional assembly
must remain an exact translation of the independently derived original.
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json

from .io_package_route import check, chunk

FORMAT = "minechip/io-phase-1"


def eligible(layout):
    """Only flat, single-grid, clocked packages currently have this transform."""
    return bool(
        layout.get("oscillator")
        and not any(
            layout.get(name)
            for name in (
                "instances", "distributed_io", "memories", "near_banks", "sram",
                "captures", "display", "clusters", "nets", "panel",
            )
        )
    )


def translate(layout, dx, dz):
    """Make a new world-space die. Routing-grid descriptions remain local."""
    check(type(dx) is type(dz) is int and eligible(layout) and "io_package" not in layout,
          "unsupported rigid package translation")

    def shift(p):
        x, y, z = p
        return [x + dx, y, z + dz]

    def moved(d, fields):
        return {**d, **{key: shift(d[key]) for key in fields if key in d}}

    result = moved(layout, ("low", "high", "spawn"))
    result["blocks"] = [[x + dx, y, z + dz, *tail] for x, y, z, *tail in layout["blocks"]]
    for name in ("inputs", "outputs"):
        result[name] = {key: shift(p) for key, p in layout[name].items()}
    fields = ("master", "slave", "q", "d", "lock", "gate", "read", "branch", "feedback")
    result["registers"] = {
        name: moved(reg, fields) for name, reg in layout["registers"].items()
    }
    for name, fields in (
        ("pads", ("contact", "socket")),
        ("events", ("source", "receiver", "destination")),
        ("cells", ("pos",)),
        ("vias", ("start", "end")),
    ):
        if name in layout:
            result[name] = [moved(row, fields) for row in layout[name]]
    for name in ("die", "core"):
        if name in layout:
            result[name] = moved(layout[name], ("low", "high"))
    result["oscillator"] = moved(
        layout["oscillator"], ("root", "run", "clock", "control", "feedback")
    )
    if layout.get("bank_clock"):
        pulses = [moved(row, ("position",)) for row in layout["bank_clock"]["bank_pulses"]]
        result["bank_clock"] = dict(layout["bank_clock"], bank_pulses=pulses)
    if layout.get("program_rom"):
        from .program_bus import translate as shift_rom

        info = deepcopy(layout["program_rom"])
        shift_rom(info, dx, dz)
        # program_bus also serves the in-memory router and uses tuple pins.
        result["program_rom"] = json.loads(json.dumps(info, allow_nan=False))
    return result


def functional(layout, dx=0, dz=0):
    """Transport only physical materials, excluding the passive frame."""
    frame = set(map(tuple, layout["io_package"]["frame"]))
    return sorted(
        [x - dx, y, z - dz, raw]
        for x, y, z, raw, *_ in layout["blocks"]
        if (x, y, z) not in frame
    )


def _crossings(layout):
    """Count both axial contacts of each diode and the certified clock subset."""
    from ..verify import lvs

    e = lvs.Extractor(layout)
    e.extract()
    clocks = set(e.clocks) | set(getattr(e, "idle_ring", {}))
    clock = [[0] * 16 for _ in range(2)]
    devices = [[0] * 16 for _ in range(2)]
    for p, d in e.dirs.items():
        if e.kind(p) not in lvs.DIODES:
            continue
        axis = 0 if d[0] else 1
        coordinate = p[2 * axis]
        for residue in (-coordinate % 16, (15 - coordinate) % 16):
            devices[axis][residue] += 1
            if p in clocks:
                clock[axis][residue] += 1
    return clock, devices


def _offsets(vertices, original, limit):
    """Enumerate shifts up to 15 per axis. Collect exact tickets without Y duplicates."""
    def span(axis):
        lo = max(-15, 16 * min(p[axis] for p in original) - min(p[axis] for p in vertices))
        hi = min(15, 16 * max(p[axis] for p in original) + 15 - max(p[axis] for p in vertices))
        return range(lo, hi + 1)

    xspan, zspan = span(0), span(1)
    for dx in xspan:
        strips = defaultdict(set)
        for x, z in vertices:
            strips[z].add((x + dx) // 16)
        for dz in zspan:
            touched = {(cx, (z + dz) // 16) for z, xs in strips.items() for cx in xs}
            if len(touched) <= limit and touched <= original:
                yield dx, dz, touched


def candidates(bare, layout):
    """Return legal no-growth phases in named, deterministic rank order."""
    original = {chunk(row) for row in bare["blocks"]}
    points = {(x, z) for x, _, z, _ in functional(layout)}
    n = layout["io_package"]["finished"]["loaded_chunks"]
    possible = list(_offsets(points, original, n))
    check(any(dx == dz == 0 and len(c) == n for dx, dz, c in possible), "missing zero phase")
    if not any(len(c) < n for _, _, c in possible):
        return []
    clock, devices = _crossings(layout)
    results = []
    for dx, dz, touched in possible:
        results.append(
            dict(
                offset=[dx, 0, dz],
                chunks=len(touched),
                clock_crossings=clock[0][dx % 16] + clock[1][dz % 16],
                device_crossings=devices[0][dx % 16] + devices[1][dz % 16],
            )
        )
    return sorted(
        results,
        key=lambda row: (
            row["chunks"], row["clock_crossings"], row["device_crossings"],
            sum(map(abs, row["offset"])), row["offset"],
        ),
    )


def _reframe(moved, layout, dx, dz):
    """Replay one rigid routing into its new frame without choosing a different path."""
    from . import io_package
    from .io_package_route import Routing

    def shift(p):
        x, y, z = p
        return [x + dx, y, z + dz]

    def shifted(row):
        fields = {
            "old_contact", "old_socket", "contact", "socket", "launch", "cap", "source",
            "head", "observer", "receiver", "reader", "destination",
        }
        record = {**row, **{k: shift(row[k]) for k in fields if k in row}}
        for k in ("points", "turn", "path"):
            if k in row:
                record[k] = [shift(p) for p in row[k]]
        return record

    meta = layout["io_package"]
    mask = io_package._mask(moved)
    r = Routing(moved, io_package._Access(mask), height=meta["y"])
    r.low, r.high = tuple(shift(layout["low"])), tuple(shift(layout["high"]))
    r.pads = [shifted(row) for row in layout["pads"]]
    r.routes = [shifted(row) for row in meta["routes"]]
    r.links = [shifted(row) for row in meta["links"]]
    undo = meta["undo"]
    r.branches = {
        key: shift(layout["registers"][key]["branch"]) for key in undo["registers"]
    }
    for index, _ in undo["removed"]:
        r.remove(tuple(moved["blocks"][index][:3]))
    frame = set(map(tuple, meta["frame"]))
    r.tickets = {
        chunk(shift(row[:3])) for row in layout["blocks"] if tuple(row[:3]) not in frame
    }
    for row in layout["blocks"][-undo["appended"]:]:
        if tuple(row[:3]) not in frame:
            r.add(tuple(shift(row[:3])), row[3], row[5])
    return io_package._finish(moved, r, mask, True)


def improve(bare, layout):
    """Apply the unique strictly smaller feasible phase and regenerate only glass edging."""
    from . import io_package

    if not eligible(bare):
        return layout
    rows = candidates(bare, layout)
    if not rows:
        return layout
    start = next(row for row in rows if not any(row["offset"]))
    chosen = rows[0]
    dx, _, dz = chosen["offset"]
    check(chosen["chunks"] < start["chunks"], "no shrink in selected phase")
    moved = translate(bare, dx, dz)
    result = _reframe(moved, layout, dx, dz)
    meta = result["io_package"]
    reference = functional(layout)
    check(functional(result, dx, dz) == reference, "phase changed the wired core or its leads")
    check(meta["finished"]["loaded_chunks"] == chosen["chunks"], "phase gained a frame chunk")
    meta["bare"] = layout["io_package"]["bare"]
    meta["bare_sha256"] = layout["io_package"]["bare_sha256"]
    meta["phase"] = dict(
        format=FORMAT, offset=chosen["offset"], before=start["chunks"], after=chosen["chunks"],
        functional_sha256=io_package._hash(reference),
        clock_crossings=[start["clock_crossings"], chosen["clock_crossings"]],
        device_crossings=[start["device_crossings"], chosen["device_crossings"]],
    )
    return result
