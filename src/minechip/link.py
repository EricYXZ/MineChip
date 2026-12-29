"""Connect signed Weave hard macros by pin or bus, or extend a fixed CPU in place."""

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
    if isinstance(spec, dict) and "instances" in spec:
        return _assemble_network(out, spec, replay)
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


def _assemble_network(out, spec, replay):
    from rededa.pnr import chip_network as network
    from rededa.verify.chip_network import model as network_model

    names = spec["instances"]
    pnr.require(
        spec["format"] == FORMAT
        and isinstance(names, list)
        and len(set(names)) == len(names)
        and all(pnr.identifier(k) for k in names),
        "invalid network instance names",
    )
    paths = {k: out / "masters" / k for k in names}
    pnr.require(
        all(path.resolve(strict=True) == path for path in paths.values()),
        "redirected master directory",
    )
    masters = {k: pnr.read_master(path) for k, path in paths.items()}
    anchors = {}
    if spec.get("reuse"):
        parent = out / "proofs" / "parent"
        receipt = lab.read(parent, "closure.json")
        old = lab.read(parent, "report.json")
        pnr.require(
            receipt["format"] == FORMAT
            and receipt["status"] in ("LAYOUT_PROVED", "CLOSED")
            and receipt["files"]["report.json"] == lab.digest(parent / "report.json"),
            "invalid parent network",
        )
        anchors = {
            name: view
            for name, view in old["incremental"]["masters"].items()
            if name in masters and masters[name].seal == view["signoff_sha256"] and "offset" in view
        }
        pnr.require(anchors, "parent has no matching fixed instances")
    layout = network.place({**spec, "anchors": anchors}, masters)
    for key, old in anchors.items():
        lab.same(layout["masters"][key], old, "fixed master " + key)
    board, physical, signals, forecast = network_model(layout, spec, masters)
    recipe = dict(
        top=spec["top"],
        physical=dict(mapper="link", io="pads", input_span=spec["span"]),
        masters=["masters/" + k for k in masters],
        connections=spec["connections"],
    )
    for name, data in (
        ("layout.json", layout),
        ("physical.json", physical.graph),
        ("process.json", next(iter(masters.values())).pdk),
        ("recipe.json", recipe),
    ):
        if replay:
            lab.same(lab.read(out, name), data, name)
        else:
            dump(out / name, data)
    board.files(out, replay=replay)
    edges, _ = network.expand(masters, spec["connections"])
    oracle = network.reference(board.top, masters, edges)
    proof = lab.proof(out, oracle, board.top, physical.graph, replay=replay)
    edge = layout["chip_network"][0]
    first = dict(
        **edge,
        send=".".join(edge["source"]),
        receive=".".join(edge["target"]),
        io="pads",
        span=spec["span"],
    )
    report = _data(
        spec,
        {**layout, "logic_link": first},
        board,
        physical,
        forecast,
        proof,
        {"status": "NOT_RUN"},
        {},
    )
    report.update(
        clock=layout["clock"],
        registers=len(layout["registers"]),
        critical_path=physical.stats["critical_path"],
    )
    report["core"].update(stages=len(masters))
    report["incremental"].update(reused_masters=len(masters), fixed=list(anchors), links=len(edges))
    return board, signals, report


