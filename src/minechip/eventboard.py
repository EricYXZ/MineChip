"""Independently stepped event banks with gated writes and level-sensitive storage."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from math import prod
from pathlib import Path

from rededa import delivery, emission, lvs, redproof, weave
from rededa.export import dump, xyz
from rededa.export.profiles import add_target_option, target
from rededa.frontend.events import parse, require
from rededa.pnr.events import build
from rededa.verify import device_lab as lab, event_program
from rededa.verify.events import Extracted

FORMAT = "minechip/event-board-1"


def render(out):
    from .paths import WEB, desktop_mode

    if not desktop_mode() and (WEB / "inspector.html").is_file():
        from rededa import inspector

        inspector.render(out)


def model(design, pdk):
    layout = build(design, pdk)
    net = Extracted(layout)
    cases, forecast, _, probes = event_program.run(design, net, event_program.program(design))
    blocks, signals = net.parked()
    layout["idle_outputs"] = {k: net.levels[p] for k, p in net.outputs.items()}
    stores = {r["store"] for r in net.returns.values()}
    bulbs = set(net.states.values())

    def order(p):
        b = blocks[p]
        return (emission.layer(b), -p[1] if b.startswith("observer") else p[1], p)

    # Prevent startup glitches from reaching storage until the write
    # masks are established. Install the retained receivers last.
    commands = []
    for batch in (blocks.keys() - stores - bulbs, stores, bulbs):
        if commands:
            commands.append("# @settle")
        for q in sorted(batch, key=order):
            raw = blocks[q]
            if raw.startswith("comparator["):
                raw = raw.replace("powered=true", "powered=false")
            commands.append(f"setblock {xyz(q)} minecraft:{raw}")
    board = event_program.Board(
        design.top,
        net.inputs,
        net.outputs,
        blocks,
        cases,
        net.period,
        commands,
        probes=probes,
        watches=[*net.clocks.values(), *(r["lock"] for r in net.returns.values())],
        states=list(net.states.values()),
        initial="".join(str(v) for v in net.idle.values()),
    )
    return layout, net, board, signals, forecast


def _contract(out, r):
    return dict(
        format=FORMAT,
        top=r["top"],
        status="CLOSED" if r["game"]["status"] == "PASS" else "LAYOUT_PROVED",
        logic=r["formal"]["status"],
        checked_bits=r["formal"]["checked_bits"],
        lvs="PASS",
        timing=dict(
            delay_rt=r["delay_rt"], sample_gt=r["period_gt"], gt="PASS", crossings=r["crossings"]
        ),
        source="source/design.sv",
        archive_sha256=r["game"].get("world_sha256"),
        files=lab.manifest(out, r),
    )


def _assemble(out, spec, replay):
    require(
        set(spec) == {"format", "gated", "top"}
        and spec["format"] == FORMAT
        and type(spec["gated"]) is bool,
        "invalid event recipe",
    )
    original = lab.local(out, "source/design.sv").read_text(encoding="utf8")
    design = parse(original, gated=spec["gated"])
    require(spec["top"] == design.top, "top mismatch")
    pdk = weave.load_process(weave.PDK)
    layout, net, board, signals, forecast = model(design, pdk)
    for filename, value in (
        ("process.json", pdk),
        ("layout.json", layout),
        ("physical.json", net.graph),
        (
            "recipe.json",
            dict(
                top=design.top,
                banks=design.banks,
                clocks=design.clocks,
                resets=design.resets,
                physical=dict(mapper="events", clock_gating=design.gated),
                gated=design.gated,
                oracle="input.sv",
                source_sha256=lab.digest(out / "source/design.sv"),
            ),
        ),
    ):
        if replay:
            lab.same(lab.read(out, filename), value, filename)
        else:
            dump(out / filename, value)
    board.files(out, replay=replay)
    proof = lab.proof(out, design.normalized, design.top, net.graph, replay=replay)
    size = layout["size"]
    report = dict(
        format=FORMAT,
        top=board.top,
        engine="native",
        size=size,
        blocks=len(board.blocks),
        area=size[0] * size[2],
        volume=prod(size),
        inputs=list(board.inputs),
        outputs=list(board.outputs),
        clock=None,
        clocks=design.clocks,
        registers=len(net.states),
        resets=design.resets,
        materials=dict(Counter(lvs.parse(b)[0] for b in board.blocks.values())),
        probes=len(board.probes),
        vectors=len(board.cases),
        period_gt=board.period,
        delay_rt=net.delay,
        crossings=net.crossings,
        domains=net.routes,
        formal=proof,
        core=dict(
            mapper="events",
            topology="matrix",
            active=len(net.devices),
            stages=len(layout["stages"]) - 1,
        ),
        timing_scope="settled external steps, no simultaneous data and clock changes",
        clock_gating=design.gated,
        predicted=forecast,
        game=dict(status="NOT_RUN"),
        activity={},
    )
    return board, signals, report


def compile_board(path, out, *, version="26.4", world=False, runs=2, gated=True, top=None):
    source = Path(path).read_text(encoding="utf-8-sig")
    design = parse(source, gated=gated)
    require(top is None or design.top == top, "top must match the source module")
    version = target(version).java
    require(not world or version == "26.4", "Java lab requires 26.4")
    require(
        version != "1.20.4", "event return columns require copper bulbs, use Java 1.21.1 or newer"
    )
    out = Path(out).resolve()
    if out.is_dir() and any(out.iterdir()):
        from .paths import desktop_mode

        entries = {p.name for p in out.iterdir()}
        staged = Path(path).resolve()
        require(
            desktop_mode()
            and entries == {"desktop-run.json", "desktop-project.json", "sources"}
            and staged.parent == out / "sources"
            and not (out / "sources").is_symlink()
            and lab.read(out, "desktop-project.json").get("top") == design.top
            and lab.read(out, "desktop-run.json").get("status") == "RUNNING",
            "choose a fresh output directory",
        )
    else:
        lab.fresh(out)
    (out / "source").mkdir()
    (out / "source/design.sv").write_bytes(source.encode("utf8"))
    spec = dict(format=FORMAT, top=design.top, gated=gated)
    dump(out / "design.json", spec)
    board, _, report = _assemble(out, spec, False)
    dump(out / "report.json", report)
    delivery.export(out, target_version=version)
    dump(out / "closure.json", _contract(out, report))
    render(out)
    print(
        f"{board.top} | {len(board.blocks)} blocks | clocks {', '.join(design.clocks) or 'latch'} | "
        f"{len(board.states)} bits | PROVED | {len(board.cases)} transitions | {board.period} GT | {out}",
        flush=True,
    )
    if world:
        return release(out, runs=runs)
    return report


def verify(out, *, published=False):
    out = Path(out).resolve()
    board, signals, expected = _assemble(out, lab.read(out, "design.json"), True)
    report = lab.read(out, "report.json")
    delivery.audit(out)
    if report["game"]["status"] == "PASS":
        game, activity = board.audit(out, signals, len(report["game"]["runs"]))
        expected.update(game=game, activity=activity)
    else:
        lab.require(not published, "world has not been qualified")
    lab.same(report, expected, "event report")
    lab.same(lab.read(out, "closure.json"), _contract(out, report), "event receipt")
    return board, signals, report


def release(out, *, runs=2, install=False):
    return lab.release(out, runs, install, verify=verify, contract=_contract, render=render)


def simulate(out, inputs, *, gt=False, levels=False):
    out = Path(out).resolve()
    spec = lab.read(out, "design.json")
    d = parse(lab.local(out, "source/design.sv").read_text(encoding="utf8"), gated=spec["gated"])
    layout = build(d, weave.load_process(weave.PDK))
    net = Extracted(layout)
    layout["idle_outputs"] = {k: net.levels[p] for k, p in net.outputs.items()}
    lab.same(lab.read(out, "layout.json"), layout, "event layout")
    lab.same(lab.read(out, "physical.json"), net.graph, "event graph")
    cases, predicted, trace, _ = event_program.run(
        d, net, inputs if isinstance(inputs, list) else [inputs]
    )
    response = dict(
        period_gt=net.period,
        samples=[
            dict(
                inputs=dict(zip(net.inputs, map(int, r["drive"]), strict=True)),
                outputs=dict(zip(net.outputs, map(int, r["observed"]), strict=True)),
                state=dict(zip(net.states, map(int, r["state"]), strict=True)),
            )
            for r in cases
        ],
        predicted=predicted,
    )
    if levels:
        from rededa.verify.levels import encode

        last = response["samples"][-1]
        state = net.steady(last["inputs"], last["state"])
        response["levels"] = encode(layout, {p for p, v in state.items() if v})
    if gt:
        # Rising and falling sides of a validated window are intentional.
        trace["samples"] = [
            dict(gt=s["gt"], signals={k: v // 15 for k, v in s["signals"].items()})
            for s in trace["samples"]
        ]
        response["transient"] = {
            **predicted,
            "samples": trace["samples"],
            "until_gt": trace["until_gt"],
        }
    return response


def main(argv):
    mode = argv[0] if argv else ""
    if mode in ("simulate", "verify"):
        p = argparse.ArgumentParser(prog="minechip events " + mode)
        p.add_argument("project", type=Path)
        if mode == "simulate":
            p.add_argument("--inputs", default="{}")
            p.add_argument("--gt", action="store_true")
            p.add_argument("--out", type=Path)
        opt = p.parse_args(argv[1:])
        if mode == "verify":
            _, _, r = verify(opt.project)
            print("PASS |", r["top"], "|", r["formal"]["status"], "| Java", r["game"]["status"])
        else:
            result = simulate(opt.project, redproof._read(opt.inputs.encode()), gt=opt.gt)
            if opt.out:
                dump(opt.out, result)
            else:
                print(json.dumps(result, indent=2))
        return 0
    p = argparse.ArgumentParser(prog="minechip events", description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--top")
    mode_group = p.add_mutually_exclusive_group()
    mode_group.add_argument("--world", "--lab", action="store_true")
    mode_group.add_argument(
        "--offline",
        action="store_true",
        help="generate files without running the Java lab (default)",
    )
    p.add_argument("--clock-source", choices=("auto", "external"), default="external")
    p.add_argument("--no-install", action="store_true", help="keep the ZIP only (default)")
    p.add_argument("--runs", type=int, choices=range(1, 21), default=2)
    p.add_argument("--clock-gating", action=argparse.BooleanOptionalAction, default=True)
    add_target_option(p)
    opt = p.parse_args(argv)
    compile_board(
        opt.source,
        opt.out,
        top=opt.top,
        version=opt.target_version,
        world=opt.world,
        runs=opt.runs,
        gated=opt.clock_gating,
    )
    return 0
