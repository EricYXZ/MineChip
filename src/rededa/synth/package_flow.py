"""Build an offline coplanar package from a frozen routed die.

The destination contains its own RTL archive, physical graph, both proof
traces, construction order and Java exports. Its bare/ directory holds
the signed inputs and proofs needed to regenerate the package. Measurements
of the original die never become measurements of the package.

The route checkpoint retains the original integer channel choices and
binds the deterministic post-route operation. Use resume(route, dest) to
rebuild both parts, or verify(project) to replay signoffs and exports.

Command line examples, requiring no Java process or external libraries:

    python -m rededa.synth.package_flow build bare-project finished-project
    python -m rededa.synth.package_flow verify finished-project
    python -m rededa.synth.package_flow resume finished-project/route.json replay
"""

from __future__ import annotations

from pathlib import Path
import shutil
import time
from types import SimpleNamespace

from ..export import dump, emission
from ..pnr import die_shape, io_package, patterns
from ..verify import closure, hybrid_package, lvs, padcheck, redproof, socket_proof
from ..verify.qualify import read

FORMAT = "minechip/package-flow-1"


class UnsupportedPackage(ValueError):
    """Only an explicit front-end or physical-interface mismatch may be skipped."""


def _check(condition, message):
    if not condition:
        raise ValueError("I/O package: " + message)


def _paths(bare_project, dest):
    """Only the literal packaged/ child may be written under a frozen project."""
    raw_src, raw_out = Path(bare_project).absolute(), Path(dest).absolute()
    src, out = raw_src.resolve(), raw_out.resolve()
    if raw_out == raw_src / "packaged":
        _check(
            raw_out.name == "packaged" and raw_src == src and raw_out == out
            and out == src / "packaged"
            and not any(
                p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                for p in (raw_out, *raw_out.parents)
            ),
            "redirected packaged destination",
        )
        _check(not (src.parent / "io-package.json").exists(), "cannot nest into a signed snapshot")
    else:
        _check(
            not raw_out.is_relative_to(raw_src) and not raw_src.is_relative_to(raw_out)
            and not out.is_relative_to(src) and not src.is_relative_to(out),
            "overlapping projects",
        )
    _check(not out.exists() or out.is_dir() and not any(out.iterdir()), "destination must be empty")
    return src, out


def _interface(src):
    """Check actual backend capabilities without dispatching on any RTL identifier."""
    recipe, seal = read(src / "recipe.json"), read(src / "closure.json")
    if "io_package" in recipe:
        raise UnsupportedPackage("already a packaged project")
    if recipe.get("frontend") != "native" or recipe.get("proof_engine") != "redproof-native":
        raise UnsupportedPackage("native RTL and RedProof source archive required")
    if seal.get("status") == "LOCAL_TERMINALS":
        raise UnsupportedPackage("no signed external pad interface")
    if "pipeline" in recipe or "reuse" in recipe:
        raise UnsupportedPackage("pipeline or incremental placement has its own checkpoint contract")
    physical = recipe.get("physical", {})
    if physical.get("macro") in ("rom", "sram"):
        raise UnsupportedPackage("standalone array programming interface")
    if physical.get("lamp_panel"):
        raise UnsupportedPackage("explicit multi-row display panel requires its original pin matrix")
    if physical.get("input_span") is not None or physical.get("clock_span") is not None:
        raise UnsupportedPackage("explicit fixed-span trunk must retain its original endpoint")


def _parent(folder):
    """Require existing signoff before calling the ordinary gate on a source."""
    _check(not folder.is_symlink(), "redirected bare project")
    for name in ("layout.json", "signoff.json", "closure.json", "report.json", "recipe.json"):
        path = folder / name
        _check(path.is_file() and not path.is_symlink(), "missing or redirected " + name)
    signed = read(folder / "signoff.json")
    receipt = read(folder / "closure.json")
    _check(
        receipt.get("status") in ("LAYOUT_PROVED", "CLOSED")
        and receipt.get("signoff_sha256") == closure.digest(folder / "signoff.json")
        and receipt.get("physical_graph_sha256") == signed["physical_graph_sha256"]
        and signed.get("formal", {}).get("status") == "PROVED"
        and "io_package" not in signed
        and "io-package.json" not in signed["bindings"]
        and not (folder / "io-package.json").exists(),
        "expected a signed, unpackaged die",
    )
    _check(closure._bindings(folder) == signed["bindings"], "bare evidence changed")
    return signed


