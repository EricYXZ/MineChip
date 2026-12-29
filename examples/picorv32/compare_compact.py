"""Recount signed layouts, matched render selections and optional ABBA trials.

Run after both MineChip releases. This is an additional comparison, not a
replacement for "minechip verify --rtl" on each published board.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from math import prod
from pathlib import Path
import re

from minechip.paths import ROOT
from rededa import checkpoint, clockaudit, fabric, negotiated, qualify
from rededa.pnr import compact_route, terrace
from rededa.synth.wallclock import _sprint

from . import build, simulate
from . import qualify as firmware_checks
from . import firmware


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def digest(doc):
    encoded = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf8")
    return hashlib.sha256(encoded).hexdigest()


def placement_digest(raw):
    """Hold both routing planes, every tap, placement and logic option fixed."""
    return digest({k: v for k, v in raw.items() if k not in (
        "fast_trunk", "return_path", "wall_budget"
    )})


def route(out, report):
    """Recreate the schedule and count the two horizontal planes separately."""
    raw = checkpoint.settings(out / "route.json")
    if raw["schedule"] == "clustered":
        return clustered_route(out, report, raw)
    c = fabric.cover(simulate.graph(), raw["mapper"], 6)
    require(json.loads(json.dumps(c.as_dict())) == read(out / "netlist.json"), "netlist changed")
    plan = fabric.plan(c, raw["schedule"])
    pack = negotiated.Packed(
        plan, *raw["grid"], padding=raw["padding"], checkpoint=raw, lamp_panel="4x6"
    )
    pack.validate()
    terrace.clear(pack, replay=True)
    require(list(pack.grid) == report["core"]["final_grid"], "wrong grid")
    require(
        len(c.gates) == report["core"]["gates"] and pack.plan.depth == report["stages"],
        "routed graph does not match the report",
    )
    early = pack.plan.returns
    require(
        not early or set(early) == {n for n in c.state if n.startswith("cpu.cpuregs[")},
        "unexpected register tier",
    )
    return dict(
        mapper=raw["mapper"],
        schedule=raw["schedule"],
        binding=raw["binding"],
        grid=list(pack.grid),
        gates=len(c.gates),
        routing_layers=pack.plan.depth,
        early_bits=len(early),
        early_layer=min(early.values(), default=None),
        rails=len(pack.keys),
        wire_steps=compact_route._steps(pack),
    )


def clustered_route(out, report, raw):
    """Reconstruct both independently routed decks from the same RTL."""
    from rededa.pnr import near_rom, near_place, clustered
    from rededa.synth import storage_cut

    g = near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP, adder="auto")
    require(g is not None, "missing original program socket")
    part = storage_cut.split(g, toggles=bool(raw.get("toggles")),
                             toggle_count=max(1,len(raw.get("toggles",()))))
    c = storage_cut.map_partition(part, cover=raw.get("cluster_cover", "compact"))
    plan = clustered.schedule(c)
    pack = near_place.route(plan, raw["grid"], padding=raw["padding"], replay=raw)
    nets = read(out / "netlist.json")
    require(
        nets["format"] == "minechip/clustered-1"
        and nets["compute"] == json.loads(json.dumps(c.as_dict()))
        and nets["ingress"] == json.loads(json.dumps(c.ingress.as_dict()))
        and list(nets["state"]) == list(part.state_order)
        and len(nets["state"]) == 1779
        and len(c.gates) + len(c.ingress.gates) == report["core"]["gates"]
        and list(pack.grid) == report["core"]["final_grid"]
        and pack.plan.depth == report["stages"]
        and pack.ingress.plan.depth == report["core"]["ingress_depth"]
        and bool(pack.fast_trunk) == bool(report.get("rail_blocks", 0))
        and set(report["storage_boundaries"]) == set(nets["near_banks"])
        and all(m["status"] == "PROVED" for m in report["storage_boundaries"].values()),
        "mixed terminal grid or storage boundary differs from signed board",
    )
    upper, lower = compact_route._steps(pack), compact_route._steps(pack.ingress)
    require(
        upper == report["core"]["compute_steps"] and lower == report["core"]["ingress_steps"],
        "mixed wire lengths differ from placement",
    )
    proof = read(out / "firmware/socket/binding.json")
    require(proof["status"] == "PROVED" and proof["checked_bits"] == 1809
            and proof["free_instruction_bits"] == 32, "incomplete open ROM proof")
    return dict(
        mapper=raw["mapper"], schedule=raw["schedule"], binding=raw["binding"],
        ingress_binding=raw["ingress"]["binding"], grid=list(pack.grid),
        gates=len(c.gates) + len(c.ingress.gates), routing_layers=pack.plan.depth,
        ingress_layers=pack.ingress.plan.depth, early_bits=len(pack.plan.returns),
        register_heights=sorted({pack.plan.end(k) for k in c.state}),
        rails=len(pack.keys) + len(pack.ingress.keys), rail_blocks=report.get("rail_blocks", 0),
        placement_sha256=placement_digest(raw), route_sha256=sha(out / "route.json"),
        distributed_io=raw.get("distributed_io", False),
        fast_trunk=raw["fast_trunk"], wall_returns=report["core"].get("wallgrid", {}).get("converted", 0),
        wire_steps=upper + lower, storage_boundaries=report["storage_boundaries"],
        open_rom=proof, clusters=report["core"]["clusters"], compound=report["core"]["compound"],
    )


def observations(out, loads):
    """Hash values in sample order. Timestamps necessarily differ across layouts."""
    hashes = set()
    program = simulate.run(build.manual())
    require(
        firmware_checks.led_writes(program) == [(48, 0x321), (60, 0x322)], "unexpected RAM program"
    )
    for run in loads:
        require(qualify.verify_trace(out, run) == 181, "unexpected manual trial length")
        with (out / (run + ".csv")).open(encoding="utf-8-sig", newline="") as f:
            lamps = [(r["inputs"], r["observed"]) for r in csv.DictReader(f)]
        with (out / (run + "_states.csv")).open(encoding="utf-8-sig", newline="") as f:
            states = [r["observed_q"] for r in csv.DictReader(f)]
        require(len(states) == 181 and all(len(q) == 1779 for q in states), "incomplete Q vector")
        # Index 0 is the initial observation. A manual instruction cycle
        # has a low setup, a rising capture and a falling hold observation.
        require(
            all(
                states[3 * i + offset] == row.state and lamps[3 * i + offset][1] == row.lamps
                for i, row in enumerate(program)
                for offset in (2, 3)
            ),
            "RAM run differs from the full post-edge RTL state",
        )
        hashes.add(digest(list(zip(lamps, states, strict=True))))
    require(len(hashes) == 1, "independent loads disagree")
    return hashes.pop()


def board(out, scene=None):
    receipt = read(out / "closure.json")
    report = read(out / "report.json")
    spec = read(out / "osc.json")
    fab = read(out / "fab_status.json")
    game = report["game"]
    require(
        receipt["status"] == "CLOSED"
        and game["status"] == fab["status"] == "PASS"
        and receipt["top"] == "pico_board"
        and game["game"] == "Java 26.4"
        and game["world_graph_match"]
        and game["blocks_checked"] == receipt["blocks"],
        "missing Java qualification",
    )
    require(
        sha(out / "pico_board.zip") == receipt["archive_sha256"]
        and sha(out / "signoff.json") == receipt["signoff_sha256"],
        "unmatched archive or signoff",
    )
    bindings = read(out / "signoff.json")["bindings"]
    for name in (
        "input.sv",
        "process.json",
        "states.json",
        "vectors.json",
        "trace.csv",
        "osc.json",
        "route.json",
        "netlist.json",
        "layout.json",
        "physical.json",
    ):
        require(sha(out / name) == bindings[name], f"signoff mismatch for {name}")
    check = receipt["formal"]
    require(
        check["status"] == "PROVED"
        and check["checked_bits"] == 1803
        and report["formal"]["proof_engine"] == "redproof-native"
        and report["formal"]["rtl_sha256"] == check["rtl_sha256"]
        and report["formal"]["physical_graph_sha256"] == receipt["physical_graph_sha256"],
        "wrong equivalence proof",
    )
    require(
        receipt["drc"] == receipt["lvs"] == receipt["timing"]["status"] == "PASS"
        and receipt["dust"] == report["drc_errors"] == 0,
        "physical verification failed",
    )
    clock = receipt["clock"]
    require(
        clock == read(out / "clock-audit.json")
        and clock["status"] == "PASS"
        and clock["physical_replay"]
        and clock["register_bits"] == 1779
        and clock["output_bits"] == 24
        and clock["edges"] == len(spec["expected"]) == 62
        and clock["skew_gt"] == 0
        and clock["period_gt"] == spec["period_gt"] == report["cts"]["source"]["period_gt"]
        and clock["pause_gt"] >= clock["period_gt"],
        "wrong oscillator results",
    )
    require(
        receipt["loads"] == len(game["runs"]) >= 2
        and fab["chunks"] == report["core"]["chunk_fit"]["after"]
        and prod(receipt["size"]) == receipt["volume"],
        "inconsistent dimensions or run count",
    )
    common = dict(
        rtl_sha256=check["rtl_sha256"],
        manual_observations=observations(out, game["runs"]),
        oscillator_vectors=digest(spec["expected"]),
        **{
            k: bindings[k]
            for k in ("input.sv", "process.json", "states.json", "vectors.json", "trace.csv")
        },
    )
    stats = {
        k: receipt[k]
        for k in (
            "size",
            "area",
            "volume",
            "blocks",
            "sampled_vectors",
            "loads",
            "archive_sha256",
            "physical_graph_sha256",
            "signoff_sha256",
            "snapshot_sha256",
        )
    }
    stats.update(route(out, report))
    if stats.get("distributed_io"):
        pins = read(out / "pin-map.json")
        require(
            receipt.get("distributed_io") is True and pins.get("distributed_io") is True
            and pins["outputs"] == 24 and pins["inputs"] == 8 and pins["contacts"] == 34
            and not report["materials"].get("redstone_lamp") and not report.get("display")
            and all(p["device"] == "repeater" and p["delay_rt"] == 1
                    for p in pins["pins"] if p["kind"] == "output"),
            "not a qualified distributed die",
        )
        stats["pin_map_sha256"] = sha(out / "pin-map.json")
    stats.update(
        chunks=fab["chunks"],
        period_gt=clock["period_gt"],
        edges=clock["edges"],
        skew_gt=clock["skew_gt"],
        insertion_gt=clock["insertion_gt"],
        pause_gt=clock["pause_gt"],
        setup_slack_rt=report["cts"]["setup_slack_rt"],
        nominal_hz=20 / clock["period_gt"],
        feedback_rt=report["cts"]["feedback_rt"],
        manual_wait_gt=receipt["timing"]["sample_gt"],
    )
    if scene is not None:
        model = read(scene / "board.json")
        require(
            all(
                model[k] == stats[k]
                for k in ("archive_sha256", "physical_graph_sha256", "snapshot_sha256")
            )
            and model["selection"]["binding"] == stats["binding"]
            and model["layout_sha256"] == bindings["layout.json"]
            and model["registers"] == 1721
            and model["owners"].keys() == {"CPU", "RAM", "ROM"}
            and model["blocks"] == sum(model["owners"].values())
            and model["cpu"]["blocks"] == model["owners"]["CPU"]
            and model["volume"] == prod(model["size"]),
            "wrong rendering or selection",
        )
        stats["visible"] = {
            k: model[k]
            for k in (
                "size",
                "area",
                "volume",
                "blocks",
                "owners",
                "occupied_chunks",
                "register_y",
                "expanded_sha256",
            )
        }
    return common, stats


def summarize(runs):
    """Use the ratio of totals, including long GC intervals within RUN."""
    require(
        len(runs) == 2
        and runs[0]["period_gt"] == runs[1]["period_gt"]
        and runs[0]["edges"] == runs[1]["edges"],
        "unmatched takes",
    )
    elapsed = sum(r["elapsed_ns"] for r in runs)
    tps = sum(r["ticks"] for r in runs) * 1e9 / elapsed
    hz = tps / runs[0]["period_gt"]
    total = sum(r["edges"] for r in runs)
    return dict(
        edges=total,
        gt_per_second=tps,
        hz=hz,
        seconds_per_cycle=1 / hz,
        changes_per_cycle=sum(r["changes"] for r in runs) / total,
        neighbor_calls_per_cycle=sum(r["neighbor_calls"] for r in runs) / total,
        peak_changes_per_gt=max(r["peak"] for r in runs),
        takes=runs,
    )


def sustained(out, root, stats):
    runs = read(root / "measurements.json")
    require([r["board"] for r in runs] == list("ABBA"), "need four interleaved ABBA runs")
    probes = {}
    for name, path in zip("AB", out, strict=True):
        spec = read(root / name / "osc.json")
        report = read(path / "report.json")
        base = read(path / "osc.json")
        require(
            all(v == spec[k] for k, v in base.items() if k not in ("expected", "pauseAfter"))
            and spec["expected"][: len(base["expected"])] == base["expected"],
            "changed board or stimulus",
        )
        names = [r["name"] for r in spec["registers"]]
        if spec.get("mode") != "mixed":
            require(clockaudit._reference(path, spec, report, names, 24), "missing physical replay")
        probes[name] = spec, report, path
    require(probes["A"][0]["expected"] == probes["B"][0]["expected"], "unmatched state traces")
    probe = probes["A"][0]
    require(probe["inputs"] == "0" * 9, "expected the same unmodified ROM boot program")
    boot = simulate.run([0] * len(probe["expected"]))
    firmware_checks.check_boot(boot)
    require(
        all(
            r.state == expected["q"] and r.lamps == expected["out"]
            for r, expected in zip(boot, probe["expected"], strict=True)
        ),
        "a sustained edge differs from the RTL",
    )
    for index, run in enumerate(runs):
        name = run["board"]
        spec, report, project = probes[name]
        period = spec["period_gt"]
        require(
            run["order"] == index
            and run["period_gt"] == period
            and re.fullmatch(f"sustained_{index}_{name}_[0-9a-f]{{8}}(?:_retry)?", run["take"]),
            "mismatched measurement",
        )
        source = ROOT / "build" / "lab" / run["take"]
        ev = clockaudit._Evidence(source)
        status = ev.json("status.json")
        require(ev.json("osc.json") == spec, "wrong clock program in the Java lab")
        require(
            status["status"] == "PASS"
            and status["errors"] == 0
            and status["fast"]
            and status["chunks"] == stats[name]["chunks"]
            and status["qualified_edges"] == run["edges"] == len(spec["expected"]),
            "invalid sustained run",
        )
        # Independently audit every Q bit, pair of locks, pause and resume.
        if spec.get("mode") == "mixed":
            from rededa.verify import mixed_clock

            wave = pause = mixed_clock.sustained(project, source, expected=spec)
            require(wave == read(root / f"clock-{index}-{name}.json"), "changed mixed audit")
            clock_sha = wave["evidence_sha256"]
            run["mixed"] = {k: wave[k] for k in (
                "gated_bits", "gated_openings", "gated_changes", "max_gate_skew_gt",
                "pulse_sources", "qualified_pulses", "gate_width_gt", "program_rom",
            )}
        else:
            split = spec["pauseAfter"]
            cycles, _ = clockaudit._cycles(ev, spec, status, 24, period, split)
            wave = clockaudit._locks(ev, spec, report, cycles, split, period)
            pause = clockaudit._hold(ev, spec, status, cycles, split, period, wave["insertion_gt"])
            clock_sha = ev.sha.hexdigest()
        require(
            wave["skew_gt"] == 0 and pause["pause_gt"] >= period, "failed sustained clock check"
        )
        measured = _sprint(source / "wallclock.csv", limit=spec.get("sprintLimit", 250000))
        require(
            all(run[k] == v for k, v in measured.items())
            and measured["segments"] == 2
            and measured["ticks"] >= (run["edges"] - 2) * period
            and run["measured_hz"] == measured["measured_tps"] / period,
            "wallclock evidence changed",
        )
        activity = qualify.measure(source / "activity.csv")
        require(activity["tests"] == 2, "missing RUN activity")
        run.update({k: activity[k] for k in ("changes", "neighbor_calls", "peak")})
        run.update(
            clock_evidence_sha256=clock_sha,
            lock_pairs=wave["lock_pairs"],
            activity_sha256=sha(source / "activity.csv"),
        )
    for name in "AB":
        stats[name]["sustained"] = summarize([r for r in runs if r["board"] == name])
    return dict(
        edges_per_take=len(boot),
        expected_sha256=digest(probe["expected"]),
        led_writes=firmware_checks.led_writes(boot),
    )


def check_architecture_tracks(route, stats):
    """Recount depths and track totals from the two signed checkpoint key sets."""
    compute, ingress = route["keys"], route["ingress"]["keys"]
    # Each key represents one track. Plane zero is the input plane, so the
    # greatest plane index is the routed depth, including a folded last plane.
    require(
        compute and ingress
        and all(type(stats.get(k)) is int for k in ("routing_layers", "ingress_layers", "rails"))
        and stats["routing_layers"] == max(key[0] for key in compute)
        and stats["ingress_layers"] == max(key[0] for key in ingress)
        and stats["rails"] == len(compute) + len(ingress),
        "architecture layer depths or track count differ from the signed route",
    )


def architecture_record(folder, stats, common):
    """Bind a whole-die comparison to independently signed inputs and clock taps.

    A routed grid, its origin, and the search effort used to find the route
    may differ. The logical configuration, I/O, timing policy, workload and
    optimization budgets must be identical. Never apply this exception to a
    matched DC/fast wiring trial.
    """
    receipt = read(folder / "closure.json")
    signed = read(folder / "signoff.json")
    formal = read(folder / "formal/equivalence.json")
    recipe = read(folder / "recipe.json")
    config = recipe["physical"]
    route = read(folder / "route.json")
    fab = read(folder / "fab_status.json")
    require(
        receipt["status"] == "CLOSED"
        and receipt["game"] == "PASS"
        and sha(folder / "signoff.json") == receipt["signoff_sha256"] == stats["signoff_sha256"]
        and receipt["loads"] == stats["loads"] == 2
        and receipt["sampled_vectors"] == stats["sampled_vectors"] == 362
        and signed["samples_per_load"] == 181
        and all(receipt[k] == v for k, v in signed.items() if k != "bindings")
        and all(
            stats[k] == receipt[k]
            for k in (
                "physical_graph_sha256",
                "size",
                "area",
                "volume",
                "blocks",
                "snapshot_sha256",
                "archive_sha256",
            )
        )
        and prod(stats["size"]) == stats["volume"]
        and stats["size"][0] * stats["size"][2] == stats["area"]
        and signed["timing"]["rail_check"]["status"] == "PASS"
        and signed["constraints"]["status"] == "PASS"
        and signed["constraints"]["rules"]["max_peak_per_gt"]["limit"] == config["max_peak_per_gt"]
        and signed["drc"] == signed["lvs"] == signed["timing"]["status"] == "PASS"
        and signed["dust"] == signed["timing"]["static_sink_skew_gt"] == 0
        and fab["status"] == "PASS"
        and fab["build_only"]
        and not fab["errors"]
        and fab["chunks"] == stats["chunks"]
        and fab["q_bits"] == 1779
        and fab["commands_placed"] == fab["inspected_positions"] == stats["blocks"],
        "architecture comparison needs two undisturbed CLOSED bare dies",
    )
    bindings = signed["bindings"]
    for name in (
        "input.sv",
        "constraints.json",
        "wallclock-model.json",
        "lab.json",
        "program-rom.json",
        "formal/redproof.json",
        "firmware/socket/redproof.json",
        "recipe.json",
        "route.json",
        "test.txt",
        "states.json",
        "vectors.json",
        "trace.csv",
        "process.json",
        "pin-map.json",
        "physical.json",
        "formal/equivalence.json",
        "firmware/program.hex",
        "firmware/socket/binding.json",
    ):
        require(sha(folder / name) == bindings[name], f"changed architecture binding: {name}")
    proof = read(folder / "formal/redproof.json")
    require(
        all(formal[k] == v for k, v in proof.items() if k != "elapsed_ms"),
        "RedProof record differs from the signed equivalence result",
    )
    require(
        all(
            bindings[k] == common[k]
            for k in ("input.sv", "process.json", "states.json", "vectors.json", "trace.csv")
        )
        and formal["status"] == signed["formal"]["status"] == "PROVED"
        and formal["rtl_sha256"] == signed["formal"]["rtl_sha256"] == common["rtl_sha256"]
        and formal["physical_graph_sha256"] == stats["physical_graph_sha256"]
        and formal["checked_bits"] == signed["formal"]["checked_bits"] == 1803
        and formal["state_bits"] == 1779
        and formal["output_bits"] == 24
        and formal["proof_engine"] == recipe["proof_engine"] == "redproof-native"
        and recipe["frontend"] == "native"
        and recipe["display"] is False,
        "architecture RTL, physical graph or reference differs",
    )
    pins = read(folder / "pin-map.json")
    require(
        config["objective"] == "wallclock"
        and type(config["max_peak_per_gt"]) is int
        and config["max_peak_per_gt"] > 0
        and config["schedule"] == stats["schedule"] == route["schedule"] == "clustered"
        and route["fast_trunk"] is stats["fast_trunk"] is True
        and stats["rail_blocks"] > 0
        and signed["distributed_io"]
        is pins["distributed_io"]
        is stats["distributed_io"]
        is route["distributed_io"]
        is True
        and pins["status"] == "PASS"
        and pins["contacts"] == 34
        and pins["outputs"] == 24
        and pins["inputs"] == 8
        and pins["clocks"] == pins["run"] == 1
        and all(
            tap["device"] == "repeater" and tap["delay_rt"] == 1
            for tap in pins["pins"]
            if tap["kind"] == "output"
        )
        and bindings["pin-map.json"] == stats["pin_map_sha256"]
        and bindings["route.json"] == stats["route_sha256"]
        and route["grid"][:2] == stats["grid"]
        and route["binding"] == stats["binding"]
        and route["ingress"]["binding"] == stats["ingress_binding"]
        and placement_digest(route) == stats["placement_sha256"],
        "architecture trial needs signed distributed fast-trunk routes",
    )
    check_architecture_tracks(route, stats)
    socket = read(folder / "firmware/socket/binding.json")
    open_proof = read(folder / "firmware/socket/redproof.json")
    saved = receipt["program_readback"]
    require(
        saved["status"] == saved["assembly"] == "PASS"
        and saved["archive_sha256"] == receipt["archive_sha256"]
        and saved["pin_map_sha256"] == bindings["program-rom.json"]
        and saved["word_count"] == 64 and saved["width"] == 32
        and saved["hex_sha256"] == saved["firmware_hex_sha256"] == socket["program_sha256"]
        and saved["binary_sha256"] == socket["binary_sha256"]
        and saved["assembly_sha256"] == socket["assembly_sha256"]
        and signed["program_rom"]["socket"] == socket
        and open_proof["status"] == "PROVED" and open_proof["checked_bits"] == 1809
        and open_proof["miter_sha256"] == socket["miter"],
        "changed saved ROM mask, firmware or free-instruction proof",
    )
    clock = receipt["clock"]
    require(
        clock == read(folder / "clock-audit.json")
        and clock["status"] == "PASS"
        and clock["mode"] == "mixed"
        and clock["physical_replay"]
        and clock["register_bits"] == 1779
        and clock["output_bits"] == 24
        and clock["edges"] == stats["edges"] == 62
        and clock["period_gt"] == stats["period_gt"] == signed["timing"]["oscillator_gt"]
        and clock["pause_gt"] == stats["pause_gt"] >= clock["period_gt"]
        and clock["skew_gt"]
        == stats["skew_gt"]
        == clock["max_pair_skew_gt"]
        == clock["max_lock_spread_gt"]
        == clock["max_gate_skew_gt"]
        == 0
        and clock["gate_width_gt"] == 8
        and clock["insertion_gt"] == stats["insertion_gt"]
        and clock["program_rom"]["samples"] == 62
        and socket["status"] == "PROVED"
        and socket == stats["open_rom"]
        and socket["checked_bits"] == 1809
        and socket["free_instruction_bits"] == 32
        and socket["rtl_sha256"] == common["rtl_sha256"]
        and socket["program_sha256"]
        == bindings["firmware/program.hex"]
        == clock["program_rom"]["program_sha256"],
        "architecture oscillator, skew or open ROM proof differs",
    )
    options = dict(recipe)
    options["bindings"] = {k: bindings[k] for k in ("constraints.json", "wallclock-model.json")}
    options["physical"] = {
        k: v
        for k, v in config.items()
        if k not in {"base", "grid", "seed", "iters", "floorplan", "repair", "escape", "radius"}
    }
    ops = formal["physical_ops"]
    transport = ops.get("BUF", 0) + ops.get("NOT", 0)
    return dict(
        format="minechip/architecture-1",
        settings_sha256=digest(options),
        register_columns=route["grid"][2],
        objective=config["objective"],
        max_peak_per_gt=config["max_peak_per_gt"],
        program_sha256=socket["program_sha256"],
        stacked=route.get("stacked", False),
        level_banks=route.get("level_banks", False),
        ram_shift=route.get("ram_shift", 0),
        cover=route.get("cluster_cover", "compact"),
        toggles=route.get("toggles", []),
        max_gate_skew_gt=clock["max_gate_skew_gt"],
        gate_width_gt=clock["gate_width_gt"],
        gated_bits=clock["gated_bits"],
        physical_ops=ops,
        physical_nodes=formal["physical_nodes"],
        transport_nodes=transport,
        transport_fraction=transport / formal["physical_nodes"],
        setup_slack_rt=signed["timing"]["feedback_setup_slack_rt"],
        hold_slack_rt=signed["timing"]["min_feedback_hold_rt"],
    )


def check_architecture(data):
    """Both variants have fast trunks. Only the candidate uses the stacked floorplan."""
    old, new, pick = (data[k] for k in ("before", "after", "decision"))
    a, b = (row.get("architecture", {}) for row in (old, new))
    winner = {"A": old, "B": new}.get(pick["winner"])
    require(
        data.get("experiment") == "architecture"
        and pick.get("matched_architecture") is True
        and "matched_route" not in pick
        and pick["winner"] in (None, "A", "B")
        and all(
            row.get("distributed_io") is True
            and row.get("fast_trunk") is True
            and row["schedule"] == "clustered"
            and row["rail_blocks"] > 0
            and row["skew_gt"] == 0
            and row["loads"] == 2
            for row in (old, new)
        )
        and all(
            item.get("format") == "minechip/architecture-1"
            and item["objective"] == "wallclock"
            and item["max_peak_per_gt"] == pick["max_peak_per_gt"]
            and item["max_gate_skew_gt"] == 0
            and item["gate_width_gt"] == 8
            and item["setup_slack_rt"] >= 0
            and item["hold_slack_rt"] >= 0
            for item in (a, b)
        )
        and all(
            len(row["sustained"]["takes"]) == 2
            and all(
                "mixed" in run
                and run["mixed"]["max_gate_skew_gt"] == 0
                and run["mixed"]["gate_width_gt"] == 8
                and run["mixed"]["gated_bits"] == item["gated_bits"]
                and run["mixed"]["program_rom"]["program_sha256"] == item["program_sha256"]
                and run["mixed"]["program_rom"]["samples"] == run["edges"] == 240
                and run["chunks"] == row["chunks"]
                and run["period_gt"] == row["period_gt"]
                for run in row["sustained"]["takes"]
            )
            for row, item in ((old, a), (new, b))
        )
        and a["stacked"] is False
        and b["stacked"] is True
        and a["settings_sha256"] == b["settings_sha256"]
        and a["program_sha256"] == b["program_sha256"]
        and old["placement_sha256"] != new["placement_sha256"]
        and old["route_sha256"] != new["route_sha256"]
        and pick["selected_route_sha256"] == (winner and winner["route_sha256"]),
        "different architecture settings, invalid stack or unmatched winner",
    )


def compare(before, after, *, render=None, measurements=None, architecture=False):
    require(
        not architecture or measurements is not None,
        "architecture comparison requires a complete measured ABBA",
    )
    a, b = (
        board(out, render / scene if render else None)
        for out, scene in ((before, "before"), (after, "after"))
    )
    require(a[0] == b[0], "different RTL, process, workload or observed values")
    old, new = a[1], b[1]
    require(
        (old["schedule"], new["schedule"])
        in {
            ("banked", "compact"),
            ("compact", "clustered"),
            ("clustered", "clustered"),
        },
        "unexpected variant",
    )
    if architecture:
        require(
            old["schedule"] == new["schedule"] == "clustered",
            "architecture trial needs two clustered boards",
        )
        for root, stats in ((before, old), (after, new)):
            stats["architecture"] = architecture_record(root, stats, a[0])
    ratios = {"nominal_frequency": old["period_gt"] / new["period_gt"]}
    if measurements:
        a[0]["sustained_boot"] = sustained((before, after), measurements, dict(A=old, B=new))
        ratios["sustained_frequency"] = new["sustained"]["hz"] / old["sustained"]["hz"]
    result = dict(
        format="minechip/picorv32-comparison-1", common=a[0], before=old, after=new, ratio=ratios
    )
    if measurements and new["schedule"] == "clustered":
        from rededa.synth.wallclock import measured_choice

        options = read(after / "recipe.json")["physical"]
        require(options["objective"] == "wallclock", "different optimization objective")
        result["decision"] = measured_choice(
            old["sustained"], new["sustained"], options["max_peak_per_gt"]
        )
        if architecture:
            result["experiment"] = "architecture"
            decision = result["decision"]
            decision["matched_architecture"] = True
            winner = {"A": old, "B": new}.get(decision["winner"])
            decision["selected_route_sha256"] = winner and winner["route_sha256"]
            check_architecture(result)
        elif old["schedule"] == "clustered":
            reference = read(before / "recipe.json")["physical"]
            require(reference["objective"] == options["objective"]
                    and reference["max_peak_per_gt"] == options["max_peak_per_gt"]
                    and not old["fast_trunk"] and new["fast_trunk"]
                    and not old["wall_returns"] and all(
                        old[k] == new[k] for k in ("placement_sha256", "binding", "ingress_binding",
                                                  "grid", "wire_steps", "pin_map_sha256", "chunks")
                    ), "interconnect experiment changed the placement, pins, objective or cap")
            decision = result["decision"]
            decision["matched_route"] = True
            decision["selected_route_sha256"] = (
                {"A": old, "B": new}[decision["winner"]]["route_sha256"]
                if decision["winner"] else None
            )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--render", type=Path)
    parser.add_argument("--measurements", type=Path)
    parser.add_argument("--architecture", action="store_true",
                        help="compare two signed fast-trunk dies, planar A against stacked B")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--select-route", type=Path, help="save the measured winning matched die route")
    args = vars(parser.parse_args())
    out = args.pop("out")
    target = args.pop("select_route")
    comparison = compare(**args)
    if target is not None:
        decision = comparison.get("decision", {})
        require((decision.get("matched_route") or decision.get("matched_architecture"))
                and decision["winner"] in ("A", "B"),
                "selection requires a qualified measured architecture or matched interconnect")
        selected = args["before" if decision["winner"] == "A" else "after"] / "route.json"
        require(sha(selected) == decision["selected_route_sha256"], "selected route changed")
        with target.open("xb") as stream:
            stream.write(selected.read_bytes())
    out.write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf8")
    print("PASS", comparison["ratio"])