def compile_network(
    instances,
    connections,
    out,
    *,
    top="linked",
    span=9,
    world=False,
    runs=2,
    version="26.4",
    reuse=None,
):
    from shutil import copyfile

    version = target(version).java
    pnr.require(not world or version == "26.4", "Java lab requires 26.4")
    out = Path(out).resolve()
    lab.fresh(out)
    pnr.require(
        len(instances) >= 2 and all(pnr.identifier(k) for k in instances), "name each hard macro"
    )
    for key, parent in instances.items():
        pnr.archive(parent, out / "masters" / key)
    if reuse:
        parent = Path(reuse).resolve(strict=True)
        stage = out / "proofs" / "parent"
        stage.mkdir(parents=True)
        for file in ("closure.json", "report.json"):
            copyfile(lab.local(parent, file), stage / file)
    spec = dict(
        format=FORMAT,
        top=top,
        io="pads",
        span=span,
        instances=list(instances),
        connections=connections,
        reuse=bool(reuse),
    )
    dump(out / "design.json", spec)
    return _finish(out, spec, version, world, runs)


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
    if any(
        meta.get("clock") or pin not in meta[key]
        for meta, pin, key in (
            (lab.read(out / "masters" / name, "layout.json"), pin, key)
            for name, pin, key in (("src", send, "outputs"), ("dst", receive, "inputs"))
        )
    ):
        pnr.require(io == "pads", "bus and clocked links use --io pads")
        spec = dict(
            format=FORMAT,
            top=top,
            io=io,
            span=span,
            instances=["src", "dst"],
            connections=[send + ":" + receive],
            reuse=False,
        )
    dump(out / "design.json", spec)
    return _finish(out, spec, version, world, runs)


def _finish(out, spec, version, world, runs):
    top, io, span = spec["top"], spec["io"], spec["span"]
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
        from . import link_overlay

        if lab.read(args.project, "design.json").get("format") == link_overlay.FORMAT:
            result = link_overlay.verify(args.project)
            print("PASS |", result["top"], "| boundary-only RedProof and extension exports")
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
    parser.add_argument("masters", nargs="+", help="projects or macro ZIPs, optionally NAME=PATH")
    parser.add_argument(
        "--overlay",
        action="store_true",
        help="expansion board for a fixed black-box core",
    )
    parser.add_argument(
        "--reuse", type=Path, help="preserve signed matching instances from this network"
    )
    parser.add_argument(
        "--connect",
        required=True,
        action="append",
        metavar="OUT:IN",
        help="repeat for additional pins or buses",
    )
    parser.add_argument(
        "--link-span",
        "--span",
        type=int,
        default=69,
        help="7..256 blocks, exact scalar span or module clearance for networks",
    )
    parser.add_argument("--io", choices=["pads", "rail"], default="pads")
    parser.add_argument("--top", default="linked")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--world", "--lab", action="store_true")
    parser.add_argument("--no-install", action="store_true", help="world ZIP only (default)")
    parser.add_argument("--runs", type=int, choices=range(1, 21), default=2)
    add_target_option(parser)
    args = parser.parse_args(argv)
    if len(args.masters) < 2:
        parser.error("at least two signed masters required")
    if (
        args.overlay
        or len(args.connect) > 1
        or len(args.masters) > 2
        or args.reuse
        or any("=" in arg for arg in args.masters)
        or "." in args.connect[0]
    ):
        if args.io != "pads":
            parser.error("network links use --io pads")
        instances = {}
        for j, entry in enumerate(args.masters):
            name, sep, path = entry.partition("=")
            if not sep:
                name, path = (("src", "dst")[j] if j < 2 else "m" + str(j)), entry
            if name in instances or not pnr.identifier(name):
                parser.error("invalid or repeated instance name")
            instances[name] = Path(path)
        if args.overlay:
            if args.world:
                parser.error(
                    "an extension requires the original core, use full link for Java qualification"
                )
            from .link_overlay import compile_overlay

            compile_overlay(
                instances,
                args.connect,
                args.out,
                top=args.top,
                span=args.link_span,
                version=args.target_version,
                reuse=args.reuse,
            )
            return 0
        compile_network(
            instances,
            args.connect,
            args.out,
            top=args.top,
            span=args.link_span,
            version=args.target_version,
            world=args.world,
            runs=args.runs,
            reuse=args.reuse,
        )
        return 0
    send, _, receive = args.connect[0].partition(":")
    if not pnr.terminal(send) or not pnr.terminal(receive):
        parser.error("expected --connect OUT:IN using port names or indexed bits")
    compile_link(
        *args.masters,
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