def _copy_file(src, dest, relative):
    source = src / relative
    target = dest / relative
    _check(
        source.is_file() and not source.is_symlink()
        and source.resolve().is_relative_to(src.resolve())
        and target.resolve().is_relative_to(dest.resolve()),
        "unsafe project file " + relative,
    )
    target.parent.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(source, target)


def _snapshot(src, out, contract):
    """Keep the complete proof-bearing input. Only reuse source-side products."""
    snapshot = out / "bare"
    for name in (*contract["bindings"], "report.json", "signoff.json", "closure.json"):
        _check(Path(name).parts[0] != "packaged" and not (src / name).resolve().is_relative_to(out),
               "a package cannot be its own input")
        _copy_file(src, snapshot, name)
    if (src / "domains.json").is_file():
        if "domains.json" not in contract["bindings"]:
            _copy_file(src, snapshot, "domains.json")
        _check(read(snapshot / "domains.json") == read(snapshot / "report.json").get("domains"),
               "domain selection differs from the bare report")
        _copy_file(snapshot, out, "domains.json")
    previous = read(snapshot / "report.json")
    sample = previous.get("wallclock", {}).get("measurement")
    if sample:
        # A released parent can have an authenticated observation in
        # addition to its static model. Preserve only the supporting CSV
        # in the parent snapshot, never as a measurement of the package.
        runs = previous.get("game", {}).get("runs", ())
        name = (
            "osc-wallclock.csv" if previous.get("autonomous", {}).get("status") == "PASS"
            else f"load{len(runs) - 1}_wallclock.csv" if runs and runs[0] == "load0"
            else "reloaded_wallclock.csv"
        )
        _copy_file(src, snapshot, name)
        _check(closure.digest(snapshot / name) == sample["sha256"], "changed bare timing trace")
    _check(_parent(snapshot) == contract, "bare project changed while copying")
    sources = {
        "input.sv", "process.json", "netlist.json", "constraints.json", "wallclock-model.json",
        "states.json", "vectors.json", "trace.csv", "firmware/boot.S", "firmware/boot.lst",
        "library.json", "memory-models.v", "cold-program.json",
    }
    folders = ("formal/rtl/", "formal/gold", "formal/ref_gold", "phase/", "banks/", "masters/")
    for name in contract["bindings"]:
        if name in sources or name.startswith(folders):
            _copy_file(snapshot, out, name)
        if name.startswith("masters/") and name.endswith("/manifest.json") and len(Path(name).parts) == 3:
            # A frozen master's own manifest can also bind its browser
            # view, which is normally outside the top-level signoff set.
            for entry, digest in read(snapshot / name)["files"].items():
                relative = (Path(name).parent / entry).as_posix()
                if relative not in contract["bindings"]:
                    _copy_file(src, snapshot, relative)
                    _check(closure.digest(snapshot / relative) == digest, "master view changed")
                    _copy_file(snapshot, out, relative)


def _binding(folder, layout, contract):
    meta = layout["io_package"]
    return dict(
        format=FORMAT,
        parent_signoff_sha256=closure.digest(folder / "signoff.json"),
        parent_layout_sha256=contract["bindings"]["layout.json"],
        parent_route_sha256=contract["bindings"].get("route.json"),
        parent_graph_sha256=contract["physical_graph_sha256"],
        bare_sha256=meta["bare_sha256"],
        package_sha256=io_package._hash(meta),
        **({"domains_sha256": closure.digest(folder / "domains.json")}
           if (folder / "domains.json").is_file() else {}),
    )


def _record(bare, layout, binding):
    meta = layout["io_package"]
    return dict(
        **binding,
        audit=hybrid_package.audit(bare, layout),
        bare=meta["bare"],
        finished=meta["finished"],
        functional_blocks=meta["functional_blocks"],
        frame_blocks=meta["frame_blocks"],
        **({"phase": meta["phase"]} if "phase" in meta else {}),
        **({"service_window": meta["service_window"]} if "service_window" in meta else {}),
    )


