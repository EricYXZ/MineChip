"""Fail-closed signoff for a placeable Weave die and its archived Java save.

The netlist is extracted anew from voxel states. DRC, timing and pad
connectivity do not follow a compiler's net names. Offline status never
asserts that the Minecraft scheduler has been exercised.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .. import (
    clock_preflight,
    constraints,
    die,
    emission,
    lvs,
    macro_export,
    macro_view,
    macrocheck,
    padcheck,
    showcase,
)
from ..export import dump, xyz
from .qualify import read


def _check(ok, reason):
    if not ok:
        raise ValueError("closure: " + reason)


def digest(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _plain(data):
    return json.loads(json.dumps(data))


def inside(pt, box):
    return len(pt) == 3 and all(
        a <= n <= b for a, n, b in zip(box["low"], pt, box["high"], strict=True)
    )


def _routing_frame(layout, frame):
    """Check the reserved footprint against actual voxels and disjoint regions."""
    width, depth = frame.get("width"), frame.get("depth")
    origin = frame.get("origin")
    _check(
        all(type(n) is int and n > 0 and n % 16 == 0 for n in (width, depth))
        and 2 * max(width, depth) <= 3 * min(width, depth)
        and isinstance(origin, list) and len(origin) == 2
        and all(type(n) is int and n % 16 == 0 for n in origin),
        "invalid chunk-aligned routing frame",
    )
    _check(
        all(origin[0] <= x < origin[0] + width and origin[1] <= z < origin[1] + depth
            for x, _, z, *_ in layout["blocks"]),
        "physical contact outside the reserved routing frame",
    )
    grid = frame.get("grid", ())
    _check(len(grid) == 3 and all(type(i) is int for i in grid)
           and 0 < 2 * grid[0] <= width and 0 < 2 * grid[1] <= depth
           and 0 <= 4 * grid[2] <= grid[0], "invalid frame capacity")
    nx, nz = grid[:2]
    regions = frame.get("regions", ())
    occupied = [0] * nz
    for r in regions:
        x0, z0, x1, z1 = (r.get(k) for k in ("x0", "z0", "x1", "z1"))
        _check(all(type(i) is int for i in (x0, z0, x1, z1))
               and 0 <= x0 < x1 <= nx and 0 <= z0 < z1 <= nz,
               "invalid rectangular partition")
        mask = ((1 << (x1 - x0)) - 1) << x0
        for z in range(z0, z1):
            _check(not occupied[z] & mask, "overlapping rectangular partitions")
            occupied[z] |= mask
    _check(all(row == (1 << nx) - 1 for row in occupied), "incomplete rectangular partition")


def floorplan(out, layout, *, derive=False, legacy_unsealed=False):
    """Check physical dimensions, pins and core containment. Derive an
    abstract for older archives without changing the original layout."""
    target = out / "floorplan.json"
    want = _plain(die.manifest(layout))
    if derive and not target.exists():
        dump(target, want)
        from minechip.paths import desktop_mode
        if not desktop_mode():
            macro_view.render(out)
    # Pre-signoff releases did not ship a floorplan. Derive it only in
    # memory during readonly verification. A missing frozen view still fails.
    plan = want if legacy_unsealed and not target.exists() else read(target)
    if layout.get("format") == "weave/2" and len(plan.get("pins", ())) == len(want["pins"]):
        # Older abstracts stored data/control as a UI annotation only.
        # Recover this annotation from the signed abstract. Physical kind,
        # pin order, direction, name, position and socket still must match.
        for old, pin in zip(plan["pins"], want["pins"], strict=True):
            if pin["direction"] == "input" and pin["use"] == "data" and old.get("use") == "control":
                pin["use"] = "control"
    for k, v in want.items():
        _check(plan.get(k) == v, "physical abstract disagrees with layout: " + k)
    blocks = layout["blocks"]
    pts = {tuple(r[:3]) for r in blocks}
    _check(len(pts) == len(blocks), "multiply occupied coordinate")
    outer = _plain(die.bounds(pts))
    _check(
        outer == plan["die"] and outer == layout.get("die", outer),
        "incorrect die envelope",
    )
    size = [b - a + 1 for a, b in zip(outer["low"], outer["high"], strict=True)]
    _check(
        size == layout["size"] and outer["low"][1] >= -64 and outer["high"][1] <= 319,
        "invalid Java extents",
    )
    core = plan["core"]
    _check(
        all(inside(core[k], outer) for k in ("low", "high"))
        and inside(core["low"], core),
        "invalid core box",
    )
    for inst in plan["instances"]:
        _check(
            all(inside(inst[k], core) for k in ("low", "high")),
            "macro outside core: " + inst["name"],
        )
    for reg in [*layout["registers"].values(), *layout.get("captures", {}).values()]:
        _check(
            all(inside(reg[k], core) for k in (("q", "read") if reg.get("storage")=="copper_bulb" else ("q", "slave"))),
            "storage outside core"
        )
    for pin in plan["pins"]:
        _check(
            tuple(pin["position"]) in pts and tuple(pin["socket"]) in pts,
            "pad has no physical contact",
        )
    return plan


def _commands(out, layout):
    """Check the exact placement sequence *before* starting the lab."""
    expected = []
    if "display" in layout:
        scene = showcase.replay(out, layout)
        _check(scene["stats"] == layout["display"], "package fixture changed")
        expected.extend(scene["commands"])
    later = set()
    folded = any(e["kind"] == "column" or e.get("folded") for e in layout["events"])
    for reg in [*layout["registers"].values(), *layout.get("captures", {}).values()]:
        if reg.get("storage") == "copper_bulb":
            continue
        x, y, z = reg["d"]
        later.add(
            tuple(reg["slave"])
            if "sram" in layout or "memories" in layout or reg.get("storage")=="locked_repeater"
            else (x, y - 1, z)
            if folded
            else (x - 1, y, z)
        )

    def key(row):
        x, y, z, b = row[:4]
        return emission.layer(b), -y if b.startswith("observer") else y, x, y, z

    seed = {tuple(layout["registers"][name]["slave"])
            for name, bit in layout.get("initial_state", {}).items() if bit and "slave" in layout["registers"][name]}
    presets, last = [], []
    for row in sorted(layout["blocks"], key=key):
        q = tuple(row[:3])
        block = row[3]
        batch = presets if q in seed else last if emission.layer(block) == 6 or q in later else expected
        batch.append("setblock " + xyz(q) + " minecraft:" + block)
    for batch in (presets, last):
        if batch:
            expected.extend(["# @settle", *batch])
    actual = (out / "place.mcfunction").read_text(encoding="utf-8-sig").splitlines()
    _check(
        actual == expected,
        "construction instructions differ from certified layout or power-up order",
    )


def _lamp_panel(layout, recipe, pins):
    """Check display orientation in physical space after electrical pad extraction."""
    wanted = recipe.get("physical", {}).get("lamp_panel")
    actual = layout.get("lamp_panel")
    if wanted is None and actual is None:
        return None
    _check(wanted == actual and actual in ("4x6","8x16","16x16"), "lamp panel and physical recipe differ")
    width,height = map(int,actual.split("x"))
    total = width * height
    _check(
        pins and pins["outputs"] == total and pins["run"] == pins["clocks"] == 1,
        f"lamp panel needs {total} physical outputs and both clock controls",
    )
    _check(
        all(pin["facing"] == "north" for pin in pins["pins"]),
        "lamp panel and switches must face north",
    )
    contacts = {
        pin["name"]: tuple(pin["contact"])
        for pin in pins["pins"]
        if pin["kind"] == "output" and pin["material"] == "redstone_lamp"
    }
    names = list(layout["outputs"])
    _check(len(names) == total and contacts.keys() == layout["outputs"].keys(), "lamp panel pins differ")
    x, y, z = contacts[names[0]]
    for index, name in enumerate(names):
        row, col = divmod(index, width)
        _check(
            contacts[name] == (x - 2 * col, y - 2 * row, z),
            f"lamp panel row {row} column {col} differs for {name}",
        )
    return dict(
        status="PASS",
        size=[width, height],
        pitch=2,
        facing="north",
        top_left=[x, y, z],
        rows=[names[i : i + width] for i in range(0, total, width)],
    )


def _timing(out, layout, r, extracted):
    """Manual samples require complete settling. A running ring also has
    feedback, readout and half-cycle limits independent of manual wait time."""
    pdk = read(out / "process.json")
    for k in (
        "blocks",
        "materials",
        "max_dust",
        "devices",
        "clocked_bits",
        "delay_rt",
        "settle_gt",
        "clock_paths",
    ):
        _check(r.get(k) == extracted[k], "timing or device report differs: " + k)
    _check(r["drc_errors"] == 0 and extracted["max_dust"] == 0, "unresolved DRC")
    guard = pdk.get("clock_guard_gt", 24)
    slack = r["period_gt"] - extracted["settle_gt"]
    _check(
        guard >= 12 and slack >= guard, "manual observation window below settling limit"
    )
    tree = extracted["cts"]
    paths = extracted["clock_paths"]
    hold = [e["hold_rt"] for e in paths.values() if e.get("hold_rt") is not None]
    osc = layout.get("oscillator")
    aperture = bool(tree.get("pulse_sources"))
    _check(
        bool(osc) == (out / "osc.json").exists(),
        "oscillator test coverage is incomplete",
    )
    _check(len(paths) == len(layout["registers"]), "unconstrained storage bit")
    copper=any(p.get("storage")=="copper_bulb" for p in paths.values())
    mixed = bool(tree.get("bank_pulses"))
    if mixed:
        expected_sinks = sum(2 if "master" in r else 1 for r in paths.values())
        # A purely external write bus has no feedback path to race the
        # aperture. A finite bound is required as soon as any Q can reach
        # a gated data pin or its physical inhibit.
        margins = [p["hold_rt"] for p in paths.values()
                   if "master" not in p and p.get("hold_rt") is not None]
        _check(tree["skew_rt"] == 0 and tree["min_bank_hold_rt"] == min(margins, default=None)
               and all(delay >= 3 for delay in margins),
               "mixed capture skew or hold failure")
    else:
        expected_sinks = len(paths) * (1 if aperture or copper else 2) + len(
            layout.get("captures", {})
        )
    _check(tree["sinks"] == expected_sinks, "clock sink coverage differs")
    result = {
        "status": "PASS",
        "sample_gt": r["period_gt"],
        "settle_gt": extracted["settle_gt"],
        "sample_slack_gt": slack,
        "sample_guard_gt": guard,
        "clock_sinks": tree["sinks"],
        "clock_model": "mixed"
        if mixed
        else "aperture"
        if aperture
        else "copper_bulb"
        if copper
        else "master_slave"
        if paths
        else "combinational",
        "min_feedback_hold_rt": min(hold, default=None),
        "static_sink_skew_gt": 2 * tree["skew_rt"],
    }
    if aperture:
        result.update(
            source_count=tree["banks"],
            static_source_skew_gt=2 * tree["bank_skew_rt"],
            write_width_gt=2 * tree["pulse_width_rt"],
            interbank_hold_rt=tree["min_interbank_hold_rt"],
        )
    if layout.get("captures"):
        _check(
            r.get("capture_paths") == extracted["capture_paths"],
            "capture timing disagrees with blocks",
        )
        result.update(
            clock_model="sample_commit",
            capture_bits=tree["capture_bits"],
            min_commit_setup_rt=tree["min_commit_setup_rt"],
            commit_skew_gt=2 * tree["commit_skew_rt"],
        )
    if osc:
        spec = read(out / "osc.json")
        period = tree["source"]["period_gt"]
        _check(
            period == spec["period_gt"] == osc["period_gt"]
            and all(spec[k] == osc[k] for k in ("root", "run", "clock", "half_rt")),
            "oscillator does not match the physical root",
        )
        _check(
            (spec.get("mode") == "aperture") == aperture and (spec.get("mode") == "mixed") == mixed,
            "clock test uses the wrong receiver type",
        )
        if aperture:
            minimum = max(
                18, tree["last_close_rt"] + 8, (extracted["delay_rt"] + 19) // 2
            )
        else:
            minimum = tree["min_half_rt"]
            result["feedback_setup_slack_rt"] = tree["setup_slack_rt"]
        _check(period >= 4 * minimum, "negative clock timing margin")
        result.update(
            oscillator_gt=period,
            minimum_oscillator_gt=4 * minimum,
            period_slack_gt=period - 4 * minimum,
        )
    return result


def _bindings(out):
    """Only bind inputs, proof targets and machines used during fabrication.
    Rendered pages and release state legitimately change between phases."""
    roots = (
        "input.sv",
        "recipe.json",
        "constraints.json",
        "wallclock-model.json",
        "process.json",
        "netlist.json",
        "program-rom.json",
        "layout.json",
        "floorplan.json",
        "physical.json",
        "library.json",
        "incremental.json",
        "submitted-cell.json",
        "pin-map.json",
        "osc.json",
        "cold-program.json",
        "lab.json",
        "vectors.json",
        "states.json",
        "memory.json",
        "image.hex",
        "workload.csv",
        "test.txt",
        "place.mcfunction",
        "route.json",
        "trace.csv",
        "memory-models.v",
        "io-package.json",
    )
    files = {name: digest(out / name) for name in roots if (out / name).is_file()}
    if (out / "domains.json").is_file() and read(out / "domains.json").get(
        "format") == "minechip/hybrid-domains-2":
        files["domains.json"] = digest(out / "domains.json")
    folders = ("formal", "masters", "phase", "socket-formal", "firmware", "reuse", "pipeline", "banks")
    if (out / "io-package.json").is_file():
        folders += ("bare",)
    for folder in folders:
        for item in sorted((out / folder).rglob("*")):
            if item.is_file() and item.suffix not in (".log", ".html"):
                _check(
                    item.resolve().is_relative_to(out.resolve()),
                    "unbound file outside package",
                )
                files[item.relative_to(out).as_posix()] = digest(item)
    return files


def _master_views(out, layout):
    """Check the machine-consumed views against the actual master abstract.

    An external library may intentionally omit exports. Once any exchange
    view is declared, check the whole set, even if a packaging tool rewrote
    its outer checksums after accidentally combining two different libraries.
    """
    for name in sorted({inst["master"] for inst in layout["instances"]}):
        folder = out / "masters" / name
        files = read(folder / "manifest.json")["files"]
        names = [
            name + ".lef",
            name + ".lib",
            name + ".blackbox.v",
            "bom.csv",
            name + ".svg",
        ]
        if not any(k in files or (folder / k).is_file() for k in names):
            continue
        abstract, counts, blocks = macro_export._validated(folder)
        views = (
            macro_export._lef(abstract),
            macro_export._liberty(abstract),
            macro_export._verilog(abstract),
            macro_export._bom(counts),
            macro_export._svg(abstract, counts, blocks),
        )
        for rel, body in zip(names, views, strict=True):
            _check(
                rel in files and (folder / rel).read_bytes() == body.encode("utf8"),
                f"macro view differs from the physical abstract: {name}/{rel}",
            )


def implementation(out, r, layout, recipe, *, derive=False, legacy_unsealed=False,
                   reprove_socket=False):
    """Recompute the physical contract without running Java or trusting a receipt."""
    _check(layout["top"] == r["top"] == recipe["top"], "wrong top module")
    _check(
        recipe["display"] == ("display" in layout),
        "recipe display option differs from layout",
    )
    plan = floorplan(out, layout, derive=derive, legacy_unsealed=legacy_unsealed)
    frame = layout.get("routing_frame")
    if frame is not None or r["core"].get("frame", {}).get("origin") is not None:
        route = read(out / "route.json")
        _check(isinstance(frame, dict) and frame == r["core"].get("frame") == route.get("frame")
               and frame.get("grid") == route["grid"], "routing frame binding differs")
        _routing_frame(layout, frame)
    size = plan["size"]
    area = size[0] * size[2]
    _check(
        size == r["size"] and area == r["area"] and r["volume"] == area * size[1],
        "wrong die measurements",
    )
    _check(
        r["clock"] == layout["clock"]
        and r["registers"] == len(layout["registers"])
        and r["stages"] == len(layout["stages"]) - 1
        and r["vias"] == len(layout["vias"]),
        "reported clocks, stages or via counts differ",
    )
    bounds = None
    if layout.get("program_rom", {}).get("socket"):
        from .. import socket_proof
        bounds = socket_proof.all_masks(layout, r)
    extractor = lvs.Extractor(layout)
    actual = extractor.extract()
    if "interconnect" in r or r["core"].get("local_routes", {}).get("topology") == "mesh":
        _check(r.get("interconnect") == actual.interconnect,
               "physical routing census differs from the independent extraction")
    stats = _plain(actual.stats)
    for key in ("area", "volume", "size", "blocks", "stages", "delay_rt"):
        _check(r["core"].get(key) == r[key], "selected core summary differs: " + key)
    if layout.get("instances") or "timing" in plan:
        _check(
            plan.get("timing")
            == {"period_rt": (r["period_gt"] + 1) // 2, "read_rt": stats["delay_rt"]},
            "floorplan timing differs from extracted layout",
        )
    if layout.get("instances"):
        _check(
            r["macro_instances"] == len(layout["instances"])
            and r["masters"] == len({i["master"] for i in layout["instances"]})
            and r["core_box"] == layout["core"]
            and r["die"] == layout["die"]
            and read(out / "netlist.json")["instances"] == layout["instances"],
            "hierarchy summary or macro bindings differ",
        )
    g = _plain(actual.graph)
    _check(
        g.get("initial_state", {}) == r["formal"].get("initial_state", {}),
        "power-on state differs from initial RTL contract",
    )
    _check(
        g == read(out / "physical.json"),
        "extraction disagrees with saved physical graph",
    )
    graph_sha = hashlib.sha256(
        json.dumps(
            [
                actual.graph[k]
                for k in ("inputs", "outputs", "state", "next", "clock", "nodes")
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    _check(
        graph_sha == r["formal"]["physical_graph_sha256"],
        "miter is for a different physical graph",
    )
    _commands(out, layout)
    pins = padcheck.verify(layout, actual) if layout.get("pads") else None
    if pins is not None:
        # Early reports had neither a summary nor a pin-map export. The
        # physical pin audit still runs and is bound to the frozen contract.
        modern = "source_manifest_sha256" in r["formal"]
        if modern or "pads" in r or (out / "pin-map.json").is_file():
            _check(
                (out / "pin-map.json").is_file()
                and _plain(pins) == read(out / "pin-map.json"),
                "pad report differs from extracted connections",
            )
            _check(
                r.get("pads") == _plain({k: v for k, v in pins.items() if k != "pins"}),
                "report pad summary differs from effective pin map",
            )
    else:
        _check(
            not r.get("pads") and not (out / "pin-map.json").exists(),
            "missing physical pad assignments",
        )
    body = macrocheck.verify(out, layout) if layout.get("instances") else None
    if body:
        _master_views(out, layout)
    timing = _timing(out, layout, r, stats)
    physical = recipe.get("physical", {})
    span = physical.get("input_span")
    clock_span = physical.get("clock_span")
    expected_rails = {}
    if span is not None:
        # The fixed wall bank extends ten blocks west. A shorter line has
        # its own launch contact under the bank and a small isolated buffer.
        _check(type(span) is int and 7 <= span <= 256, "invalid input span")
        west = -12 if g["clock"] and span < 10 else -span
        _check(
            bool(g["inputs"]) and physical["io"] in ("rail", "pads")
            and all(layout["inputs"][k][0] == west for k in g["inputs"]),
            "declared input span differs from actual contacts",
        )
        if physical["io"] == "rail":
            expected_rails.update(dict.fromkeys(g["inputs"], span))
    if clock_span is not None:
        from ..verify.clockline import guard as clock_guard
        line = physical.get("clock_line") or physical["io"]
        _check(
            type(clock_span) is int and 7 <= clock_span <= 256
            and physical.get("clock_line") in (None, "pads", "rail")
            and physical.get("io") in ("pads", "rail")
            and layout.get("clock_link") == dict(span=clock_span, line=line)
            and (
                bool(layout.get("oscillator")) and physical.get("clock_source") == "ring"
                and physical.get("io") == "pads" and r["core"]["topology"] == "grid"
                or not layout.get("oscillator") and physical.get("clock_source") in ("external", "auto")
                and r["core"]["topology"] == ("grid" if layout.get("format") == "weave/3" else "matrix")
            ),
            "declared clock span differs from the clock source or fork",
        )
        if layout.get("oscillator"):
            route = read(out / "route.json")
            if "clock_link" in route:
                _check(
                    route["clock_link"] == dict(span=clock_span, line=line, cycle=physical["cycle"]),
                    "clock trunk checkpoint differs from the active route",
                )
        timing["clock_check"] = clock_guard(extractor, actual, timing["sample_gt"])
        if line == "rail":
            expected_rails[g["clock"]] = clock_span
    else:
        _check(not layout.get("clock_link") and physical.get("clock_line") is None, "unexpected clock trunk")
    if extractor.rail_links:
        from .fast_trunk import spans
        expected_rails.update(spans(extractor, physical))
    _check(set(extractor.rail_links) == expected_rails.keys(), "partial rail coverage")
    if expected_rails:
        from ..verify.fastline import guard
        timing["rail_check"] = guard(extractor, timing["sample_gt"], expected_rails)
    if extractor.bulb_reads and not layout.get("near_banks"):
        from ..verify.bulb import check_window
        timing["gate_check"] = check_window(layout, actual, timing["sample_gt"])
    from ..synth import wallclock
    prediction = wallclock.replay(out, layout, actual, recipe, r)
    budgets = constraints.verify(
        out,
        recipe,
        r,
        dict(
            area=area,
            volume=area * size[1],
            delay_rt=stats["delay_rt"],
            blocks=len(layout["blocks"]),
            period_gt=timing.get("oscillator_gt"),
            peak_per_gt=prediction["peak_per_gt"] if prediction else None,
        ),
        plan["die"],
    )
    clock_preflight.verify(out, layout, r, recipe, extractor, stats)
    if layout.get("near_banks"):
        from ..synth import near_flow
        _check(r.get("storage_boundaries") == near_flow.boundaries(out,layout,extractor=extractor),
               "storage boundary certificates differ from the re-extracted board")
    contract = {
        "top": r["top"],
        "die": plan["die"],
        "core": plan["core"],
        "size": size,
        "area": area,
        "volume": area * size[1],
        "blocks": len(layout["blocks"]),
        "dust": actual.stats["materials"].get("redstone_wire", 0),
        "pads": {k: v for k, v in pins.items() if k != "pins"} if pins else None,
        "macros": {k: v for k, v in body.items() if k != "detail"} if body else None,
        "drc": "PASS",
        "lvs": "PASS",
        "timing": timing,
        "physical_graph_sha256": graph_sha,
        "formal": {
            k: r["formal"][k]
            for k in (
                "status",
                "checked_bits",
                "scope",
                "assumptions",
                "rtl_sha256",
                "miter_sha256",
            )
        },
        "samples_per_load": r["vectors"] + int(r.get("return_to_initial", r["return_to_zero"])),
        "bindings": _bindings(out),
    }
    if prediction is not None:
        contract["wallclock"] = prediction
    if ("domains.json" in contract["bindings"] or
            r.get("domains", {}).get("format") == "minechip/hybrid-domains-2"):
        from . import hybrid_census

        domains = read(out / "domains.json")
        _check("domains.json" in contract["bindings"] and domains == r.get("domains")
               and domains.get("mode") in ("binary", "mixed")
               and (domains["mode"] == "mixed") == bool(extractor.hybrid_rom),
               "declared domains differ from installed voltage channels")
        if extractor.hybrid_rom:
            port = domains["read_port"]
            physical_groups = [list(c.bits) for c in extractor.hybrid_rom.channels]
            _check(port["strength_groups"] == physical_groups and port["eligible"] is True
                   and port["depth"] == extractor.hybrid_rom.depth
                   and port["lanes"] == len(physical_groups)
                   and port["tail"] == extractor.hybrid_rom.width % 4,
                   "unbound or incomplete voltage grouping")
            contract["hybrid_census"] = hybrid_census.audit(extractor, actual)
    if ("io_package" in layout or "io_package" in recipe or "io_package" in r
            or (out / "io-package.json").exists()):
        from ..synth.package_flow import audit_contract

        contract["io_package"] = audit_contract(out, layout, recipe, r)
    if "pipeline" in recipe or "pipeline" in r or "latency" in r["formal"] or (out / "pipeline").exists():
        from ..synth import pipeline
        contract["pipeline"] = pipeline.audit(out, r, recipe, actual.graph)
    if "cell" in recipe.get("physical", {}) or "cell_sha256" in r.get("core", {}) or (out / "submitted-cell.json").exists():
        from ..verify import community
        contract["submitted_cell"] = community.audit(out, layout, r, recipe)
    if "reuse" in recipe or "incremental" in r or (out / "incremental.json").exists() or (out / "reuse").exists():
        from ..pnr.incremental import audit
        contract["incremental"] = audit(out, layout, r, recipe)
    if budgets is not None:
        contract["constraints"] = budgets
    panel = _lamp_panel(layout, recipe, pins)
    if panel is not None:
        contract["lamp_panel"] = panel
    if layout.get("distributed_io") or r["core"].get("distributed_io"):
        _check(
            layout.get("distributed_io") is True and r["core"].get("distributed_io") is True
            and read(out / "route.json").get("distributed_io") is True
            and not recipe["display"] and not layout.get("operator_panel") and panel is None
            and not stats["materials"].get("redstone_lamp") and pins
            and pins["outputs"] == len(layout["outputs"])
            and all(pin.get("device") == "repeater" for pin in pins["pins"]
                    if pin["kind"] == "output"),
            "bare die must have verified local contacts and no display",
        )
        contract["distributed_io"] = True
        if "die_shape" in r["core"] or read(out / "route.json").get("stacked"):
            from ..pnr import die_shape

            actual_shape = die_shape.from_layout(layout)
            _check(
                r["core"].get("die_shape") == actual_shape
                and r["core"].get("shape_penalty") == die_shape.penalty(actual_shape),
                "die shape disagrees with physical blocks",
            )
            contract["die_shape"] = actual_shape
    if (out / "input.sv").is_file() or (out / "phase").exists():
        from .phase_proof import audit_project

        binding = audit_project(out, recipe, replay=derive or not (out / "signoff.json").exists())
        if binding is not None:
            contract["phase"] = binding
    from .. import program_bus
    program = program_bus.audit(out, layout, contract.get("phase"), extractor, actual,
                                reprove=reprove_socket)
    if program is not None:
        if "strength" in program:
            _check(r.get("strength_proof") == program["strength"],
                   "strength endpoint certificate differs from the signed report")
        if bounds is not None:
            program["all_masks_timing"] = bounds
        if layout["program_rom"].get("direct"):
            # The same two proofs and clock envelope are required during
            # offline preflight, before Java or archive creation is possible.
            _direct_socket(contract, program)
        contract["program_rom"] = program
    return contract


def _direct_socket(contract, program):
    socket = program["socket"]
    files = contract["bindings"]
    board = contract["formal"]
    envelope = program["all_masks_timing"]
    has_assembly = socket["assembly_sha256"] is not None
    from ..pnr.program_rom import Shape
    shape = Shape(program["address_pins"], program["data_pins"])
    from .socket_proof import hold_safe
    _check(
        socket["format"] == "minechip/direct-socket-1"
        and socket["top"] == contract["top"]
        and board["status"] == socket["status"] == "PROVED"
        and socket["rtl_sha256"] == board["rtl_sha256"]
        and socket["checked_bits"] == board["checked_bits"] + shape.address_bits
        and socket["address_bits"] == shape.address_bits and program["depth"] == shape.depth
        and socket["free_instruction_bits"] == shape.width == program["width"]
        and program["read_bits"] == envelope["contacts"] == shape.contacts
        and envelope["skew_rt"] == 0 and hold_safe(envelope)
        and socket["cpu_sha256"] == files["firmware/socket/gold.json"]
        and socket["program_sha256"] == files["firmware/program.hex"] == program["program_sha256"]
        and socket["binary_sha256"] == files["firmware/program.bin"]
        and socket["assembly_sha256"] == files.get("firmware/boot.S")
        and has_assembly == ("firmware/boot.lst" in files) == (program["assembly"] == "PASS"),
        "direct instruction socket and board signoff differ",
    )


def direct_readback(contract, verification):
    """Bind all saved cells and every live Java read to the actual source proof."""
    program = contract["program_rom"]
    socket = program["socket"]
    saved = verification["program_readback"]
    clock = verification["clock"]
    observed = clock["program_rom"]
    _check(
        verification["program_rom"] == program
        and saved["status"] == observed["status"] == "PASS"
        and saved["archive_sha256"] == verification["archive"]["sha256"]
        and saved["pin_map_sha256"] == contract["bindings"]["program-rom.json"]
        and saved["hex_sha256"] == observed["program_sha256"] == socket["program_sha256"]
        and saved["binary_sha256"] == socket["binary_sha256"]
        and saved["assembly"] == program["assembly"]
        and saved["assembly_sha256"] == socket["assembly_sha256"]
        and saved["mask_torches"] == program["mask_torches"]
        and saved["word_count"] == program["depth"]
        and saved["width"] == program["width"]
        and observed["samples"] == clock["edges"],
        "direct instruction socket, source, Java reads or saved mask differ",
    )


def preflight(out, *, derive=False):
    """Physical signoff including a replay of the independent SMT proof."""
    from minechip import verify as verify_v2

    out = Path(out)
    r, layout, recipe = (
        verify_v2._read(out / name)
        for name in ("report.json", "layout.json", "recipe.json")
    )
    contract = implementation(out, r, layout, recipe, derive=derive)
    with TemporaryDirectory(prefix="rededa-closure-") as temp:
        verify_v2._proof(out, r, layout, recipe, Path(temp), False)
    program_info = dict(r, game={"vectors_per_run": contract["samples_per_load"]})
    tests = verify_v2._program(out, program_info, layout)
    _check(
        bool(layout.get("memories")) == (out / "cold-program.json").is_file(),
        "missing or unexpected cold reload program",
    )
    if layout.get("memories"):
        verify_v2._cold_plan(out, r, layout, tests)
    return contract


def gate(out, *, derive=False):
    out = Path(out)
    contract = preflight(out, derive=derive)
    path = out / "signoff.json"
    if path.exists():
        _check(
            read(path) == contract,
            "frozen signoff has changed. Recompile in a fresh directory",
        )
    else:
        dump(path, contract)
    return contract


def publish(out, contract, *, verification=None):
    """Only an independently re-read archive can be designated CLOSED."""
    out = Path(out)
    r = read(out / "report.json")
    result = dict(
        format="rededa/closure-1",
        status="LAYOUT_PROVED" if contract["pads"] else "LOCAL_TERMINALS",
        **{k: v for k, v in contract.items() if k != "bindings"},
        signoff_sha256=digest(out / "signoff.json"),
        game=r["game"]["status"],
    )
    if verification is not None:
        _check(
            verification["physical_graph_sha256"] == contract["physical_graph_sha256"]
            and verification["status"] == "PASS"
            and result["game"] == "PASS",
            "archive is not verified",
        )
        _check(
            verification["samples"] == contract["samples_per_load"],
            "test count changed",
        )
        _check(
            contract["pads"] and contract["pads"]["status"] == "PASS",
            "a full chip needs package pads",
        )
        result.update(
            status="CLOSED",
            archive_sha256=verification["archive"]["sha256"],
            snapshot_sha256=verification["snapshot_sha256"],
            loads=len(verification["runs"]),
            sampled_vectors=len(verification["runs"]) * verification["samples"],
            clock=verification.get("clock"),
            cold_reload=verification.get("cold_reload"),
            retention=verification.get("retention"),
        )
        if contract.get("program_rom"):
            rom = verification["program_readback"]
            if contract["program_rom"].get("socket", {}).get("format") == "minechip/direct-socket-1":
                direct_readback(contract, verification)
            _check(rom["hex_sha256"] == contract["program_rom"]["program_sha256"]
                   and rom["mask_torches"] == contract["program_rom"]["mask_torches"],
                   "ROM readback differs from signoff")
            result["program_readback"] = {k:v for k,v in rom.items() if k != "words"}
    elif result["game"] == "FAILED":
        result["status"] = "FAILED"
    if (out / "memory.json").is_file() or (contract.get("macros") or {}).get(
        "state_bits", 0
    ) > (contract.get("macros") or {}).get("peripheral_bits", 0):
        from .. import coverage

        data = coverage.analyze(out, mode="game" if verification else "offline")
        dump(out / "coverage.json", data)
        result["memory_coverage"] = dict(mode=data["mode"], **data["summary"])
    dump(out / "closure.json", result)
    return result


def certify(out, *, installed=False, reprove=False):
    from minechip import verify as verify_v2

    out = Path(out)
    c = gate(out, derive=True)
    r = read(out / "report.json")
    if r["game"]["status"] == "PASS" and c["pads"]:
        checked = verify_v2.verify(
            out, installed=installed, reprove=reprove, _publishing=True
        )
        return publish(out, c, verification=checked)
    return publish(out, c)
