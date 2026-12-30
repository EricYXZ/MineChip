"""Frozen holdout. Use the mapping protocol without filling unused native slots."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import subprocess
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

import z3

from benchmarks.mapping import adapter
from benchmarks.mapping import run as m
from rededa import formal, gold, lvs, padcheck
from benchmarks.holdout.frozen_v2 import fabric

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
PLAN = HERE / "frozen.json"
PINNED_PLAN = "f5caa5c31f50a5982b2c24fc17cb180d1f69245116414e1a945518e37238d214"
FAILURES = (ValueError, RuntimeError, OSError, subprocess.SubprocessError)
ABC_SIMPLE = ("factor", "parity", "sop", "cut3", "cut4d")
ABC_BINARY = ("direct", "factor")


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# The holdout manifest belongs to the original experiment. Only resource path
# expressions in its runner moved. Keep both exact pins and the archived plan.
RUNNER = "benchmarks/mapping/run.py"
RELOCATED_RUNNER = "45b8c40dc0940bdb4a992943329e096caaa46bd80f130057938777a397a96a3d"


def _source(name):
    if name in {"rededa/selection.py", "rededa/frontend.py", "rededa/rtl.py", "rededa/fabric.py"}:
        return HERE / "frozen_v2" / Path(name).name
    if name == "rededa/logic.py":
        return m.ROOT / "src/rededa/frontend/logic.py"
    # The signed experiment used an earlier runner and mapper. Their
    # byte-exact source snapshots are data only, never executable imports.
    if name == RUNNER:
        return HERE / "frozen_v2/mapping-run.py.snapshot"
    if name == "rededa/synth.py":
        return HERE / "frozen_v2/synth.py.snapshot"
    if name == "rededa/weave26.json":
        return m.PDK
    return m.ROOT / ("src" if name.startswith("rededa/") else "") / name


def _inputs():
    _check(_sha(PLAN.read_bytes()) == PINNED_PLAN, "test plan changed")
    plan = json.loads(PLAN.read_bytes())
    _check(
        plan["settings"] == m.SETTINGS
        and plan["weights"] == list(m.optimize.WEIGHTS[m.SETTINGS["objective"]]),
        "routing/scoring protocol changed",
    )
    for name, digest in plan["mapper_source_sha256"].items():
        _check(
            _sha(_source(name).read_bytes()) == (RELOCATED_RUNNER if name == RUNNER else digest),
            f"mapper or PDK changed: {name}",
        )
    for top in plan["ordered_cases"]:
        _check(
            _sha((HERE / "rtl" / (top + ".sv")).read_bytes())
            == plan["source_sha256"][top],
            f"RTL changed: {top}",
        )
    return plan


def _reason(exc):
    return f"{type(exc).__name__}: {exc}"[:1800]


def _native(path, top, plan, pdk):
    from .frozen_v2 import rtl, selection

    g = rtl.read_design(path, top, **plan["frontend"])
    _check(not g.clock and not g.state_bits, "the holdout is combinational")
    variants = selection.candidates(
        g, pdk["fanin"], limit=5, objective=plan["settings"]["objective"]
    )
    return g, {
        mode: adapter.canonical(c, g, pdk["fanin"]) for mode, c in variants.items()
    }


def _abc_cover(net, engine, mode, interface, pdk):
    k = pdk["fanin"]
    if engine == "abc-binary" and mode == "direct":
        c = adapter.direct(net)
    else:
        c = fabric.cover(adapter.graph(net), mode, k)
    return adapter.canonical(c, interface, k)


def _compile(path, top, work, plan, pdk):
    variants = {engine: {} for engine in m.GROUPS}
    issues = {engine: {} for engine in m.GROUPS}
    info = {}
    work.mkdir(parents=True)
    (work / "input.sv").write_bytes(path.read_bytes())
    # Freeze the native candidates before ABC is invoked. A missing candidate
    # is unused budget, never a license to try another mapping strategy.
    interface = None
    try:
        interface, variants["weave"] = _native(path, top, plan, pdk)
    except FAILURES as exc:
        issues["weave"]["frontend"] = _reason(exc)
    try:
        mapped = adapter.abc(path, top, work)
    except FAILURES as exc:
        for engine in m.GROUPS[1:]:
            issues[engine]["frontend"] = _reason(exc)
    else:
        if interface is None:
            interface = mapped["binary"]
        info["yosys"] = mapped["binary"].tool
        info["abc_cells"] = {
            key: dict(Counter(op for _, op, _ in net.gates))
            for key, net in mapped.items()
        }
        for engine, key, modes in (
            ("abc-simple", "simple", ABC_SIMPLE),
            ("abc-binary", "binary", ABC_BINARY),
        ):
            for mode in modes:
                try:
                    variants[engine][mode] = _abc_cover(
                        mapped[key], engine, mode, interface, pdk
                    )
                except FAILURES as exc:
                    issues[engine][mode] = _reason(exc)
    info["inputs"] = list(interface.inputs) if interface else []
    info["outputs"] = list(interface.outputs) if interface else []
    info["cover_errors"] = {k: v for k, v in issues.items() if v}
    info["modes"] = {k: list(v) for k, v in variants.items()}
    return variants, info


def _coverage(rows, plan):
    result = {}
    for engine in m.GROUPS:
        block = [r for r in rows if r["engine"] == engine]
        cap = plan["physical_trial_cap"][engine]
        _check(len(block) <= cap, "trial budget exceeded")
        result[engine] = {
            "budget": cap,
            "unused": cap - len(block),
            "trials": len(block),
            "legal": sum("score" in r for r in block),
            "rejected": sum("rejected" in r for r in block),
            "reused": sum("identical_plan" in r for r in block),
        }
    return result


def _measure(path, top, work, plan, pdk):
    variants, info = _compile(path, top, work, plan, pdk)
    rows = m.search(top, variants, pdk)
    status = {}
    for engine in m.GROUPS:
        if not variants[engine]:
            status[engine] = {"status": "NO_COVER"}
        elif not any("score" in r and r["engine"] == engine for r in rows):
            status[engine] = {"status": "NO_LAYOUT"}
        else:
            best = m._select(rows, engine)
            try:
                # A failed proof is reported. Do not retry the next ranked layout.
                m._winner(
                    top, path, variants[engine][best["cover"]], best, pdk, work / engine
                )
            except FAILURES as exc:
                status[engine] = {"status": "SIGNOFF_FAILED", "error": _reason(exc)}
            else:
                status[engine] = {"status": "PROVED"}
    info["coverage"] = _coverage(rows, plan)
    info["signoff"] = status
    m._json(work / "search.json", rows)
    return info, rows


def _report(cases, all_rows):
    passed = {}
    lines = []
    for top, case in cases.items():
        winners = {}
        for engine in m.GROUPS:
            result = case["signoff"][engine]
            row = {"top": top, "engine": engine, **case["coverage"][engine], **result}
            if result["status"] == "PROVED":
                best = m._select(all_rows[top], engine)
                row.update(best)
                winners[engine] = best
            lines.append(row)
        if len(winners) == len(m.GROUPS):
            passed[top] = winners
    stats = {
        "complete": list(passed),
        "excluded": [top for top in cases if top not in passed],
        "comparison": m.summarize(passed) if passed else {},
        "coverage": {
            engine: {
                k: sum(c["coverage"][engine][k] for c in cases.values())
                for k in ("budget", "unused", "trials", "legal", "rejected", "reused")
            }
            for engine in m.GROUPS
        },
        "unique_plans": sum(
            "identical_plan" not in r for rows in all_rows.values() for r in rows
        ),
        "proved": sum(row["status"] == "PROVED" for row in lines),
    }
    buf = io.StringIO()
    header = [
        *m.FIELDS,
        "budget",
        "trials",
        "unused",
        "legal",
        "rejected",
        "reused",
        "status",
        "error",
    ]
    writer = csv.DictWriter(
        buf, fieldnames=header, extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(lines)
    return stats, buf.getvalue().encode()


def run(out):
    plan = _inputs()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    _check(not any(out.iterdir()), "use an empty directory")
    pdk = json.loads(m.PDK.read_bytes())
    meta = {
        "version": 1,
        "frozen_sha256": PINNED_PLAN,
        "versions": m._versions(),
        "cases": {},
    }
    meta["versions"]["frozen_inputs"] = plan["mapper_source_sha256"]
    for name in plan["mapper_source_sha256"]:
        path = _source(name)
        meta["versions"]["code_sha256"][path.relative_to(m.ROOT).as_posix()] = _sha(path.read_bytes())
    meta["versions"]["code_sha256"]["benchmarks/holdout/run.py"] = _sha(
        Path(__file__).read_bytes()
    )
    all_rows = {}
    with tempfile.TemporaryDirectory(prefix="rededa-holdout-") as tmp:
        root = Path(tmp)
        (root / "weave26.json").write_bytes(m.PDK.read_bytes())
        (root / "frozen.json").write_bytes(PLAN.read_bytes())
        for top in plan["ordered_cases"]:
            print(f"{top} | fixed covers and physical search", flush=True)
            path = HERE / "rtl" / (top + ".sv")
            case, rows = _measure(path, top, root / top, plan, pdk)
            meta["cases"][top] = case
            all_rows[top] = rows
            print(
                top,
                {
                    e: (
                        m._select(rows, e)["score"]
                        if r["status"] == "PROVED"
                        else r["status"]
                    )
                    for e, r in case["signoff"].items()
                },
                flush=True,
            )
        _inputs()
        meta["summary"], table = _report(meta["cases"], all_rows)
        (root / "results.csv").write_bytes(table)
        m._json(root / "manifest.json", meta)
        with zipfile.ZipFile(out / "evidence.zip", "x") as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file() and path.name != "gold.log":
                    archive.writestr(
                        zipfile.ZipInfo(path.relative_to(root).as_posix()),
                        path.read_bytes(),
                        compress_type=zipfile.ZIP_DEFLATED,
                        compresslevel=9,
                    )
    (out / "results.csv").write_bytes(table)
    meta["archive_sha256"] = _sha((out / "evidence.zip").read_bytes())
    (out / "summary.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8", newline="\n"
    )


def _equivalence(z, top, engine, row, source, case, tmp, reprove):
    key = f"{top}/{engine}"

    def load(path):
        return json.loads(z.read(f"{key}/{path}"))

    layout = load("layout.json")
    result = lvs.extract(layout)
    pins = padcheck.verify(layout, result)
    metrics = m._metrics(layout, result, pins)
    _check(
        all(row[k] == v for k, v in metrics.items()), f"physical metrics changed: {key}"
    )
    graph = result.graph
    _check(
        json.loads(json.dumps(graph)) == load("physical.json"), f"graph mismatch: {key}"
    )
    fields = [
        graph[k] for k in ("inputs", "outputs", "state", "next", "clock", "nodes")
    ]
    digest = _sha(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode())
    proof = load("formal/equivalence.json")
    smt = z.read(f"{key}/formal/proof.smt2")
    _check(
        proof["top"] == top
        and proof["status"] == row["formal"] == "PROVED"
        and proof["physical_graph_sha256"] == digest
        and proof["reference_json_sha256"] == _sha(z.read(f"{key}/formal/gold.json"))
        and proof["rtl_sha256"] == _sha(len(source).to_bytes(8, "big") + source)
        and proof["miter_sha256"] == _sha(smt)
        and proof["checked_bits"] == len(case["outputs"]),
        f"proof inputs changed: {key}",
    )
    solver = z3.Solver()
    solver.set(timeout=60000)
    solver.from_string(smt.decode())
    _check(solver.check() == z3.unsat, f"proof replay failed: {key}")
    if reprove:
        path = tmp / (top + ".sv")
        path.write_bytes(source)
        report = formal.prove(path, top, graph, tmp / key, proof_engine="yosys-z3")
        _check(report["status"] == "PROVED", f"fresh proof failed: {key}")


def _verify_case(z, top, case, rows, plan, pdk, tmp, reprove):
    path = HERE / "rtl" / (top + ".sv")
    source = z.read(f"{top}/input.sv")
    _check(source == path.read_bytes(), f"source mismatch: {top}")
    _check(case["coverage"] == _coverage(rows, plan), f"coverage mismatch: {top}")
    _check([r["index"] for r in rows] == list(range(len(rows))), "trial index mismatch")
    if case["modes"]["weave"]:
        interface, native = _native(path, top, plan, pdk)
        _check(
            list(native) == case["modes"]["weave"], f"native candidates changed: {top}"
        )
        _check(
            list(interface.inputs) == case["inputs"]
            and list(interface.outputs) == case["outputs"],
            "ports changed",
        )
    else:
        interface = None
        _check("weave" in case["cover_errors"], "unexplained missing native modes")
    expected = []
    for engine in m.GROUPS:
        modes = case["modes"][engine]
        grid = m._grids(len(case["inputs"]), len(case["outputs"]))
        if engine != "weave":
            allowed = ABC_SIMPLE if engine == "abc-simple" else ABC_BINARY
            errors = case["cover_errors"].get(engine, {})
            expected_modes = (
                [] if "frontend" in errors else [v for v in allowed if v not in errors]
            )
            _check(modes == expected_modes, f"ABC budget changed: {top}")
        expected.extend(
            (engine, mode, schedule, side)
            for mode in modes
            for schedule in ("early", "late")
            for side in grid
        )
        status = case["signoff"][engine]["status"]
        legal = [r for r in rows if r["engine"] == engine and "score" in r]
        if not modes:
            _check(status == "NO_COVER", "failure classification")
            continue
        if not legal:
            _check(status == "NO_LAYOUT", "invalid empty group")
            continue
        if status == "SIGNOFF_FAILED":
            _check(bool(case["signoff"][engine].get("error")), "no signoff error")
            continue
        best = m._select(rows, engine)
        _check(status == "PROVED" and best.get("selected"), "unverified winner")
        if engine == "weave":
            c = native[best["cover"]]
        else:
            mode = "simple" if engine == "abc-simple" else "binary"
            document = json.loads(z.read(f"{top}/{mode}.json"))
            net = gold.decode(document["modules"][top], (), tool=document["creator"])
            c = _abc_cover(net, engine, best["cover"], interface or net, pdk)
        _check(
            json.loads(json.dumps(c.as_dict()))
            == json.loads(z.read(f"{top}/{engine}/circuit.json")),
            f"winning cover changed: {top}/{engine}",
        )
        _equivalence(z, top, engine, best, source, case, tmp, reprove)
    actual = [(r["engine"], r["cover"], r["schedule"], r["grid"]) for r in rows]
    _check(expected == actual, f"missing trial: {top}")
    for r in rows:
        _check(
            r["top"] == top and (("rejected" in r) != ("score" in r)),
            "invalid trial outcome",
        )
        if "score" in r:
            _check(
                r["score"] == m.optimize.score(r, plan["settings"]["objective"]),
                "score changed",
            )
        if "identical_plan" in r:
            p = r["identical_plan"]
            _check(
                0 <= p < r["index"]
                and rows[p].get("score") == r.get("score")
                and rows[p].get("rejected") == r.get("rejected"),
                "invalid reuse",
            )


def verify(folder=DATA, *, reprove=False):
    plan = _inputs()
    folder = Path(folder)
    pdk = json.loads(m.PDK.read_bytes())
    meta = json.loads((folder / "summary.json").read_bytes())
    _check(
        meta.pop("archive_sha256") == _sha((folder / "evidence.zip").read_bytes()),
        "different archive",
    )
    all_rows = {}
    with (
        zipfile.ZipFile(folder / "evidence.zip") as z,
        tempfile.TemporaryDirectory(prefix="rededa-holdout-check-") as tmp,
    ):
        _check(
            z.testzip() is None and len(z.namelist()) == len(set(z.namelist())),
            "zip corruption",
        )
        _check(meta == json.loads(z.read("manifest.json")), "manifest changed")
        _check(
            meta["frozen_sha256"] == PINNED_PLAN
            and z.read("frozen.json") == PLAN.read_bytes(),
            "wrong plan",
        )
        _check(z.read("weave26.json") == m.PDK.read_bytes(), "PDK changed")
        _check(list(meta["cases"]) == plan["ordered_cases"], "holdout list changed")
        for top, case in meta["cases"].items():
            rows = json.loads(z.read(f"{top}/search.json"))
            _verify_case(z, top, case, rows, plan, pdk, Path(tmp), reprove)
            all_rows[top] = rows
        summary, table = _report(meta["cases"], all_rows)
        _check(summary == meta["summary"], "summary mismatch")
        _check(
            table == z.read("results.csv") == (folder / "results.csv").read_bytes(),
            "CSV mismatch",
        )
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    op = parser.add_mutually_exclusive_group()
    op.add_argument(
        "--run", type=Path, help="use a new empty directory for the complete suite"
    )
    op.add_argument("--verify", type=Path, default=DATA, help="verify existing archive")
    parser.add_argument(
        "--reprove", action="store_true", help="also elaborate original RTL again"
    )
    args = parser.parse_args(argv)
    if args.run:
        run(args.run)
    stats = verify(args.run or args.verify, reprove=args.reprove)
    print(
        "Proved",
        stats["proved"],
        "complete cases",
        stats["complete"],
        "excluded",
        stats["excluded"],
    )
    print("Coverage", stats["coverage"])
    for name, r in stats["comparison"].items():
        print(
            name,
            r["win"],
            "wins",
            r["tie"],
            "ties",
            r["loss"],
            "losses",
            r["ratio_geomean"],
        )


if __name__ == "__main__":
    main()
