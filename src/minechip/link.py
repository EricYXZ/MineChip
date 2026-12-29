"""Join two proved combinational Weave projects across a fixed, measured boundary."""

from __future__ import annotations

import argparse
from collections import Counter
import math
from pathlib import Path

from rededa import delivery, lvs
from rededa.export import dump
from rededa.export.profiles import add_target_option, target
from rededa.pnr import logic_link as pnr
from rededa.verify import device_lab as lab
from rededa.verify.logic_link import model

FORMAT = "minechip/logic-link-1"


def _render(out):
    from .paths import WEB, desktop_mode

    if not desktop_mode() and (WEB / "inspector.html").is_file():
        from rededa import inspector

        inspector.render(out)


def _contract(out, report):
    game = report["game"]
    return dict(
        format=FORMAT,
        status="CLOSED" if game["status"] == "PASS" else "LAYOUT_PROVED",
        top=report["top"],
        lvs="PASS",
        logic=report["formal"]["status"],
        checked_bits=report["formal"]["checked_bits"],
        timing=dict(
            delay_rt=report["delay_rt"],
            sample_gt=report["period_gt"],
            link_delay_rt=report["predicted"]["link_delay_rt"],
            gt="PASS",
        ),
        source="design.json",
        archive_sha256=game.get("world_sha256"),
        files=lab.manifest(out, report),
    )


def _data(spec, layout, board, physical, forecast, proof, game, activity):
    size = layout["size"]
    return dict(
        format=FORMAT,
        top=board.top,
        engine="native",
        clock=None,
        registers=0,
        size=size,
        area=size[0] * size[2],
        volume=math.prod(size),
        blocks=len(board.blocks),
        materials=dict(Counter(lvs.parse(block)[0] for block in board.blocks.values())),
        delay_rt=physical.stats["delay_rt"],
        period_gt=board.period,
        inputs=list(board.inputs),
        outputs=list(board.outputs),
        probes=len(board.probes),
        vectors=len(board.cases),
        formal=proof,
        predicted=forecast,
        game=game,
        activity=activity,
        core=dict(mapper="link", topology=spec["io"], active=physical.stats["devices"], stages=2),
        incremental=dict(
            reused_masters=2,
            reused_blocks=sum(view["blocks"] for view in layout["masters"].values()),
            masters=layout["masters"],
            boundary=layout["logic_link"],
        ),
        timing_scope="one lever transition per settled interval, sender lamp to sink socket",
    )


def _assemble(out, spec, *, replay=False):
    pnr.require(
        isinstance(spec, dict)
        and set(spec) == {"format", "top", "send", "receive", "io", "span"}
        and spec["format"] == FORMAT,
        "invalid link design",
    )
    folders = [out / "masters" / k for k in ("src", "dst")]
    pnr.require(
        all(folder.resolve(strict=True) == folder for folder in folders),
        "redirected master directory",
    )
    src, dst = map(pnr.read_master, folders)
    layout = pnr.build(spec, src, dst)
    board, physical, signals, forecast = model(layout, src, dst)
    recipe = dict(
        top=spec["top"],
        physical=dict(mapper="link", io=spec["io"], input_span=spec["span"]),
        masters=["masters/src", "masters/dst"],
    )
    for name, data in (
        ("layout.json", layout),
        ("physical.json", physical.graph),
        ("process.json", src.pdk),
        ("recipe.json", recipe),
    ):
        if replay:
            lab.same(lab.read(out, name), data, name)
        else:
            dump(out / name, data)
    board.files(out, replay=replay)
    proof = lab.proof(out, pnr.reference(spec, src, dst), board.top, physical.graph, replay=replay)
    report = _data(spec, layout, board, physical, forecast, proof, {"status": "NOT_RUN"}, {})
    return board, signals, report


def compile_link(
    source,
    sink,
    out,
    *,
    send,
    receive,
    top="linked",
    io="pads",
    span=69,
    version="26.4",
    world=False,
    runs=2,
):
    version = target(version).java
    pnr.require(not world or version == "26.4", "Java lab requires 26.4")
    out = Path(out).resolve()
    lab.fresh(out)
    for name, parent in (("src", source), ("dst", sink)):
        pnr.archive(parent, out / "masters" / name)
    spec = dict(format=FORMAT, top=top, send=send, receive=receive, io=io, span=span)
    dump(out / "design.json", spec)
    board, _, report = _assemble(out, spec)
    dump(out / "report.json", report)
    delivery.export(out, target_version=version)
    dump(out / "closure.json", _contract(out, report))
    _render(out)
    print(
        f"{top} | {report['blocks']} blocks | {io} {span} | {report['delay_rt']} RT | "
        f"PROVED | {len(board.cases)} samples | {out}",
        flush=True,
    )
    if world:
        return release(out, runs=runs)
    return report