def audit_contract(out, layout, recipe, report):
    """Independently re-extract both geometries on every package signoff."""
    _check(layout.get("io_package", {}).get("format") == io_package.FORMAT, "absent package")
    folder = Path(out) / "bare"
    contract = _parent(folder)
    bare = read(folder / "layout.json")
    _check(io_package.restore(layout) == bare, "not an exact reversible overlay")
    binding = _binding(folder, layout, contract)
    _check(recipe == dict(read(folder / "recipe.json"), io_package=binding), "recipe mismatch")
    if "domains_sha256" in binding or (out / "domains.json").exists():
        _check(binding.get("domains_sha256") == closure.digest(out / "domains.json")
               and read(out / "domains.json") == report.get("domains")
               == read(folder / "report.json").get("domains"), "domain policy changed")
    if "route.json" in contract["bindings"]:
        expected = dict(read(folder / "route.json"), io_package=binding)
        _check(read(out / "route.json") == expected, "package checkpoint changed")
    else:
        _check(not (out / "route.json").exists(), "unexpected route checkpoint")
    for name in ("input.sv", "netlist.json", "vectors.json", "states.json", "process.json",
                 "formal/gold.json", "formal/rtl/manifest.json", "wallclock-model.json"):
        if name in contract["bindings"]:
            _check(closure.digest(out / name) == contract["bindings"][name], "changed " + name)
    record = _record(bare, layout, binding)
    _check(
        read(out / "io-package.json") == record == report.get("io_package")
        and record["audit"]["packaged_delay_rt"] == report["delay_rt"]
        and record["audit"]["bare_delay_rt"] == read(folder / "report.json")["delay_rt"],
        "physical package report differs",
    )
    if recipe.get("display"):
        from ..verify.evidence_audit import required_chunks

        def footprint(target):
            return set(required_chunks((target / "place.mcfunction").read_text(encoding="utf8").splitlines()))

        _check(footprint(out) <= footprint(folder), "display acquires additional loaded chunks")
    return record


def _prove(out, previous, graph, timeout_ms):
    """Reuse the signed reference, recompute all physical and resolution fields."""
    folder = out / "formal"
    _check(previous["proof_engine"] == "redproof-native", "native RedProof reference required")
    start = time.perf_counter()
    trial = redproof.prove(
        folder / "gold.json", graph, folder, top=previous["top"],
        timeout_ms=timeout_ms, lemmas=True,
    )
    # closure.preflight independently rebuilds the reference from compilation
    # units and replays the new proof. No old proof trace is installed here.
    source_keys = (
        "proof_engine", "reference_engine", "reference", "state_aliases",
        "source_manifest_sha256", "reference_json_sha256", "reference_recipe_sha256",
        "rtl_sha256", "partition_bits",
    )
    result = {k: previous[k] for k in source_keys if k in previous}
    result.update(trial)
    result.update(
        timeout_ms=timeout_ms, solver_ms=trial["elapsed_ms"],
        elapsed_ms=round((time.perf_counter() - start) * 1000, 3),
    )
    dump(folder / "equivalence.json", result)
    _check(result["status"] == "PROVED", "closed proof " + str(result.get("reason", result["status"])))
    return result


def _envelope(layout):
    """Populate every mask arc, including the complementary strength references."""
    info = layout["program_rom"]
    blocks = lvs.layout_blocks(layout)
    if info.get("hex"):
        from ..verify import hybrid_rom

        for point in hybrid_rom.inspect(layout, blocks).contacts:
            blocks[point] = "composter[level=0]"
    for _, _, point in socket_proof.mask_positions(info):
        _check(blocks.get(point) in (None, "redstone_torch"), "occupied program bit")
        blocks[point] = "redstone_torch"
    return socket_proof.bounds(lvs.Extractor(layout, blocks).extract().stats, info)


