import argparse
import json
import re
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .. import check, rtl, sequential, synth, world
from ..export import dump, export, render
from ..pnr.layout import Layout

from minechip.paths import PDK as HERE, ROOT


def compile_design(
    path,
    top,
    out,
    engine="native",
    limit=1024,
    panel="auto",
    pdk_path=HERE / "java26.json",
):
    if not re.fullmatch(r"[a-zA-Z_]\w*", top) or not 2 <= limit <= 4096:
        raise ValueError("expected a simple top identifier and 2..4096 vectors")
    out.mkdir(parents=True, exist_ok=True)
    pdk = json.loads(pdk_path.read_text(encoding="utf8"))
    if (
        pdk["pitch"] < 4
        or pdk["pitch"] % 4
        or pdk["stage_height"] != 6
        or pdk["dust_power"] != 15
        or not 2 <= pdk["max_fanin"] <= 8
    ):
        raise ValueError("invalid geometry or electrical parameters for this PDK")
    options = []
    if engine == "native":
        g = rtl.read(path, top)
        ports = g.ports
        for k, speed in [(2, False), (3, False), (4, False), (4, True)]:
            nl = synth.native(g, pdk, k, speed)
            if not any(other == nl for _, other in options):
                options.append((f"cut{k}" + ("-depth" if speed else ""), nl))
    else:
        nl, ports = synth.yosys(path, top, out)
        options.append(("abc", nl))
    clock = g.clock if engine == "native" else None
    if clock:
        vectors, walk, transitions = sequential.reference(g, path, top, out, limit)
        for _, nl in options:
            sequential.align(nl)
    else:
        vectors = check.reference(path, top, ports, out, limit)
    candidates = []
    best = None
    for strategy, nl in options:
        for order in [0, 1]:
            try:
                l = Layout(nl, pdk, order, base=64 if clock else 60)
                stats = check.extract(l, vectors)
                score = l.score + pdk["weights"]["delay_rt"] * stats["delay_rt"]
                row = dict(
                    mapper=strategy,
                    order=order,
                    stages=len(l.stages) - 1,
                    gates=len(nl.cells),
                    blocks=len(l.blocks),
                    delay_rt=stats["delay_rt"],
                    score=round(score, 2),
                )
                if best is None or score < best[0]:
                    best = (score, nl, l, stats, row)
                candidates.append(row)
            except ValueError as e:
                candidates.append(dict(mapper=strategy, order=order, rejected=str(e)))
    dump(out / "candidates.json", candidates)
    if not best:
        raise ValueError(f"no valid placement: {candidates}")
    _, nl, l, stats, row = best
    if clock:
        sequential.close_loop(l, clock)
        dump(out / "transitions.json", vectors)
        vectors = walk
        stats.update(
            clock=clock,
            transitions=transitions,
            coverage="reachable transitions",
            vectors=len(walk),
            timing_scope="combinational D cone only",
            materials=dict(Counter(b.split("[")[0] for b in l.blocks.values())),
        )
    elif panel == "yes" or (
        panel == "auto"
        and len(l.stages) == 3
        and all(c["kind"] == "NOR" for c in l.cells if c["stage"] == 2)
    ):
        l = Layout(nl, pdk, row["order"], panel=True)
        stats = check.extract(l, vectors)
    period = max(40, stats["settle_gt"] + 16)
    if clock:
        period += pdk["cells"]["DFF_P"]["clock_guard_gt"] + len(l.stages) * 2
    stats.update(
        top=top,
        engine=engine,
        core=row,
        stages=len(l.stages) - 1,
        blocks=len(l.blocks),
        size=l.size,
        panel=l.panel,
        vias=len(l.vias),
        period_gt=period,
        game={"status": "NOT_RUN"},
    )
    dump(out / "netlist.json", asdict(nl))
    dump(out / "process.json", pdk)
    dump(out / "vectors.json", vectors)
    data = export(l, top, out, vectors, period)
    dump(out / "report.json", stats)
    return l, vectors, stats, data


def main(argv=None):
    a = argparse.ArgumentParser(
        description="RTL → redstone → Java 26.4 singleplayer world"
    )
    a.add_argument("rtl", type=Path)
    a.add_argument("--top", help="default: source stem")
    a.add_argument("--engine", choices=["native", "yosys"], default="native")
    a.add_argument("--out", type=Path)
    a.add_argument("--limit", type=int, default=1024)
    a.add_argument("--panel", choices=["auto", "yes", "no"], default="auto")
    a.add_argument("--pdk", type=Path, default=HERE / "java26.json")
    a.add_argument(
        "--offline",
        action="store_true",
        help="stop after extraction and RTL comparison",
    )
    a.add_argument("--world", action="store_true", help="also run the legacy Java installer")
    args = a.parse_args(argv)
    if args.world and args.offline:
        a.error("--offline cannot build a world")
    top = args.top or args.rtl.stem
    out = (
        args.out or ROOT / "build" / (top if args.engine == "native" else top + "-yosys")
    ).resolve()
    if not args.out and (out / "report.json").is_file():
        # A rerun must not mix fresh results with a previously qualified save.
        import uuid

        out = out.with_name(out.name + "-" + uuid.uuid4().hex[:8])
    l, vectors, stats, _ = compile_design(
        args.rtl, top, out, args.engine, args.limit, args.panel, args.pdk
    )
    print(
        f"{top} | {stats['stages']} stages | {len(l.blocks)} blocks | {stats['delay_rt']} RT | "
        f"{len(vectors)} {stats['coverage']} vectors",
        flush=True,
    )
    from .. import delivery
    implementation = delivery.export(out)
    for artifact in delivery.paths(out, implementation):
        print(artifact)
    if args.world:
        stats["game"] = {"status": "RUNNING"}
        dump(out / "report.json", stats)
        try:
            stats["game"] = world.run(top, out, l, vectors)
        except Exception as e:
            stats["game"] = {"status": "FAILED", "error": str(e)}
            raise
        finally:
            dump(out / "report.json", stats)
        print("Game PASS |", stats["game"]["save"])
    render(out)
    print(out / "report.json")
