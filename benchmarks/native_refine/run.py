"""Audit the archived native sweep, or capture a new sweep in an empty directory."""

from __future__ import annotations

import argparse
import json
import tempfile
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path
from time import process_time_ns
from unittest.mock import patch
from zipfile import ZipFile

from benchmarks.portfolio import audit as physical
from benchmarks.portfolio.capture import (
    Recorder,
    digest,
    ensure,
    put,
    raw,
    single_core,
    versions,
)
from benchmarks.portfolio.run import _validate_proof
from rededa import fabric, formal, native_refine, optimize, rtl, selection, weave

from . import audit


# Keep the two host-side searches separate. Trial records, including failures,
# identify the exact physical membership of the expanded and capped groups.
def capture(source, graph, family, target, cpu):
    extra = family == "extra"

    def additional(g, fanin, **kwargs):
        return native_refine.candidates(
            g, fanin, limit=2, objective=kwargs["objective"]
        )

    options = optimize.Options(mapper="select" if extra else "auto")
    context = (
        patch.object(selection, "candidates", additional) if extra else nullcontext()
    )
    with ZipFile(target, "x") as z, context:
        rec = Recorder(source.stem, graph, z)
        try:
            rec.search(weave.load_process(weave.PDK), options, None)
        except ValueError as exc:
            if not extra or not str(exc).startswith("no legal physical plan:"):
                raise
            rec.finish()
            if not rec.circuits and not rec:
                return
            rec.timing["physical"] = sum(rec.trial_ns)
        put(
            z,
            "points.json",
            raw(
                {
                    "top": source.stem,
                    "rows": list(rec),
                    "trial_ns": rec.trial_ns,
                    "cpu": cpu,
                    "options": asdict(options),
                    "time": rec.timing,
                    "candidates": list(rec.circuits),
                }
            ),
        )
        put(z, "circuits.json", raw({k: v.as_dict() for k, v in rec.circuits.items()}))
        put(z, "input.sv", source.read_bytes())


def mappings(g, family):
    fanin = weave.load_process(weave.PDK)["fanin"]
    if family == "extra":
        result = native_refine.candidates(g, fanin)
    else:
        result = selection.candidates(g, fanin)
        result.update({m: fabric.cover(g, m, fanin) for m in audit.STANDARD})
    return json.loads(raw({k: v.as_dict() for k, v in result.items()}))


def archive(out, source, default, extra, tools):
    """Convert two strict Recorder captures into one sequential point index."""
    g = rtl.read_design(source, source.stem, adder="auto", case_style="priority", frontend="slang")
    searches = {}
    cpu = {}
    offset = 0
    with ZipFile(out / "points" / (source.stem + ".zip"), "x") as result:
        for family, src in (("default", default), ("extra", extra)):
            with ZipFile(src) as z:
                record = {}
                if z.namelist():
                    ensure(
                        z.testzip() is None
                        and z.read("input.sv") == source.read_bytes(),
                        "damaged input capture",
                    )
                    record = json.loads(z.read("points.json"))
                    ensure(record["top"] == source.stem, "different top")
                    record["circuits"] = json.loads(z.read("circuits.json"))
                    for i, row in enumerate(record["rows"]):
                        if "score" in row:
                            put(
                                result,
                                f"points/{offset + i}.json",
                                z.read(f"points/{i}.json"),
                            )
                    offset += len(record["rows"])
                searches[family] = record
            # Time a separate reproducible mapping replay. process_time avoids
            # attributing CPU consumed by another running search to this mapper.
            t = process_time_ns()
            for _ in range(3):
                generated = mappings(g, family)
                ensure(
                    generated == record.get("circuits", {}),
                    "capture differs from rerun",
                )
            cpu[family] = (process_time_ns() - t) // 3
        meta = {
            "schema": 1,
            "top": source.stem,
            "source_list": audit.PINNED,
            "versions": tools,
            "weights": list(optimize.WEIGHTS["balanced"]),
            "mapping_cpu_ns": cpu,
            "searches": searches,
        }
        put(result, "search.json", raw(meta))
        put(result, "input.sv", source.read_bytes())
        put(result, "weave26.json", weave.PDK.read_bytes())


def _bind(out, top, case):
    for folder in ("points", "proofs"):
        case[folder + "_sha256"] = digest((out / folder / (top + ".zip")).read_bytes())


