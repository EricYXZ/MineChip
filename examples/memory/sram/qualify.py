"""Prove the native SRAM front end and replay its external switch workloads.

The compared implementation is the Slang graph. No P&R or Minecraft runs here.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from examples.frontend.qualify import as_graph
from rededa import formal, memrtl, rtl
from rededa.patterns import Oracle

SIZES = ((4, 4), (8, 8), (16, 8), (32, 8))


def require(ok, why):
    if not ok:
        raise ValueError(why)


def run_icarus(folder, source, top, depth, width, records):
    """Warm up by writing zeros over the pins. Compare every DOUT and every Q."""
    folder = Path(folder)
    shutil.copyfile(HERE / "tb.sv", folder / "tb.sv")
    (folder / "drive.mem").write_text(
        "".join(drive[::-1] + "\n" for drive, _, _ in records), encoding="ascii"
    )
    options = [
        "iverilog",
        "-g2012",
        "-s",
        "tb",
        f"-DTOP={top}",
        f"-DDEPTH={depth}",
        f"-DWIDTH={width}",
        f"-DCOUNT={len(records)}",
        "-o",
        "tb.vvp",
        source.name,
        "tb.sv",
    ]
    (folder / "icarus.json").write_text(
        json.dumps({"compile": options, "run": ["vvp", "tb.vvp"]}, indent=2) + "\n"
    )
    subprocess.run(options, cwd=folder, check=True, timeout=60)
    result = subprocess.run(
        ["vvp", "tb.vvp"],
        cwd=folder,
        check=True,
        timeout=60,
        capture_output=True,
        text=True,
    )
    (folder / "icarus.log").write_text(result.stdout, encoding="ascii")
    for i, (line, (_, dout, q)) in enumerate(
        zip(result.stdout.splitlines(), records, strict=True)
    ):
        require(
            line == f"{dout[::-1]} {q[::-1]}",
            f"{top} Icarus vector {i} expected dout={dout} q={q}, got {line}",
        )


def run(out, depth, width):
    top = f"sram_{depth}x{width}"
    folder = out / top
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (top + ".sv")
    path.write_text(memrtl.source(depth, width, top), encoding="utf8", newline="\n")
    checked_in = HERE / path.name
    require(
        checked_in.read_text(encoding="utf8") == path.read_text(encoding="utf8"),
        f"stale {checked_in}",
    )
    details = memrtl.write_workload(folder, depth, width)
    g = rtl.read_design(path, top)
    require(
        list(g.inputs) + [g.clock] == details["input_order"],
        f"{top} input pin mismatch",
    )
    require(list(g.outputs) == details["output_order"], f"{top} output pin mismatch")
    require(list(g.state_bits) == details["state_order"], f"{top} register mismatch")
    graph = as_graph(g)
    (folder / "frontend.json").write_text(json.dumps(graph, indent=2) + "\n")
    proof = formal.prove(path, top, graph, folder / "formal")
    require(
        proof["status"] == "PROVED", f"{top}: {proof.get('reason', proof['status'])}"
    )
    require(proof["checked_bits"] == width * (depth + 1), f"{top} incomplete proof")
    pins = SimpleNamespace(
        inputs=g.inputs, outputs=g.outputs, state=g.state_bits, clock=g.clock
    )
    oracle = Oracle(folder, top, pins)
    traces = oracle.drive(memrtl.patterns(depth, width))
    require(traces.edges == details["edges"], f"{top} edge count mismatch")
    records = []
    with (folder / "workload.csv").open(encoding="utf8", newline="") as stream:
        for i, (t, (a, b), q) in enumerate(
            zip(csv.DictReader(stream), traces.vectors, traces.states, strict=True)
        ):
            require(
                (a, b, q) == (t["drive"], t["expected"], t["expected_q"]),
                f"{top} oracle vector {i}",
            )
            records.append((a, b, q))
    final = traces.states[-1]
    require(final == details["final_q"], f"{top} retained contents mismatch")
    with (folder / "readback.csv").open(encoding="utf8", newline="") as stream:
        for row in csv.DictReader(stream):
            a = row["drive"]
            require(a[0] == a[-1] == "0", f"{top} readback attempted to write")
            b, q = oracle.step(a[:-1], final)
            require(
                (b, q) == (row["expected"], row["expected_q"]),
                f"{top} readback {row['address']}",
            )
            records.append((a, b, q))
    require(len(records) == details["vectors"] + depth, f"{top} incomplete replay")
    run_icarus(folder, path, top, depth, width, records)
    negative = ""
    if (depth, width) == SIZES[0]:
        # Deliberately misroute one D pin. DOUT alone cannot reveal this defect.
        mutant = {**graph, "next": dict(graph["next"])}
        mutant["next"]["mem[0][0]"] = mutant["next"]["mem[1][0]"]
        (folder / "defect.json").write_text(json.dumps(mutant, indent=2) + "\n")
        bad = formal.prove(path, top, mutant, folder / "defect")
        negative = bad["status"]
        require(negative == "COUNTEREXAMPLE", f"{top} miswired D pin was not rejected")
    result = {
        "top": top,
        "state_bits": len(g.state_bits),
        "compared_bits": proof["checked_bits"],
        "formal": proof["status"],
        "vectors": details["vectors"],
        "rising_edges": details["edges"],
        "writes": details["writes"],
        "readback": depth,
        "yosys_replayed": len(records),
        "icarus_replayed": len(records),
        "bad_d_pin": negative,
        "miter_sha256": proof["miter_sha256"],
    }
    print(top, result["formal"], len(records), "replayed", negative, flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "sram-proof")
    args = parser.parse_args()
    out = args.out.resolve()
    rows = [run(out, d, w) for d, w in SIZES]
    with (out / "results.csv").open("w", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with ZipFile(
        out / "sram-proofs.zip", "w", ZIP_DEFLATED, compresslevel=9
    ) as archive:
        archive.write(out / "results.csv", "results.csv")
        for row in rows:
            for path in sorted((out / row["top"]).rglob("*")):
                if path.is_file() and path.suffix in {
                    ".sv",
                    ".json",
                    ".log",
                    ".mem",
                    ".csv",
                    ".ys",
                    ".smt2",
                }:
                    archive.write(path, path.relative_to(out))


if __name__ == "__main__":
    main()
