"""Measure, sign off or audit the optional Weave/ABC production portfolio."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from time import perf_counter_ns
from zipfile import ZipFile

import z3

from rededa import formal

from . import audit
from .capture import (
    DATA,
    PINNED,
    capture,
    digest,
    ensure,
    put,
    raw,
    single_core,
    sources,
)


def _points(out, top):
    return out / "points" / (top + ".zip")


def _proofs(out, top):
    return out / "proofs" / (top + ".zip")


def _ids(case):
    return sorted({g["winner"]["point"] for g in case["groups"].values()})


def _check_assembly(z, top, source):
    case, rows = audit.analyze(z, top, source)
    case["points_sha256"] = digest(Path(z.filename).read_bytes())
    return case, rows


def _prove(work, raw_points, case, rows, source, out):
    top = case["top"]
    selected = {}
    # If multiple families chose precisely the same routed point, one
    # physical extraction and one complete proof certify that shared point.
    for n in _ids(case):
        start = perf_counter_ns()
        graph = audit.measure(raw_points, n, rows[n])
        root = work / str(n)
        root.mkdir()
        (root / "physical.json").write_bytes(raw(graph))
        result = formal.prove(source, top, graph, root / "formal", timeout_ms=60000, proof_engine="yosys-z3")
        ensure(
            result["status"] == "PROVED",
            f"{top}/{n}: {result.get('reason', result['status'])}",
        )
        selected[str(n)] = {
            "status": result["status"],
            "checked_bits": result["checked_bits"],
            "miter_sha256": result["miter_sha256"],
            "extraction_and_proof_ns": perf_counter_ns() - start,
        }
    with ZipFile(_proofs(out, top), "x") as evidence:
        put(evidence, "points.sha256", case["points_sha256"].encode())
        put(evidence, "proofs.json", raw(selected))
        for f in sorted(work.rglob("*")):
            if f.is_file() and f.name != "gold.log":
                put(evidence, f.relative_to(work).as_posix(), f.read_bytes())
    return selected


def _details(out, top, case, selected):
    case["proofs"] = selected
    case["proofs_sha256"] = digest(_proofs(out, top).read_bytes())
    case["timing_ns"]["winner_checks"] = sum(
        r["extraction_and_proof_ns"] for r in selected.values()
    )


def signoff(folder):
    out = Path(folder)
    paths = sources()
    ensure(
        all(_points(out, top).is_file() for top in paths),
        "finish the nine captures first",
    )
    ensure(
        not any((out / f).exists() for f in ("summary.json", "results.csv", "proofs")),
        "would overwrite an existing measurement",
    )
    (out / "proofs").mkdir()
    cases = {}
    for top, source in paths.items():
        with (
            ZipFile(_points(out, top)) as z,
            tempfile.TemporaryDirectory(prefix="rededa-portfolio-signoff-") as temp,
        ):
            case, rows = _check_assembly(z, top, source)
            selected = _prove(Path(temp), z, case, rows, source, out)
            _details(out, top, case, selected)
            cases[top] = case
            print(
                top,
                len(selected),
                "distinct winners PROVED",
                {g: r["winner"]["score"] for g, r in case["groups"].items()},
                flush=True,
            )
    table = audit.spreadsheet(cases)
    manifest = {
        "version": 1,
        "frozen_sha256": PINNED,
        "audit_sha256": {
            p.name: digest(p.read_bytes())
            for p in (Path(__file__), Path(audit.__file__))
        },
        "cases": cases,
        "summary": audit.summarize(cases),
        "csv_sha256": digest(table),
    }
    (out / "results.csv").write_bytes(table)
    (out / "summary.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    return manifest


def _validate_proof(archive, n, expected, source, graph, tmp, reprove):
    prefix = str(n) + "/"

    def read(name):
        return archive.read(prefix + name)

    ensure(
        json.loads(read("physical.json")) == json.loads(raw(graph)),
        "saved extracted graph differs",
    )
    report = json.loads(read("formal/equivalence.json"))
    miter = read("formal/proof.smt2")
    fields = [
        graph[k] for k in ("inputs", "outputs", "state", "next", "clock", "nodes")
    ]
    pins = digest(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode())
    content = source.read_bytes()
    ensure(
        report["top"] == source.stem
        and report["status"] == expected["status"] == "PROVED"
        and report["physical_graph_sha256"] == pins
        and report["reference_json_sha256"] == digest(read("formal/gold.json"))
        and report["rtl_sha256"] == digest(len(content).to_bytes(8, "big") + content)
        and content == read("formal/rtl/gold.sv")
        and report["checked_bits"] == expected["checked_bits"] == len(graph["outputs"])
        and report["miter_sha256"] == expected["miter_sha256"] == digest(miter),
        "proof correspondence mismatch",
    )
    solver = z3.Solver()
    solver.set(timeout=60000)
    solver.from_string(miter.decode("utf8"))
    ensure(solver.check() == z3.unsat, "solver did not replay UNSAT")
    if reprove:
        again = formal.prove(source, source.stem, graph, tmp / str(n), timeout_ms=60000)
        ensure(again["status"] == "PROVED", f"fresh proof failed: {source.stem}/{n}")


def verify(folder=DATA, *, reprove=False, all_points=False):
    """Recompute eligibility, scores, winners, durations and proof checks from the captures."""
    paths = sources()
    out = Path(folder)
    saved = json.loads((out / "summary.json").read_bytes())
    ensure(
        saved["frozen_sha256"] == PINNED and list(paths) == list(saved["cases"]),
        "different experiment",
    )
    cases = {}
    for top, source in paths.items():
        with (
            ZipFile(_points(out, top)) as z,
            ZipFile(_proofs(out, top)) as ev,
            tempfile.TemporaryDirectory(prefix="rededa-portfolio-audit-") as temp,
        ):
            case, rows = _check_assembly(z, top, source)
            ensure(
                ev.testzip() is None and len(ev.namelist()) == len(set(ev.namelist())),
                "invalid proof archive",
            )
            ensure(
                ev.read("points.sha256").decode() == case["points_sha256"],
                "different search record",
            )
            selected = json.loads(ev.read("proofs.json"))
            ids = _ids(case)
            ensure(list(selected) == list(map(str, ids)), "wrong winners were proved")
            for n, row in enumerate(rows):
                if n in ids or (all_points and "score" in row):
                    graph = audit.measure(z, n, row)
                    if n in ids:
                        _validate_proof(
                            ev, n, selected[str(n)], source, graph, Path(temp), reprove
                        )
            _details(out, top, case, selected)
            ensure(case == saved["cases"][top], f"derived case changed: {top}")
            cases[top] = case
    table = audit.spreadsheet(cases)
    ensure(
        (out / "results.csv").read_bytes() == table
        and digest(table) == saved["csv_sha256"],
        "CSV mismatch",
    )
    ensure(audit.summarize(cases) == saved["summary"], "summary mismatch")
    return saved["summary"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument(
        "--run",
        type=Path,
        help="perform one production search per top in a new directory",
    )
    options.add_argument(
        "--signoff",
        type=Path,
        help="prove newly captured points without running the search again",
    )
    options.add_argument(
        "--verify", type=Path, default=DATA, help="check an existing experiment"
    )
    parser.add_argument(
        "--all-points",
        action="store_true",
        help="re-extract every legal physical trial",
    )
    parser.add_argument(
        "--reprove",
        action="store_true",
        help="fresh RTL elaboration for each distinct winner",
    )
    opt = parser.parse_args(argv)
    if opt.run:
        capture(opt.run)
    if opt.run or opt.signoff:
        single_core()
        signoff(opt.run or opt.signoff)
    result = verify(
        opt.run or opt.signoff or opt.verify,
        reprove=opt.reprove,
        all_points=opt.all_points,
    )
    print("Distinct physical winners PROVED", result["distinct_winners"])
    for k, v in result["groups"].items():
        print(
            k,
            "nominal",
            v["nominal"],
            "unique",
            v["unique"],
            "legal",
            v["legal"],
            "rejected",
            v["rejected"],
        )
    for k, v in result["comparisons"].items():
        print(
            "Portfolio relative to",
            k,
            v["wins"],
            "wins",
            v["ties"],
            "ties",
            v["losses"],
            "losses",
            v["ratio_geomean"],
        )


if __name__ == "__main__":
    main()
