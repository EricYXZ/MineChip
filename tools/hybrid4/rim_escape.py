"""Screen and replay distributed physical escapes without a game or compiler.

Run from an installed MineChip source tree with the tools package present::

    python -m tools.hybrid4.rim_escape screen SIGNED_DIE NEW_DIRECTORY --budget 12000 --variants 32 --assignments 400000
    python -m tools.hybrid4.rim_escape replay NEW_DIRECTORY

Screen checks all bindings on the original project. Replay takes just the
portable directory and this repository's Python modules. It needs no Java
world, compiler, external reference project or proof-engine invocation.
Keep settings, result, layout, signoff, closure, reference, candidate and
offers JSON plus the reference-edits and candidate-edits JSON when emitted.
The result's files table binds these exact names and bytes, including any
failed attempt. Keep console logs adjacent to, never inside, each archive.

Protocols 1 and 2 retain the original incumbent-spacing counterexample and
the non-improving direct-only search respectively. Protocol 3 includes the
stock complementary pickup and insulated parallel tracks. All compare to
the unmodified default package, with phase optimization disabled.

The original, byte-exact layout, signoff and closure are bundled. Each
assembly stores the reversible visible edits, not another copy of the core.
Nothing in this diagnostic promotes a layout or estimates measured GT/s.
"""

from __future__ import annotations

import argparse
from collections import Counter
import gc
import json
from pathlib import Path
import shutil

from rededa import lvs
from rededa.pnr import io_package
from rededa.pnr.io_package_route import chunk, move
from rededa.synth import package_flow
from rededa.verify import hybrid_package, padcheck
from tools.weave3_micro.meter import digest, require

from . import lab_io as io, pad_alternatives as alt, pad_alternatives_check as physical
from .rim_escape_plan import DEFAULT, policy

LEGACY = "minechip/rim-escape-screen-1"
DIRECT = "minechip/rim-escape-screen-2"
FORMAT = "minechip/rim-escape-screen-3"
_COLUMNS = ("delta_rt", "active", "crossings", "functional_blocks")
_METRICS = (
    *_COLUMNS,
    "blocks",
    "actual_chunks",
    "sections",
    "frame",
    "volume",
    "delay_rt",
    "max_output_delta_rt",
    "control_delta_rt",
    "comparators",
)


