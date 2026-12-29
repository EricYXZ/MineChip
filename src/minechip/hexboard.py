"""Build, verify and exercise a dust-free strength circuit."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path

from rededa import anvil, delivery, emission, redproof
from rededa.export import dump, xyz
from rededa.export.hex import render
from rededa.export.profiles import add_target_option, target
from rededa.frontend import hex as language
from rededa.pnr.hex import build as place
from rededa.verify import device_lab as lab
from rededa.verify.hex import Extracted

FORMAT = "minechip/hex-board-1"


def model(spec):
    layout = place(spec)
    network = Extracted(layout)
    cases, events = network.check(spec)
    blocks, signals = network.parked()
    # The latch write gate must not see a power-on transient on the D path.
    # Install it after every upstream reference and enable rail has settled.
    late = layout.get("latch") and tuple(layout["latch"]["write"])

    # A comparator block state does not carry its OutputSignal entity.
    # Install references after the diodes so the real sources schedule
    # the initial values, including the complement of a zero input.
    def order(p):
        layer = (
            5
            if blocks[p].startswith(("redstone_block", "composter["))
            else emission.layer(blocks[p])
        )
        return layer, p[1], p[0], p[2]

    ordered = sorted(blocks, key=order)
    commands = []
    for p in ordered:
        if p != late:
            raw = blocks[p]
            if raw.startswith("comparator["):
                raw = raw.replace("powered=true", "powered=false")
            commands.append(f"setblock {xyz(p)} minecraft:{raw}")
    if late:
        commands += ["# @settle", f"setblock {xyz(late)} minecraft:{blocks[late]}"]
    board = lab.Board(
        spec["top"],
        layout["inputs"],
        layout["outputs"],
        blocks,
        cases,
        network.period,
        commands,
        probes=network.compare,
        analog=True,
        retained=bool(late),
    )
    forecast = {
        k: events[k]
        for k in (
            "scope",
            "predicted_changes",
            "peak_changes_per_gt",
            "changes_by_kind",
            "pending",
            "warning_counts",
        )
    }
    return layout, network, board, signals, forecast


def _data(spec, layout, network, board, forecast, proof, game, activity):
    size = layout["size"]
    return dict(
        top=board.top,
        format=FORMAT,
        engine="native",
        size=size,
        blocks=len(board.blocks),
        materials=dict(Counter(anvil._parse(b)[0] for b in board.blocks.values())),
        area=size[0] * size[2],
        volume=math.prod(size),
        delay_rt=network.delay,
        period_gt=board.period,
        vectors=len(board.cases),
        probes=len(board.probes),
        formal=proof,
        inputs=network.widths,
        outputs=list(board.outputs),
        clock=None,
        registers=4 if board.retained else 0,
        predicted=forecast,
        game=game,
        activity=activity,
        core=dict(mapper="strength", topology="hex", stages=len(spec["stages"])),
        timing_scope="settled 0..15 levels, held data across latch closure",
        storage="analog latch" if board.retained else None,
    )


def _contract(out, report):
    proof = report["formal"]
    game = report["game"]
    return dict(
        format=FORMAT,
        status="CLOSED" if game["status"] == "PASS" else "LAYOUT_PROVED",
        top=report["top"],
        lvs="PASS",
        logic=proof["status"],
        checked_bits=proof["checked_bits"],
        timing=dict(delay_rt=report["delay_rt"], sample_gt=report["period_gt"], gt="PASS"),
        source="design.json",
        archive_sha256=game.get("world_sha256"),
        files=lab.manifest(out, report),
    )


def compile_board(spec, out, *, version="26.4", world=False, runs=2):
    spec = redproof._read(spec)
    which = target(version)
    language.require(not world or which.java == "26.4", "the Java lab requires 26.4")
    out = Path(out).resolve()
    layout, network, board, signals, forecast = model(spec)
    lab.fresh(out)
    dump(out / "design.json", spec)
    dump(out / "layout.json", layout)
    dump(out / "physical.json", network.graph)
    dump(
        out / "process.json", dict(process="hex-strength-1", range=[0, 15], units="signal strength")
    )
    board.files(out)
    proof = lab.proof(out, language.reference(spec), board.top, network.graph, replay=False)
    game = {"status": "NOT_RUN"}
    report = _data(spec, layout, network, board, forecast, proof, game, {})
    dump(out / "report.json", report)
    delivery.export(out, target_version=which.java)
    dump(out / "closure.json", _contract(out, report))
    print(
        f"{board.top} | SS 0..15 | {report['blocks']} blocks | {network.delay} RT | "
        f"PROVED | {len(board.cases)} stimuli | {out}",
        flush=True,
    )
    render(out)
    if world:
        return release(out, runs=runs)
    return report


def verify(out, *, published=False):
    out = Path(out).resolve()
    source = lab.read(out, "design.json")
    layout, network, board, signals, forecast = model(source)
    lab.same(lab.read(out, "layout.json"), layout, "analog layout")
    lab.same(lab.read(out, "physical.json"), network.graph, "extracted strength graph")
    lab.same(
        lab.read(out, "process.json"),
        dict(process="hex-strength-1", range=[0, 15], units="signal strength"),
        "strength process",
    )
    board.files(out, replay=True)
    proof = lab.proof(out, language.reference(source), board.top, network.graph, replay=True)
    report = lab.read(out, "report.json")
    delivery.audit(out)
    game = {"status": "NOT_RUN"}
    activity = {}
    if report["game"]["status"] == "PASS":
        game, activity = board.audit(out, signals, len(report["game"]["runs"]))
    else:
        lab.require(not published, "world has not been qualified")
    lab.same(
        report,
        _data(source, layout, network, board, forecast, proof, game, activity),
        "strength report",
    )
    lab.same(lab.read(out, "closure.json"), _contract(out, report), "strength receipt")
    return board, signals, report


def release(out, *, runs=2, install=False):
    out = Path(out).resolve()
    board, signals, report = verify(out)
    lab.require(report["game"]["status"] == "NOT_RUN", "already qualified")
    lab.require(
        lab.read(out, "exports/implementation.json")["target"]["java"] == "26.4",
        "Java 26.4 required",
    )
    game, activity = board.run(out, signals, runs)
    report.update(game=game, activity=activity)
    dump(out / "report.json", report)
    dump(out / "closure.json", _contract(out, report))
    verify(out, published=True)
    render(out)
    if install:
        from rededa import qualify

        print(qualify.install_archive(out, report, game["world_sha256"]))
    print(f"CLOSED | {board.top} | {out}", flush=True)
    return report


def simulate(out, inputs, held=0, *, gt=False):
    out = Path(out)
    source = lab.read(out, "design.json")
    layout = place(source)
    lab.same(lab.read(out, "layout.json"), layout, "analog layout")
    net = Extracted(layout)
    lab.same(lab.read(out, "physical.json"), net.graph, "analog graph")
    values = dict.fromkeys(net.inputs, 0)
    cases = []
    for row in inputs if isinstance(inputs, list) else [inputs]:
        language.require(isinstance(row, dict), "provide input names and strengths")
        if layout.get("latch"):
            enable = layout["latch"]["enable"]
            language.require(
                not (
                    values[enable]
                    and row.get(enable) == 0
                    and any(k != enable and v != values.get(k) for k, v in row.items())
                ),
                "close the latch before changing a data port",
            )
        values.update(row)
        actual, new, _ = net.settle(values, held)
        language.require(
            (actual, new) == language.evaluate(source, values, held), "analog output mismatch"
        )
        cases.append(dict(inputs=dict(values), outputs=actual, held=held, stored=new))
        held = new
    language.require(1 <= len(cases) <= 1024, "use 1..1024 steps")
    result = dict(samples=cases, period_gt=net.period)
    if gt:
        result["transient"] = net.waveform([c["inputs"] for c in cases], held=cases[0]["held"])
    return result


def main(argv):
    mode = argv[0] if argv else ""
    if mode in ("verify", "simulate"):
        parser = argparse.ArgumentParser(prog="minechip hex " + mode)
        parser.add_argument("project", type=Path)
        if mode == "simulate":
            parser.add_argument("--inputs", default="{}")
            parser.add_argument("--held", type=int, default=0)
            parser.add_argument("--gt", action="store_true")
            parser.add_argument("--out", type=Path)
        opt = parser.parse_args(argv[1:])
        if mode == "verify":
            _, _, r = verify(opt.project)
            print("PASS |", r["top"], "|", r["formal"]["status"], "| Java", r["game"]["status"])
        else:
            data = simulate(opt.project, redproof._read(opt.inputs.encode()), opt.held, gt=opt.gt)
            if opt.out:
                dump(opt.out, data)
            else:
                print(json.dumps(data, indent=2))
        return 0
    parser = argparse.ArgumentParser(prog="minechip hex", description=__doc__)
    parser.add_argument("design", type=Path, help="minechip/hex-1 JSON")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--world", "--lab", action="store_true")
    parser.add_argument("--no-install", action="store_true", help="world ZIP only (default)")
    parser.add_argument("--runs", type=int, choices=range(1, 21), default=2)
    add_target_option(parser)
    opt = parser.parse_args(argv)
    compile_board(opt.design, opt.out, version=opt.target_version, world=opt.world, runs=opt.runs)
    return 0