def _report(out, layout, extractor, actual, record, timeout_ms):
    from . import near_flow, optimize, wallclock
    from ..verify.cycle_activity import predict_layout

    old = read(out / "bare/report.json")
    report = {k: old[k] for k in (
        "top", "engine", "format", "objective", "timing_scope", "vectors", "coverage",
        "clock_edges", "trace", "return_to_zero", "return_to_initial", "transitions", "clock",
        "pre_breakout", "domains",
    ) if k in old}
    core = dict(old["core"])
    area = layout["size"][0] * layout["size"][2]
    report.update(
        actual.stats, core=core, area=area, size=layout["size"], volume=area * layout["size"][1],
        stages=len(layout["stages"]) - 1, vias=len(layout["vias"]), registers=len(layout["registers"]),
        drc_errors=0, game={"status": "NOT_RUN"}, io_package=record,
    )
    for key in ("area", "volume", "size", "blocks", "stages", "delay_rt", "vias"):
        core[key] = report[key]
    core["active"] = report["devices"] + sum(
        report["materials"].get(k, 0) for k in ("observer", "powered_rail", "waxed_copper_bulb")
    )
    if "interconnect" in old or core.get("local_routes", {}).get("topology") == "mesh":
        report["interconnect"] = actual.interconnect
    if "die_shape" in core:
        core["die_shape"] = die_shape.from_layout(layout)
        core["shape_penalty"] = die_shape.penalty(core["die_shape"])
    if "chunk_fit" in core:
        core["chunk_fit"] = dict(core["chunk_fit"], after=record["finished"]["loaded_chunks"])
    if layout.get("instances"):
        report.update(
            die=layout["die"], core_box=layout["core"], macro_instances=len(layout["instances"]),
            masters=len({inst["master"] for inst in layout["instances"]}),
        )
    if "display" in layout:
        report["display"] = layout["display"]
    pins = padcheck.verify(layout, actual)
    dump(out / "pin-map.json", pins)
    report["pads"] = {k: v for k, v in pins.items() if k != "pins"}
    dump(out / "physical.json", actual.graph)
    report["formal"] = _prove(out, old["formal"], actual.graph, timeout_ms)
    if layout.get("near_banks"):
        report["storage_boundaries"] = near_flow.boundaries(out, layout, extractor=extractor)
    rom = layout.get("program_rom", {})
    if rom.get("socket"):
        core["socket_timing"] = _envelope(layout)
        if rom.get("direct"):
            from ..pnr import near_rom

            near_rom.prove(out, report["top"], actual, rom, timeout_ms=timeout_ms)
            if rom.get("hex"):
                from ..verify import hybrid_rom

                report["strength_proof"] = hybrid_rom.certify(layout, out / "firmware/strength")
        else:
            phase = read(out / "bare/signoff.json")["phase"]
            socket_proof.prove(out, report["top"], actual, rom, phase["socket"], timeout_ms)
    settle = max(report["delay_rt"], core.get("socket_timing", {}).get("delay_rt", 0))
    report["period_gt"] = max(64, 2 * settle + read(out / "process.json")["clock_guard_gt"] + 4)
    window = report["period_gt"]
    if layout.get("oscillator"):
        window = core["period_gt"] = layout["oscillator"]["period_gt"]
        report["autonomous"] = dict(status="NOT_RUN", period_gt=window)
        if report["cts"].get("pulse_sources"):
            report["autonomous"]["mode"] = "aperture"
    if (out / "wallclock-model.json").is_file():
        predictions = wallclock.forecast(
            predict_layout(layout, actual, window, edges=8), window, wallclock.load(out / "wallclock-model.json"),
        )
        core["wallclock"] = predictions
        report["wallclock"] = wallclock.observe(out, report, predictions)
        report["peak_per_gt"] = core["peak_per_gt"] = predictions["peak_per_gt"]
    core["score"] = optimize.score(core, report["objective"])
    return report