def _section(p):
    return tuple(v // 16 for v in p)


def _electrical(cells, sites):
    # Re-price actual voxels on the independently traced chain. The search
    # cost or its per-direction predecessor counts are not a timing witness.
    active = crossings = material = 0
    for p in sites:
        raw = cells.get(p)
        if raw is None:
            continue
        material += 1
        active += alt._active(raw)
        kind, attrs = lvs.parse(raw)
        if kind in lvs.DIODES:
            d = lvs.FACING[attrs.get("facing", "north")]
            crossings += sum(chunk(move(p, d, k)) != chunk(p) for k in (-1, 1))
    return active, crossings, material


def _ports(bare, board):
    source = padcheck._Surface(bare).blocks
    surface = padcheck._Surface(board)
    output = []
    touched = set()
    for row in board["io_package"]["routes"]:
        if row["kind"] != "output":
            continue
        pos, old = tuple(row["contact"]), tuple(row["old_contact"])
        socket = tuple(row["socket"])
        require(row["mode"] in ("route", "keep"), "unexpected non-distributed egress")
        require(
            surface.at(pos)[0] == "repeater" and source[old].partition("[")[0] == "repeater",
            "changed output load",
        )
        sites = {old, move(old, lvs.DOWN)}
        path = {pos, socket, move(pos, lvs.DOWN)}
        if row["mode"] == "route":
            root, chain, solid = hybrid_package.output_path(surface, pos, socket, row)
            require(root == tuple(row["old_socket"]), "wrong physical output source")
            path.update((*chain, *solid))
            path.update(move(p, lvs.DOWN) for p in chain if surface.at(p)[0] == "repeater")
        sites.update(path)
        changed = {p for p in sites if source.get(p) != surface.blocks.get(p)}
        require(touched.isdisjoint(changed), "two outlets claimed the same modified site")
        touched.update(changed)
        old_price = _electrical(source, changed)
        new_price = _electrical(surface.blocks, changed)
        costs = [b - a for a, b in zip(old_price, new_price, strict=True)]
        output.append(
            dict(
                old=old,
                contact=pos,
                face=row["facing"],
                mode=row["mode"],
                delay_rt=row["delay_rt"],
                delta_rt=row["delta_rt"],
                active=costs[0],
                crossings=costs[1],
                functional_blocks=costs[2],
                path_sections=len({_section(p) for p in path}),
                path_chunks=len({chunk(p) for p in path}),
                changed_voxels=len(changed),
            )
        )
    return sorted(output, key=lambda p: p["old"])


def _measure(bare, board):
    # Includes exact inverse, real ROM aperture, package electrical audit,
    # independent LVS, physical electrode crossings and exposed material.
    report = physical.inspect(bare, board)
    meta = board["io_package"]
    masked = set(map(tuple, meta["frame"]))
    occupancy = Counter(
        _section((x, y, z)) for x, y, z, *_ in board["blocks"] if (x, y, z) not in masked
    )
    tickets = {(x, z) for x, _, z in occupancy}
    report.update(
        sections=len(occupancy),
        section_occupancy_sha256=io.sha(sorted(occupancy.items())),
        frame_only_sections=len({_section(p) for p in masked} - occupancy.keys()),
        functional_blocks=sum(occupancy.values()),
        delta_rt=report["output_delta_rt"],
        tickets=sorted(tickets),
        output_ports=_ports(bare, board),
        controls=[row for row in meta["routes"] if row["kind"] != "output"],
        control_sha256=io.sha(meta["links"]),
        core_sha256=io.sha(board.get("core")),
        section_balance=meta["finished"]["section_balance"],
        external_load_sha256=io.sha(sorted(map(tuple, physical._installation(board)))),
    )
    require(
        report["functional_blocks"] == meta["functional_blocks"]
        and report["actual_chunks"] == len(tickets),
        "physical ledger mismatch",
    )
    return report


def compare(a, b, events):
    """Certify absolute and per-terminal bounds, separately from the frame."""
    require(
        a["status"] == b["status"] == "PHYSICAL_PASS"
        and a["audit"]["bare_sha256"] == b["audit"]["bare_sha256"]
        and a["audit"]["pad_y"] == b["audit"]["pad_y"]
        and a["audit"]["rom_contacts"] == b["audit"]["rom_contacts"]
        and all(
            a[k] == b[k]
            for k in (
                "control_sha256",
                "core_sha256",
                "controls",
                "tickets",
                "external_load_sha256",
            )
        ),
        "changed control, core, aperture, common plane or loaded footprint",
    )
    diff = {k: b[k] - a[k] for k in _METRICS}
    ports = []
    evidence = {tuple(p["old"]["old"]): p for p in events["ports"]}
    require(
        len(evidence) == len(events["ports"]) == len(a["output_ports"]),
        "missing or duplicated launch evidence",
    )
    for prior, current in zip(a["output_ports"], b["output_ports"], strict=True):
        identity = tuple(prior["old"])
        require(identity == tuple(current["old"]), "different physical terminal")
        record = evidence[identity]
        for key, row in (("old", prior), ("selected", current)):
            offer = record[key]
            require(
                tuple(offer["cost"]) == tuple(row[k] for k in _COLUMNS)
                and tuple(offer["contact"]) == tuple(row["contact"])
                and offer["face"] == row["face"]
                and offer["delay_rt"] == row["delay_rt"],
                "offer does not agree with the independently recovered physical chain",
            )
        changes = {k: current[k] - prior[k] for k in _COLUMNS}
        require(max(changes.values()) <= 0, "individual output regressed")
        ports.append(dict(old=identity, delta=changes))
    require(
        all(diff[k] == sum(p["delta"][k] for p in ports) for k in _COLUMNS),
        "an unpriced change outside the output paths",
    )
    if any(diff[k] > 0 for k in _METRICS if k not in ("frame", "blocks")):
        status = "TRADEOFF"
    elif any(diff[k] < 0 for k in _COLUMNS):
        status = "STATIC_REDUCTION"
    else:
        status = "NO_FUNCTIONAL_REDUCTION"
    return dict(
        status=status,
        delta=diff,
        ports=ports,
        earlier=sum(p["delta"]["delta_rt"] < 0 for p in ports),
        substitutions=events["search"]["selected"][-1],
        reused_beds=sum(len(p["selected"]["reused_beds"]) for p in events["ports"]),
    )


def _delta(bare, board):
    """Bind every changed field, including omitted old rows and every new bed."""
    meta = board["io_package"]
    n = meta["undo"]["appended"]
    require(n > 0 and set(board) >= set(bare), "not an additive package header")
    return dict(
        header={k: v for k, v in board.items() if k != "blocks" and bare.get(k) != v},
        appended=board["blocks"][-n:],
    )


def restore(bare, delta):
    """Recover the exact resulting layout from its original and saved edits."""
    header, tail = delta["header"], delta["appended"]
    undo = header["io_package"]["undo"]
    removed = dict(undo["removed"])
    require(
        len(removed) == len(undo["removed"])
        and len(tail) == undo["appended"]
        and all(
            0 <= i < len(bare["blocks"]) and bare["blocks"][i] == row for i, row in removed.items()
        ),
        "invalid source edit list",
    )
    rows = [r for i, r in enumerate(bare["blocks"]) if i not in removed]
    rows.extend(tail)
    board = dict(bare, **header, blocks=rows)
    require(io_package.restore(board) == bare, "non-reversible placement delta")
    return board


def _trial(root, name, bare, routes, params, replay, version):
    events = {}
    report, selected = {}, None
    try:
        if routes is None:
            board = io_package.package(bare)
        else:
            with policy(
                routes, legacy=version == LEGACY, extended=version == FORMAT, **params
            ) as events:
                board = io_package.package(bare)
            require("search" in events, "no distributed exits")
        delta = io.freeze(root / f"{name}-edits.json", _delta(bare, board), replay)
        require(restore(bare, delta) == board, "incomplete physical ledger")
        report = _measure(bare, board)
        selected = board["io_package"]["routes"]
    except (RuntimeError, ValueError, AssertionError, KeyError) as exc:
        report = dict(status="REJECT", kind=type(exc).__name__, reason=io.public(exc))
    finally:
        if routes is not None:
            io.freeze(root / "offers.json", events, replay)
    report = io.freeze(root / f"{name}.json", report, replay)
    return report, selected, events


def _load(root):
    signoff = io.read(root / "signoff.json")
    closure = io.read(root / "closure.json")
    require(
        closure["status"] in ("LAYOUT_PROVED", "CLOSED")
        and closure["signoff_sha256"] == digest(root / "signoff.json")
        and closure["physical_graph_sha256"] == signoff["physical_graph_sha256"]
        and "io_package" not in signoff
        and signoff["formal"]["status"] == "PROVED"
        and signoff["bindings"]["layout.json"] == digest(root / "layout.json"),
        "unsigned or changed bare input",
    )
    return io.read(root / "layout.json")


def run(folder, *, source=None, replay=False, settings=None):
    """Replay retains no local dependency on the checkout's build or world."""
    root = Path(folder).resolve()
    version = FORMAT
    if not replay:
        source = Path(source).resolve()
        require(
            not root.is_relative_to(source) and not source.is_relative_to(root),
            "overlap with signed bare project",
        )
        package_flow._parent(source)
        root.mkdir(parents=True, exist_ok=False)
        for name in ("signoff.json", "layout.json", "closure.json"):
            shutil.copyfile(source / name, root / name)
    else:
        require(source is None and settings is None, "replay accepts an archive only")
        recipe = io.read(root / "settings.json")
        version, settings = recipe["format"], recipe["search"]
        require(version in (LEGACY, DIRECT, FORMAT), "unknown rim search receipt")
    bare = _load(root)
    params = dict(DEFAULT, **(settings or {}))
    inputs = {n: digest(root / n) for n in ("layout.json", "signoff.json", "closure.json")}
    original = io_package._hash(bare)
    io.freeze(
        root / "settings.json",
        dict(format=version, search=params, inputs=inputs, geometry=original),
        replay,
    )
    ref, routes, _ = _trial(root, "reference", bare, None, params, replay, version)
    gc.collect()
    report = dict(
        format=version,
        java="NOT_RUN",
        scored=False,
        status="REJECT",
        reference=ref["status"],
        candidate="DEFER",
    )
    if routes is not None:
        result, _, events = _trial(root, "candidate", bare, routes, params, replay, version)
        report["candidate"] = result["status"]
        if result["status"] == "PHYSICAL_PASS":
            try:
                report.update(compare(ref, result, events))
            except (ValueError, AssertionError, KeyError, RuntimeError) as exc:
                report.update(kind=type(exc).__name__, reason=io.public(exc))
    require(io_package._hash(bare) == original, "changed original geometry")
    report["files"] = {p.name: digest(p) for p in sorted(root.iterdir()) if p.name != "result.json"}
    return io.freeze(root / "result.json", report, replay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    screen = commands.add_parser("screen")
    screen.add_argument("source", type=Path)
    screen.add_argument("folder", type=Path)
    for key, default in DEFAULT.items():
        screen.add_argument("--" + key, default=default, type=int)
    commands.add_parser("replay").add_argument("folder", type=Path)
    request = parser.parse_args()
    if request.action == "screen":
        settings = {k: getattr(request, k) for k in DEFAULT}
        result = run(request.folder, source=request.source, settings=settings)
    else:
        result = run(request.folder, replay=True)
    print(
        json.dumps({k: v for k, v in result.items() if k not in ("files", "ports")}, sort_keys=True)
    )


if __name__ == "__main__":
    main()