def _prove(source, z, case, rows, target):
    proofs = {}
    with (
        ZipFile(target, "x") as evidence,
        tempfile.TemporaryDirectory(prefix="minechip-remap-") as tmp,
    ):
        for n in audit.winners(case):
            graph = physical.measure(z, n, rows[n])
            wd = Path(tmp) / str(n)
            proof = formal.prove(source, source.stem, graph, wd, timeout_ms=60000, proof_engine="yosys-z3")
            ensure(
                proof["status"] == "PROVED",
                f"{source.stem}/{n}: {proof.get('reason', proof['status'])}",
            )
            proofs[str(n)] = {
                k: proof[k] for k in ("status", "checked_bits", "miter_sha256")
            }
            put(evidence, f"{n}/physical.json", raw(graph))
            for key in (
                "equivalence.json",
                "gold.json",
                "gold.ys",
                "proof.smt2",
                "rtl/manifest.json",
                "rtl/gold.sv",
            ):
                put(evidence, f"{n}/formal/{key}", (wd / key).read_bytes())
        put(evidence, "proofs.json", raw(proofs))
    case["proofs"] = proofs


def signoff(out):
    """Re-extract and prove every distinct winner, including the isolated extra group."""
    out = Path(out)
    (out / "proofs").mkdir()
    cases = {}
    for top, source in audit.sources().items():
        with ZipFile(out / "points" / (top + ".zip")) as z:
            case, rows = audit.analyze(z, source)
            _prove(source, z, case, rows, out / "proofs" / (top + ".zip"))
            _bind(out, top, case)
            cases[top] = case
            print(
                top, len(case["proofs"]), "distinct physical winners PROVED", flush=True
            )
    table = audit.table(cases)
    manifest = {
        "schema": 1,
        "source_list": audit.PINNED,
        "cases": cases,
        "summary": audit.summary(cases),
        "table_sha256": digest(table),
    }
    (out / "results.csv").write_bytes(table)
    (out / "summary.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    return manifest["summary"]


def run(out):
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    ensure(not any(out.iterdir()), "use a new empty benchmark directory")
    (out / "points").mkdir()
    cpu = single_core()
    tools = versions()
    tools["code_sha256"]["src/rededa/pnr/native_refine.py"] = digest(
        Path(native_refine.__file__).read_bytes()
    )
    for top, source in audit.sources().items():
        print(f"{top} on CPU {cpu}", flush=True)
        g = rtl.read_design(source, top, adder="auto", case_style="priority", frontend="slang")
        with tempfile.TemporaryDirectory(prefix="minechip-routing-") as tmp:
            base = Path(tmp) / "baseline.zip"
            more = Path(tmp) / "extra.zip"
            capture(source, g, "default", base, cpu)
            capture(source, g, "extra", more, cpu)
            archive(out, source, base, more, tools)
    return signoff(out)


def verify(folder=audit.DATA, *, all_points=False, reprove=False, remap=False):
    """Read-only replay. Proof reruns use a new temporary directory."""
    out = Path(folder)
    saved = json.loads((out / "summary.json").read_bytes())
    cases = {}
    paths = audit.sources()
    ensure(
        saved["source_list"] == audit.PINNED and list(saved["cases"]) == list(paths),
        "case order changed",
    )
    for top, source in paths.items():
        with (
            ZipFile(out / "points" / (top + ".zip")) as z,
            ZipFile(out / "proofs" / (top + ".zip")) as ev,
            tempfile.TemporaryDirectory(prefix="minechip-replay-") as tmp,
        ):
            case, rows = audit.analyze(z, source, remap=remap)
            ensure(
                ev.testzip() is None and len(ev.namelist()) == len(set(ev.namelist())),
                "bad proof archive",
            )
            case["proofs"] = json.loads(ev.read("proofs.json"))
            winners = audit.winners(case)
            ensure(list(case["proofs"]) == [str(i) for i in winners], "wrong proof set")
            for i, row in enumerate(rows):
                if i in winners or (all_points and "score" in row):
                    graph = physical.measure(z, i, row)
                    if i in winners:
                        _validate_proof(
                            ev,
                            i,
                            case["proofs"][str(i)],
                            source,
                            graph,
                            Path(tmp),
                            reprove,
                        )
            _bind(out, top, case)
            ensure(case == saved["cases"][top], f"different recorded results for {top}")
            cases[top] = case
    table = audit.table(cases)
    ensure(
        (out / "results.csv").read_bytes() == table
        and digest(table) == saved["table_sha256"],
        "CSV mismatch",
    )
    result = audit.summary(cases)
    ensure(result == saved["summary"], "different derived summary")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", type=Path, help="run P&R and signoff in an empty directory"
    )
    parser.add_argument(
        "--data", type=Path, default=audit.DATA, help="audit an existing capture"
    )
    parser.add_argument(
        "--remap", action="store_true", help="recreate every native candidate"
    )
    parser.add_argument(
        "--all-points", action="store_true", help="re-extract every legal placement"
    )
    parser.add_argument(
        "--reprove", action="store_true", help="re-elaborate each winner from RTL"
    )
    args = parser.parse_args(argv)
    if args.run:
        run(args.run)
    result = verify(
        args.run or args.data,
        all_points=args.all_points,
        reprove=args.reprove,
        remap=args.remap,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