def verify(out, *, published=False):
    out = Path(out).resolve()
    spec = lab.read(out, "design.json")
    board, signals, expected = _assemble(out, spec, replay=True)
    report = lab.read(out, "report.json")
    delivery.audit(out)
    if report["game"]["status"] == "PASS":
        game, activity = board.audit(out, signals, len(report["game"]["runs"]))
        expected.update(game=game, activity=activity)
    else:
        lab.require(not published, "world has not been qualified")
    lab.same(report, expected, "link report")
    lab.same(lab.read(out, "closure.json"), _contract(out, report), "link receipt")
    return board, signals, report


def release(out, *, runs=2, install=False):
    return lab.release(out, runs, install, verify=verify, contract=_contract, render=_render)


def main(argv):
    try:
        return _main(argv)
    except (KeyError, IndexError, AttributeError, TypeError, OverflowError) as exc:
        raise ValueError(
            f"logic link: invalid master or proof metadata ({exc}), verify each source project"
        ) from exc


def _main(argv):
    if argv and argv[0] == "pack":
        from rededa.export.logic_link import pack

        parser = argparse.ArgumentParser(prog="minechip link pack")
        parser.add_argument("project", type=Path)
        parser.add_argument("--out", type=Path, required=True, help="fresh directory or .zip file")
        args = parser.parse_args(argv[1:])
        package = pack(args.project, args.out)
        print("PASS |", package["top"], "|", len(package["files"]), "verified files |", args.out)
        return 0
    if argv and argv[0] == "verify":
        parser = argparse.ArgumentParser(prog="minechip link verify")
        parser.add_argument("project", type=Path)
        args = parser.parse_args(argv[1:])
        if args.project.is_file() and args.project.suffix.lower() == ".zip":
            from rededa.export.logic_link import verify_zip

            print(
                "PASS |", verify_zip(args.project)["top"], "| packed master ZIP and exchange views"
            )
            return 0
        if (args.project / "package.json").is_file() and not (
            args.project / "design.json"
        ).exists():
            from rededa.export.logic_link import package

            manifest = package(args.project, replay=True)
            print("PASS |", manifest["top"], "| packed master and exchange views")
            return 0
        _, _, report = verify(args.project)
        print(
            "PASS |",
            report["top"],
            "|",
            report["formal"]["status"],
            "| Java",
            report["game"]["status"],
        )
        return 0
    parser = argparse.ArgumentParser(
        prog="minechip link",
        description=__doc__,
        epilog="Pack one signed master with minechip link pack PROJECT --out macro.zip. "
        "Replay a package or linked project with minechip link verify PATH.",
    )
    parser.add_argument("source", type=Path, help="signed transmitting project or macro ZIP")
    parser.add_argument("sink", type=Path, help="signed receiving project or macro ZIP")
    parser.add_argument(
        "--connect", required=True, metavar="OUT:IN", help="source lamp to sink lever"
    )
    parser.add_argument(
        "--link-span",
        "--span",
        type=int,
        default=69,
        help="launch repeater to receiving socket, 7..256",
    )
    parser.add_argument("--io", choices=["pads", "rail"], default="pads")
    parser.add_argument("--top", default="linked")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--world", "--lab", action="store_true")
    parser.add_argument("--no-install", action="store_true", help="world ZIP only (default)")
    parser.add_argument("--runs", type=int, choices=range(1, 21), default=2)
    add_target_option(parser)
    args = parser.parse_args(argv)
    send, _, receive = args.connect.partition(":")
    if not pnr.terminal(send) or not pnr.terminal(receive):
        parser.error("expected --connect OUT:IN using port names or indexed bits")
    compile_link(
        args.source,
        args.sink,
        args.out,
        send=send,
        receive=receive,
        top=args.top,
        io=args.io,
        span=args.link_span,
        version=args.target_version,
        world=args.world,
        runs=args.runs,
    )
    return 0
