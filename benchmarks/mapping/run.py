"""Run the serial Weave vs ABC mapper experiment or replay its archived winners."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import platform
import tempfile
import zipfile
from pathlib import Path

import pyslang
import z3

from rededa import breakout, fabric, formal, lvs, optimize, padcheck
from rededa.pnr import weave3
from rededa.voxel import Chip

from . import adapter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PDK = ROOT / "benchmarks/holdout/frozen_v2/weave26.json"
CASES = {
    **{
        k: ROOT / "examples" / (k + ".sv")
        for k in ("full_adder", "add2", "add4", "alu")
    },
    **{
        k: HERE / "rtl" / (k + ".sv")
        for k in ("mux8", "compare4", "prefix8", "decode3x8")
    },
}
SETTINGS = {
    "io": "pads",
    "base": 68,
    "seed": 17,
    "iters": 350,
    "repair": "expand",
    "router": "classic",
    "padding": 1,
    "objective": "balanced",
    "shrink_passes": 0,
}
GROUPS = ("weave", "abc-simple", "abc-binary")
METRICS = ("score", "blocks", "height", "area", "delay_rt", "volume", "active")
FIELDS = (
    "top",
    "engine",
    "cover",
    "schedule",
    "topology",
    "grid",
    "gates",
    "stages",
    "x",
    "height",
    "z",
    "blocks",
    "active",
    "area",
    "volume",
    "delay_rt",
    "score",
    "contacts",
    "formal",
)


def _check(ok, why):
    if not ok:
        raise ValueError(why)


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf8",
        newline="\n",
    )


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _grids(source_count, sink_count):
    # Both front ends see the same two square envelopes derived solely from
    # the public interface. Geometry repair can enlarge a congested solution.
    side = max(4, math.ceil(2 * math.sqrt(max(source_count, sink_count))))
    return (None, side, math.ceil(1.4 * side))


def _metrics(layout, result, pins):
    stats = result.stats
    _check(
        stats["max_dust"] == 0 and "redstone_wire" not in stats["materials"],
        "unexpected dust",
    )
    _check(
        pins["status"] == "PASS"
        and pins["contacts"] == len(layout["inputs"]) + len(layout["outputs"]),
        "incomplete physical pin cover",
    )
    mats = stats["materials"]
    active = stats["devices"] + sum(
        mats.get(k, 0) for k in ("observer", "powered_rail", "waxed_copper_bulb")
    )
    bounds = list(zip(*(r[:3] for r in layout["blocks"])))
    x, h, z = [max(axis) - min(axis) + 1 for axis in bounds]
    row = {
        "x": x,
        "height": h,
        "z": z,
        "area": x * z,
        "volume": x * h * z,
        "blocks": len(layout["blocks"]),
        "active": active,
        "delay_rt": stats["delay_rt"],
        "contacts": pins["contacts"],
        "max_dust": stats["max_dust"],
    }
    row["score"] = optimize.score(row, SETTINGS["objective"])
    return row


def _route(top, plan, side, pdk):
    if side:
        place = optimize.run_grid(plan, (side, side, 0), optimize.Options(**{k: v for k, v in SETTINGS.items() if k in optimize.Options.__dataclass_fields__}))
        place.tree = place.buried = place.ring = place.console = False
    else:
        place = weave3.edge_route(plan, seed=SETTINGS["seed"], iters=SETTINGS["iters"])
    chip = Chip(
        place, pdk, SETTINGS["io"], max(SETTINGS["base"], breakout.base_height(place))
    )
    layout = {
        "format": "weave/3",
        "top": top,
        "inputs": chip.inputs,
        "outputs": chip.outputs,
        "pads": chip.pads,
        "registers": {},
        "events": [],
        "clock": None,
        "low": chip.low,
        "high": chip.high,
        "size": chip.size,
        "blocks": [[*pos, b] for pos, b in chip.blocks.items()],
    }
    # No net names or generated equations are passed to physical extraction.
    result = lvs.extract(layout)
    pins = padcheck.verify(layout, result)
    row = _metrics(layout, result, pins)
    _check(
        row["area"] == chip.area and row["volume"] == chip.volume, "geometry mismatch"
    )
    return row, layout, result.graph


def _key(plan, side):
    return (
        side,
        tuple(plan.c.inputs.items()),
        tuple(plan.c.outputs.items()),
        tuple(plan.c.ties.items()),
        tuple(tuple(row.items()) for row in plan.rows),
    )


def _select(rows, engine):
    legal = [r for r in rows if r["engine"] == engine and "score" in r]
    _check(legal, f"no legal physical point for {engine}")
    return min(
        legal,
        key=lambda r: (r["score"], r["volume"], r["delay_rt"], r["blocks"], r["index"]),
    )


def search(top, variants, pdk):
    cache = {}
    rows = []
    for engine, circuits in variants.items():
        for mode, circuit in circuits.items():
            for late in (False, True):
                plan = fabric.plan(circuit, late)
                for side in _grids(len(circuit.inputs), len(circuit.outputs)):
                    row = {
                        "index": len(rows),
                        "top": top,
                        "engine": engine,
                        "cover": mode,
                        "gates": len(circuit.gates),
                        "stages": plan.depth,
                        "schedule": "late" if late else "early",
                        "topology": "grid",
                        "grid": side,
                    }
                    key = _key(plan, side)
                    if key not in cache:
                        try:
                            data, _, _ = _route(top, plan, side, pdk)
                        except ValueError as exc:
                            data = {"rejected": str(exc)}
                        cache[key] = (row["index"], data)
                    previous, metrics = cache[key]
                    if previous != row["index"]:
                        row["identical_plan"] = previous
                    row.update(metrics)
                    rows.append(row)
    return rows


def _winner(top, path, circuit, row, pdk, folder):
    plan = fabric.plan(circuit, row["schedule"] == "late")
    metrics, layout, graph = _route(top, plan, row["grid"], pdk)
    _check(all(row[k] == v for k, v in metrics.items()), "winner did not reproduce")
    _json(folder / "circuit.json", circuit.as_dict())
    _json(folder / "layout.json", layout)
    _json(folder / "physical.json", graph)
    proof = formal.prove(path, top, graph, folder / "formal", timeout_ms=60000)
    _check(
        proof["status"] == "PROVED",
        f"{top}/{row['engine']} independent proof: {proof['status']} {proof.get('reason', '')}",
    )
    row["formal"] = proof["status"]
    row["selected"] = True
    return dict(row)


def _best_abc(group):
    return min(
        (group[k] for k in GROUPS[1:]),
        key=lambda r: (r["score"], r["volume"], r["delay_rt"], r["blocks"]),
    )


def summarize(winners):
    result = {}
    for name in ("abc-simple", "abc-binary", "abc-best"):
        records = []
        for top, group in winners.items():
            ours = group["weave"]
            ref = _best_abc(group) if name == "abc-best" else group[name]
            delta = {k: ours[k] / ref[k] for k in METRICS}
            records.append({"top": top, "baseline": ref["engine"], "ratio": delta})
        geomean = {
            k: math.exp(sum(math.log(r["ratio"][k]) for r in records) / len(records))
            for k in METRICS
        }
        win = sum(r["ratio"]["score"] < 1 for r in records)
        tie = sum(r["ratio"]["score"] == 1 for r in records)
        result[name] = {
            "ratio_geomean": geomean,
            "win": win,
            "tie": tie,
            "loss": len(records) - win - tie,
            "per_case": records,
        }
    return result


def _versions():
    names = [
        "frontend/rtl.py",
        "frontend/logic.py",
        "frontend/slang.py",
        "synth/fabric.py",
        "synth/__init__.py",
        "synth/packing.py",
        "pnr/negotiated.py",
        "compact.cpp",
        "pnr/free_route.py",
        "pnr/weave3.py",
        "pnr/legalize.py",
        "pnr/voxel.py",
        "pnr/breakout.py",
        "synth/optimize.py",
        "verify/lvs.py",
        "verify/padcheck.py",
        "verify/gold.py",
        "verify/formal.py",
        "weave26.json",
    ]
    files = [PDK if k == "weave26.json" else ROOT / "src/rededa" / ("native" if k.endswith(".cpp") else "") / k for k in names] + [
        HERE / "adapter.py",
        HERE / "run.py",
    ]
    return {
        "python": platform.python_version(),
        "pyslang": pyslang.__version__,
        "z3": z3.get_version_string(),
        "code_sha256": {
            p.relative_to(ROOT).as_posix(): _sha(p.read_bytes()) for p in files
        },
    }


def _csv(target, winners):
    with target.open("w", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        for group in winners.values():
            writer.writerows(group.values())


def run(out, cases=CASES):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    _check(
        not any(
            (out / n).exists() for n in ("results.csv", "summary.json", "evidence.zip")
        ),
        "use a new output directory to preserve the measured run",
    )
    pdk = json.loads(PDK.read_text(encoding="utf8"))
    winners = {}
    meta = {
        "version": 1,
        "conditions": SETTINGS,
        "weights": optimize.WEIGHTS[SETTINGS["objective"]],
        "versions": _versions(),
        "cases": {},
    }
    with tempfile.TemporaryDirectory(prefix="rededa-map-") as tmp:
        tmp = Path(tmp)
        (tmp / "weave26.json").write_bytes(PDK.read_bytes())
        for top, path in cases.items():
            print(f"{top} | mapping", flush=True)
            work = tmp / top
            circuits, case = adapter.variants(path, top, work, pdk)
            case["rtl_sha256"] = _sha(path.read_bytes())
            rows = search(top, circuits, pdk)
            selected = {}
            for engine in GROUPS:
                best = _select(rows, engine)
                circuit = circuits[engine][best["cover"]]
                selected[engine] = _winner(top, path, circuit, best, pdk, work / engine)
            winners[top] = selected
            case["trials"] = {
                engine: sum(row["engine"] == engine for row in rows)
                for engine in GROUPS
            }
            case["legal"] = {
                engine: sum(row["engine"] == engine and "score" in row for row in rows)
                for engine in GROUPS
            }
            case["unique_placements"] = sum("identical_plan" not in row for row in rows)
            meta["cases"][top] = case
            _json(work / "search.json", rows)
            print(
                " | ".join(
                    [
                        top,
                        *[
                            f"{k} {v['blocks']} blocks {v['delay_rt']} RT score {v['score']}"
                            for k, v in selected.items()
                        ],
                    ]
                ),
                flush=True,
            )
        meta["comparison"] = summarize(winners)
        _csv(tmp / "results.csv", winners)
        _json(tmp / "manifest.json", meta)
        with zipfile.ZipFile(
            out / "evidence.zip", "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as z:
            for f in sorted(tmp.rglob("*")):
                if f.is_file() and f.name != "gold.log":
                    member = zipfile.ZipInfo(f.relative_to(tmp).as_posix())
                    z.writestr(
                        member,
                        f.read_bytes(),
                        compress_type=zipfile.ZIP_DEFLATED,
                        compresslevel=9,
                    )
        (out / "results.csv").write_bytes((tmp / "results.csv").read_bytes())
    meta["archive_sha256"] = _sha((out / "evidence.zip").read_bytes())
    (out / "summary.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    return meta


def verify(folder, *, reprove=False):
    """Replay the archive directly, with no dependency on any Minecraft world."""
    out = Path(folder)
    manifest = json.loads((out / "summary.json").read_text(encoding="utf8"))
    path = out / "evidence.zip"
    _check(
        manifest.pop("archive_sha256") == _sha(path.read_bytes()),
        "archive digest mismatch",
    )
    winners = {}
    with (
        zipfile.ZipFile(path) as z,
        tempfile.TemporaryDirectory(prefix="rededa-map-check-") as t,
    ):
        tmp = Path(t)

        def load(member):
            return json.loads(z.read(member))

        _check(
            z.testzip() is None and len(z.namelist()) == len(set(z.namelist())),
            "invalid archive",
        )
        _check(load("manifest.json") == manifest, "different archived run")
        _check(
            manifest["conditions"] == SETTINGS
            and manifest["weights"] == list(optimize.WEIGHTS["balanced"]),
            "physical experiment settings differ",
        )
        _check(z.read("weave26.json") == PDK.read_bytes(), "different PDK")
        for top, meta in manifest["cases"].items():
            _check(top in CASES, "unknown benchmark")
            source = z.read(f"{top}/input.sv")
            _check(
                source == CASES[top].read_bytes()
                and _sha(source) == meta["rtl_sha256"],
                "benchmark source changed",
            )
            rows = load(f"{top}/search.json")
            _check(
                len(rows) == 72 and [r["index"] for r in rows] == list(range(72)),
                "incomplete trial log",
            )
            winners[top] = {}
            for engine in GROUPS:
                winner = _select(rows, engine)
                key = f"{top}/{engine}"
                _check(
                    winner["formal"] == "PROVED" and winner["selected"],
                    f"unproved choice {key}",
                )
                layout = load(key + "/layout.json")
                result = lvs.extract(layout)
                pins = padcheck.verify(layout, result)
                metrics = _metrics(layout, result, pins)
                _check(
                    all(winner[k] == v for k, v in metrics.items()),
                    f"different physical metrics {key}",
                )
                graph = result.graph
                actual = json.loads(json.dumps(graph))
                _check(actual == load(key + "/physical.json"), f"different graph {key}")
                bundle = [
                    graph[k]
                    for k in ("inputs", "outputs", "state", "next", "clock", "nodes")
                ]
                digest = _sha(
                    json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
                )
                evidence = load(key + "/formal/equivalence.json")
                miter = z.read(key + "/formal/proof.smt2")
                _check(
                    evidence["top"] == top
                    and evidence["status"] == "PROVED"
                    and evidence["physical_graph_sha256"] == digest
                    and evidence["reference_json_sha256"]
                    == _sha(z.read(key + "/formal/gold.json"))
                    and evidence["rtl_sha256"]
                    == _sha(len(source).to_bytes(8, "big") + source)
                    and evidence["miter_sha256"] == _sha(miter)
                    and evidence["checked_bits"] == len(meta["outputs"]),
                    f"proof artifact mismatch {key}",
                )
                solver = z3.Solver()
                solver.set(timeout=60000)
                solver.from_string(miter.decode("utf8"))
                _check(
                    solver.check() == z3.unsat,
                    f"solver did not reproduce UNSAT for {key}",
                )
                if reprove:
                    src = tmp / (top + ".sv")
                    src.write_bytes(source)
                    result = formal.prove(src, top, graph, tmp / key)
                    _check(
                        result["status"] == "PROVED", f"fresh proof failed for {key}"
                    )
                winners[top][engine] = winner
        _csv(tmp / "results.csv", winners)
        _check(
            (tmp / "results.csv").read_bytes()
            == (out / "results.csv").read_bytes()
            == z.read("results.csv"),
            "CSV does not match selected placements",
        )
        _check(summarize(winners) == manifest["comparison"], "derived ratios differ")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    op = parser.add_mutually_exclusive_group()
    op.add_argument("--run", type=Path, help="run all cases and write a new comparison")
    op.add_argument(
        "--verify",
        type=Path,
        default=HERE / "data",
        help="audit saved winners and their SMT queries",
    )
    parser.add_argument(
        "--case",
        action="append",
        choices=CASES,
        help="limit a new run to specified cases",
    )
    parser.add_argument(
        "--reprove",
        action="store_true",
        help="also elaborate archived source again for every winner",
    )
    opt = parser.parse_args(argv)
    if opt.case and not opt.run:
        parser.error("--case requires --run")
    if opt.run:
        run(opt.run, {k: CASES[k] for k in (opt.case or CASES)})
    data = verify(opt.run or opt.verify, reprove=opt.reprove)
    print(
        f"PASS | {len(data['cases'])} cases | {len(data['cases']) * 3} physically extracted winning designs"
    )
    for engine, result in data["comparison"].items():
        print(
            engine,
            f"{result['win']} W, {result['tie']} T, {result['loss']} L",
            {k: round(v, 4) for k, v in result["ratio_geomean"].items()},
        )


if __name__ == "__main__":
    main()
