"""Cross-check Slang lowering with an independent Yosys + Z3 reference.

These are front-end equivalence tests only. They do not place a circuit,
inspect Minecraft block states or claim a game result.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from rededa.formal import prove
from rededa.rtl import read_design


def as_graph(g):
    state = set(g.state_bits.values())
    return {
        "inputs": g.inputs,
        "outputs": g.outputs,
        "state": g.state_bits,
        "next": g.next_bits,
        "clock": g.clock,
        "nodes": {
            i: ("STATE" if i in state else "IN", []) if op == "IN" else (op, list(pins))
            for i, (op, pins) in g.nodes.items()
        },
    }


def write(path, data):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )


def metric(g):
    depth = {}
    ops = Counter()
    for i, (op, pins) in g.nodes.items():
        depth[i] = 0 if op in ("IN", "TRUE") else 1 + max(depth[abs(v)] for v in pins)
        ops[op] += 1
    return {
        "input_bits": len(g.inputs),
        "output_bits": len(g.outputs),
        "state_bits": len(g.state_bits),
        "logic_nodes": ops["OR"] + ops["XOR"],
        "depth": max(depth.values()),
        "aliases": len(g.outputs) - len(set(g.outputs.values())),
        "constant_outputs": sum(abs(x) == 1 for x in g.outputs.values()),
        "removed_state": len(g.dead_state),
        "unused_input_bits": len(g.unused_inputs),
        "guard_proofs": len(g.guard_proofs),
    }


def run(out, top, path, tag, parameters=None, **settings):
    trial = out / tag
    trial.mkdir(parents=True, exist_ok=True)
    g = read_design(path, top, parameters=parameters, frontend="slang", **settings)
    graph = as_graph(g)
    write(trial / "frontend.json", graph)
    write(trial / "guards.json", g.guard_proofs)
    proof = prove(path, top, graph, trial, parameters=parameters or {})
    record = {
        "design": tag,
        "status": proof["status"],
        **metric(g),
        "checked_bits": proof.get("checked_bits", ""),
        "miter_sha256": proof.get("miter_sha256", ""),
    }
    print(
        tag,
        record["status"],
        record["logic_nodes"],
        "logic nodes,",
        record["depth"],
        "DAG levels,",
        record["state_bits"],
        "state bits",
        proof.get("reason", ""),
        flush=True,
    )
    return record


def serv_inputs(repo, out):
    """Use the pinned fileset for a vendored copy, or serv.core in an upstream checkout."""
    if not (repo / "serv.core").is_file():
        pinned = HERE / "evidence/serv-source.json"
        manifest = json.loads(pinned.read_bytes())
        files = []
        for name, expected in manifest["source_sha256"].items():
            path = repo / name
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError(f"SERV fileset differs from the pinned revision: {name}")
            files.append(path)
        (out / "SERV-LICENSE.txt").write_bytes((repo / "LICENSE").read_bytes())
        (out / "serv-source.json").write_bytes(pinned.read_bytes())
        return files
    files = [
        repo / name
        for name in re.findall(
            r"^      - (rtl/serv_\w+\.v)$",
            (repo / "serv.core").read_text(encoding="utf8"),
            re.MULTILINE,
        )
    ]
    if not files:
        raise ValueError("serv.core does not define a SERV RTL fileset")
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    # Copy the permission notice alongside the independently staged reference source files.
    (out / "SERV-LICENSE.txt").write_bytes((repo / "LICENSE").read_bytes())
    write(
        out / "serv-source.json",
        {
            "repo": "https://github.com/olofk/serv",
            "revision": result.stdout.strip() if not result.returncode else None,
            "top": "serv_top",
            "license": "ISC",
            "source_sha256": {
                p.relative_to(repo).as_posix(): hashlib.sha256(
                    p.read_bytes()
                ).hexdigest()
                for p in files
            },
        },
    )
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, help="Optional checkout of olofk/serv")
    parser.add_argument(
        "--all-serv",
        action="store_true",
        help="Test W=1/4, CSR=0/1 and PRE_REGISTER=0/1",
    )
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "frontend-proof")
    parser.add_argument("--serv-only", action="store_true")
    args = parser.parse_args()
    if (args.all_serv or args.serv_only) and args.repo is None:
        parser.error("--all-serv and --serv-only need --repo")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    if not args.serv_only:
        for style in ("priority", "parallel"):
            rows.append(
                run(out, "comet", HERE / "comet.sv", "comet_" + style, case_style=style)
            )
        for n in (1, 4, 16):
            rows.append(
                run(
                    out,
                    "raster",
                    HERE / "raster.sv",
                    "raster_" + str(n),
                    {"W": 8, "LANES": n},
                    adder="prefix",
                )
            )
        source = out / "sum.sv"
        source.write_text(
            "module sum #(parameter W=64)(input [W-1:0] a,b,input cin,output [W:0] y); assign y=a+b+cin; endmodule\n"
        )
        for width in (16, 32, 64, 128):
            for adder in ("ripple", "prefix", "kogge-stone"):
                rows.append(
                    run(
                        out,
                        "sum",
                        source,
                        f"sum_{width}_{adder}",
                        {"W": width},
                        adder=adder,
                    )
                )
    if args.repo is not None:
        files = serv_inputs(args.repo.resolve(), out)
        configs = (
            [(w, c, r) for w in (1, 4) for c in (0, 1) for r in (1, 0)]
            if args.all_serv
            else [(1, 0, 1)]
        )
        for w, c, r in configs:
            params = {"W": w, "WITH_CSR": c, "PRE_REGISTER": r}
            rows.append(run(out, "serv_top", files, f"serv_w{w}_csr{c}_reg{r}", params))
    with (out / "results.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print(
        f"{sum(r['status'] == 'PROVED' for r in rows)}/{len(rows)} frontend proofs  |  {out / 'results.csv'}"
    )
    if any(r["status"] != "PROVED" for r in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