def _emit(out, layout, recipe, report):
    """Feed the production placement and observation writer real routed positions."""
    from .weave import generate_clock_test
    from .. import die

    def fields(row):
        return {k: tuple(v) if isinstance(v, list) and len(v) == 3 else v for k, v in row.items()}

    def registers(name):
        return {k: fields(v) for k, v in layout.get(name, {}).items()}

    rows = layout["blocks"]
    circuit = SimpleNamespace(
        inputs=[key for key in layout["inputs"] if key != layout["clock"]],
        outputs=list(layout["outputs"]), clock=layout["clock"],
        state=dict.fromkeys(layout["registers"]), cluster_report=layout.get("clusters"),
    )
    attrs = dict(layout)
    attrs.setdefault("oscillator", None)
    if layout.get("instances"):
        attrs["nets"] = {entry["name"]: entry["paths"] for entry in layout["nets"]}
    attrs.update(
        blocks={tuple(r[:3]): r[3] for r in rows},
        tags={tuple(r[:3]): r[4] for r in rows}, classes={tuple(r[:3]): r[5] for r in rows},
        events=[fields(row) for row in layout["events"]],
        registers=registers("registers"), captures=registers("captures"),
        packed=any(e["kind"] == "column" or e.get("folded") for e in layout["events"]),
        plan=SimpleNamespace(c=circuit),
    )
    program = SimpleNamespace(
        states=read(out / "states.json"),
        restore=report.get("return_to_initial", report["return_to_zero"]),
    )
    period = report["period_gt"]
    emission.chip_files(SimpleNamespace(**attrs), layout["top"], out, read(out / "vectors.json"),
                        period, program=program)
    # The production writer serializes the common fields of a new router
    # object. Retain the exact overlay, pad provenance and original die body.
    dump(out / "layout.json", layout)
    if recipe.get("display"):
        from ..export import showcase

        # Use the frozen core projection. An abstract inferred from the
        # finished assembly might classify the open beams as core material.
        scene = showcase.design(layout)
        _check(scene["stats"] == layout["display"], "inconsistent exhibition")
        place = out / "place.mcfunction"
        commands = scene.pop("commands")
        body = place.read_text(encoding="utf8")
        place.write_text("\n".join([*commands, body]), encoding="utf8")
        dump(out / "showcase.json", scene)
        dump(out / "views.json", dict(
            width=1920, height=1200, renderDistance=12, time=4500, nightVision=True,
            views=[dict(name=k, pose=v) for k, v in scene["views"].items()],
        ))
    plan = die.manifest(layout)
    if layout.get("instances"):
        from ..pnr import macrogen
        from ..verify import macrocheck

        plan["timing"] = dict(period_rt=(period + 1) // 2, read_rt=report["delay_rt"])
        dump(out / "macro-lvs.json", macrocheck.verify(out, layout))
        macrogen.bundle(out)
    dump(out / "floorplan.json", plan)
    if layout.get("oscillator"):
        oracle = patterns.Oracle(out, layout["top"], circuit)
        if report["cts"].get("pulse_sources"):
            from ..frontend.hierarchy import automatic_test

            automatic_test(out, layout, oracle, recipe["auto_edges"], recipe["auto_inputs"], report["cts"])
        else:
            generate_clock_test(out, layout, oracle, recipe["auto_edges"], recipe["auto_inputs"],
                                recipe["power_on"])
    config = read(out / "bare/lab.json")
    config.update(maxTicks=max(period * 2, 512), settleTicks=max(period * 3, 1024))
    dump(out / "lab.json", config)


def build(bare_project, dest, *, timeout_ms=600_000, phase=False):
    """Make a new, fully offline LAYOUT_PROVED project. Never replace an existing build."""
    return _build(bare_project, dest, timeout_ms=timeout_ms, phase=phase)


def automatic(project, *, timeout_ms=600_000):
    """CLI hook. Only known inapplicable interfaces are returned as UNSUPPORTED.

    A failed source audit, route, proof or export raises its original error.
    World qualification is a separate call to weave.release(result["directory"]).
    """
    try:
        # The trimmed child may move as one body inside the already loaded
        # chunks. Its independently restored bare snapshot stays unchanged.
        result = build(project, Path(project) / "packaged", timeout_ms=timeout_ms, phase=True)
    except UnsupportedPackage as exc:
        return dict(status="UNSUPPORTED", reason=str(exc))
    return dict(result, status=result["closure"]["status"])


def _build(bare_project, dest, *, timeout_ms, checkpoint=None, phase=False):
    from . import constraints
    from ..export import delivery

    start = time.perf_counter()
    src, out = _paths(bare_project, dest)
    _check(type(timeout_ms) is int and timeout_ms > 0, "positive proof budget required")
    _interface(src)
    contract = _parent(src)
    _check(closure.gate(src) == contract, "bare preflight changed")
    out.mkdir(exist_ok=True, parents=True)
    _snapshot(src, out, contract)
    folder = out / "bare"
    bare = read(folder / "layout.json")
    if checkpoint is None:
        layout = io_package.package(bare, phase=phase)
    else:
        # Use the actual signed choices on resume. A future improvement in
        # tie breaking or hinge orientation may legitimately choose a
        # different perimeter for a new build of exactly the same die.
        layout = read(checkpoint / "layout.json")
        _check(io_package.restore(layout) == bare, "checkpoint and original material differ")
        _check(
            io_package._hash(layout) == read(checkpoint / "io-package.json")["audit"]["packaged_sha256"],
            "checkpoint material changed during replay",
        )
    dump(out / "layout.json", layout)
    binding = _binding(folder, layout, contract)
    recipe = dict(read(folder / "recipe.json"), io_package=binding)
    dump(out / "recipe.json", recipe)
    if "route.json" in contract["bindings"]:
        dump(out / "route.json", dict(read(folder / "route.json"), io_package=binding))
    record = _record(bare, layout, binding)
    dump(out / "io-package.json", record)
    del bare
    extractor = lvs.Extractor(layout)
    actual = extractor.extract()
    report = _report(out, layout, extractor, actual, record, timeout_ms)
    del extractor, actual
    _emit(out, layout, recipe, report)
    report["elapsed_s"] = round(time.perf_counter() - start, 3)
    constraints.finish(out, report, read(out / "constraints.json"))
    del layout
    receipt = closure.publish(out, closure.gate(out))
    _check(receipt["status"] == "LAYOUT_PROVED", "package lacks verified external pads")
    artifacts = delivery.export(out)
    delivery.audit(out)
    from minechip.paths import desktop_mode

    if not desktop_mode() and not report["core"].get("distributed_io"):
        from ..export import inspector, macro_view

        # The generic emission pass saw a transient object before the
        # package header and exact original core envelope were restored.
        macro_view.render(out)
        inspector.render(out)
    _check(_parent(src) == contract, "bare evidence changed during post-route signoff")
    return dict(directory=out, report=report, closure=receipt, implementation=artifacts)


def verify(project):
    """Check both independent physical signoffs and every delivered structure."""
    from ..export import delivery

    out = Path(project)
    signed = _parent(out / "bare")
    _check(closure.gate(out / "bare") == signed, "parent replay differs")
    _check((out / "signoff.json").is_file(), "missing package signoff")
    contract = closure.gate(out)
    receipt = read(out / "closure.json")
    _check(
        receipt.get("signoff_sha256") == closure.digest(out / "signoff.json")
        and receipt.get("status") in ("LAYOUT_PROVED", "CLOSED")
        and contract["io_package"] == receipt.get("io_package"),
        "package receipt mismatch",
    )
    if receipt["status"] == "CLOSED":
        from minechip import verify as archive

        archive.verify(out)
    else:
        _check(receipt.get("game") == read(out / "report.json")["game"]["status"],
               "package release state mismatch")
    delivery.audit(out)
    return contract


def resume(route, dest, *, timeout_ms=600_000):
    """Reapply the signed perimeter policy to the archived signed channel placement."""
    route = Path(route)
    _check(route.name == "route.json" and not route.is_symlink(), "expected package route.json")
    contract = verify(route.parent)
    _check(closure.digest(route) == contract["bindings"]["route.json"], "wrong checkpoint")
    result = _build(route.parent / "bare", dest, timeout_ms=timeout_ms, checkpoint=route.parent)
    _check(
        result["closure"]["io_package"] == contract["io_package"]
        and result["closure"]["physical_graph_sha256"] == contract["physical_graph_sha256"],
        "non-reproducible package checkpoint",
    )
    return result


def main(argv=None):
    """Print the two physical envelopes and the new proof, never a projected speedup."""
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="action", required=True)
    for name, source in (("build", "bare-project"), ("resume", "route.json")):
        command = commands.add_parser(name)
        command.add_argument("source", metavar=source, type=Path)
        command.add_argument("dest", type=Path)
        command.add_argument("--timeout-ms", type=int, default=600_000)
        if name == "build":
            command.add_argument(
                "--phase", action="store_true",
                help="try a rigid world shift with fewer loaded chunks after pin routing",
            )
    commands.add_parser("verify").add_argument("project", type=Path)
    args = parser.parse_args(argv)
    if args.action == "verify":
        verify(args.project)
        record = read(args.project / "closure.json")
    else:
        operation = build if args.action == "build" else resume
        options = dict(phase=args.phase) if args.action == "build" else {}
        record = operation(args.source, args.dest, timeout_ms=args.timeout_ms, **options)["closure"]
    summary = {k: record[k] for k in (
        "status", "top", "signoff_sha256", "lvs", "timing", "formal", "io_package",
    )}
    if "program_rom" in record:
        summary["socket"] = record["program_rom"].get("socket")
    print(json.dumps(summary, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
