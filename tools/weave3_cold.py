"""Run the public CLI in a fresh process and an empty directory for each RTL."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from math import prod
import os
from pathlib import Path
import subprocess
import sys
import time

from examples.picorv32.compare_compact import read, require, sha
from minechip.paths import ROOT
from rededa.frontend.source_set import resolve
from .quiet_host import QuietHost, clean_record
from .weave3_projection import check_projection
from .weave3_sources import check_sources


ARTIFACTS = ("layout.json", "physical.json", "place.mcfunction", "pin-map.json",
             "route.json", "osc.json", "program-rom.json")


def _serial_sources():
    """Select the modules instantiated by the compact board across directories."""
    from examples.falling.generate import sources
    from rededa.frontend import reference_rtl_parse as sv
    from rededa.frontend.source_set import _references

    pool = sources(True)
    declared = {p: sv.parse_modules([p]) for p in pool}
    owners = {key: p for p, modules in declared.items() for key in modules}
    used = set()
    pending = list(declared[pool[-1]])
    while pending:
        name = pending.pop()
        if name in used or name not in owners:
            continue
        used.add(name)
        pending.extend(_references(declared[owners[name]][name].items))
    needed = {owners[k] for k in used}
    return tuple(p.relative_to(ROOT).as_posix() for p in pool if p in needed)


def cases():
    return (
        ("combinational", ("examples/alu.sv",)),
        ("controller", ("examples/clocked/traffic_lights.sv",)),
        ("array", ("examples/macros/rtl/inline_memory.sv",)),
        ("generated-banks", ("examples/macros/rtl/generated_banks.sv",)),
        ("microcontroller", ("examples/processor/micro8s.sv",)),
        ("bit-serial", _serial_sources()),
        ("pipelined", ("examples/vexriscv/vex_well8.sv",)),
        ("rv32", ("examples/picorv32/pico_board.sv",)),
    )


def receipt(folder, top, *, released=False, portable=False):
    seal = read(folder / "closure.json")
    signed = read(folder / "signoff.json")
    proof = read(folder / "formal/equivalence.json")
    recipe = read(folder / "recipe.json")
    bindings = signed["bindings"]
    require(seal["signoff_sha256"] == sha(folder / "signoff.json")
            and all(seal[k] == signed[k] for k in signed if k != "bindings")
            and seal.get("phase") == signed.get("phase")
            and all(bindings[k] == sha(folder / k) for k in
                    ("recipe.json", "formal/equivalence.json"))
            and (portable or bindings["layout.json"] == sha(folder / "layout.json")),
            "changed cold signoff, layout, recipe or proof")
    check_projection(signed, recipe, proof)
    states = ("LAYOUT_PROVED", "CLOSED") if released else ("LAYOUT_PROVED",)
    require(seal["top"] == recipe["top"] == top and seal["status"] in states
            and prod(seal["size"]) == seal["volume"]
            and seal["lvs"] == seal["drc"] == seal["timing"]["status"] == "PASS"
            and seal["formal"]["status"] == proof["status"] == "PROVED"
            and all(seal["formal"][k] == proof[k] for k in seal["formal"])
            and seal["physical_graph_sha256"] == proof["physical_graph_sha256"]
            and proof["proof_engine"] == "redproof-native", "missing cold physical proof")
    require(not recipe["parameters"] and not recipe["defines"]
            and all(recipe["physical"].get(k) is None for k in ("grid", "floorplan")),
            "a non-default override entered a cold run")
    return dict(status=seal["status"], blocks=seal["blocks"], size=seal["size"],
                volume=seal["volume"], checked_bits=proof["checked_bits"],
                assumptions=proof["assumptions"], rtl_sha256=proof["rtl_sha256"],
                physical_graph_sha256=proof["physical_graph_sha256"],
                layout_sha256=bindings["layout.json"], recipe_sha256=bindings["recipe.json"],
                proof_sha256=bindings["formal/equivalence.json"])


def check_manifest(rows, candidate):
    """Bind the released candidate to the same cold run as the other RTLs."""
    for (family, inputs), row in zip(cases(), rows, strict=True):
        _, top = resolve([ROOT / p for p in inputs])
        require(row["top"] == top and row["family"] == family and tuple(row["inputs"]) == inputs
                and row["status"] == "LAYOUT_PROVED" and row["checked_bits"] > 0,
                "incomplete or substituted cold trial")
    require(all(rows[-1][k] == candidate[k] for k in (
        "blocks", "size", "volume", "layout_sha256", "physical_graph_sha256", "checked_bits"
    )), "the timed board differs from the cold compile")


def check(folder, candidate, *, portable=False):
    """Verify all signed cold receipts. Live runs also hash every layout and save."""
    rows = read(folder / "cold.json")
    check_manifest(rows, candidate)
    for row in rows:
        path = folder / row["top"]
        actual = receipt(path, row["top"], released=True, portable=portable)
        require(all(row[key] == value for key, value in actual.items() if key != "status"),
                "cold project changed after compilation")
        check_sources(row, read(path / "signoff.json"), read(path / "recipe.json"))
        # Preserve the domain of an inductive projection separately from
        # the physical miter, whose state count can be much smaller.
        seal = read(path / "closure.json")
        if phase := seal.get("phase"):
            row["phase"] = phase
        if actual["status"] == "CLOSED":
            require(seal["game"] == "PASS" and seal["loads"] >= 2
                    and seal["sampled_vectors"] == seal["loads"] * seal["samples_per_load"] > 0,
                    "incomplete Java qualification")
            if not portable:
                game = read(path / "report.json")["game"]
                require(game["status"] == "PASS" and game["game"] == "Java 26.4"
                        and game["world_graph_match"] and seal["loads"] == len(game["runs"])
                        and game["blocks_checked"] == seal["blocks"]
                        and seal["archive_sha256"] == sha(path / (row["top"] + ".zip")),
                        "changed Java archive or incomplete qualification")
            row["release"] = {k: seal[k] for k in ("status", "loads", "samples_per_load",
                                                   "archive_sha256", "signoff_sha256")}
    require(rows[-1].get("release") == {k: candidate[k] for k in (
        "status", "loads", "samples_per_load", "archive_sha256", "signoff_sha256"
    )}, "the sustained release was substituted")
    return rows


def run(out):
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    for family, inputs in cases():
        _, top = resolve([ROOT / p for p in inputs])
        folder = out / top
        require(not folder.exists(), "every cold trial needs a new directory")
        start = time.monotonic()
        print(f"BEGIN | {family} | {top}", flush=True)
        with (out / f"{top}.log").open("xb") as log:
            subprocess.run([sys.executable, "-X", "utf8", "-u", "-m", "minechip",
                            *inputs, "--out", str(folder)],
                           check=True, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        row = dict(family=family, top=top, inputs=inputs, **receipt(folder, top),
                   seconds=round(time.monotonic() - start, 3))
        rows.append(row)
        print(f"{row['status']} | {top} | {row['blocks']} blocks | {row['seconds']} s", flush=True)
        (out / "cold.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf8")
    return rows


def _artifacts(path):
    bindings = read(path / "signoff.json")["bindings"]
    return {name: bindings[name] for name in ARTIFACTS if name in bindings}


def check_repeat(original, evidence):
    """The first compile supplies signed hashes, never placement inputs."""
    host = evidence["host"]
    require(evidence["format"] == "minechip/cold-repeat-1" and clean_record(host),
            "second cold compile did not run on an idle host")
    duration = (datetime.fromisoformat(host["end_utc"])
                - datetime.fromisoformat(host["start_utc"])).total_seconds()
    rows = evidence["runs"]
    require(0 < sum(r["seconds"] for r in rows) <= duration + .01, "short cold host record")
    cold = read(original / "cold.json")
    check_manifest(cold, cold[-1])
    for a, b in zip(cold, rows, strict=True):
        # RedProof timings are part of the receipt and vary between processes.
        require(all(a[k] == b[k] for k in a if k not in ("proof_sha256", "seconds"))
                and b["artifacts"] == _artifacts(original / a["top"]),
                f"non-reproducible cold build: {a['top']}")


def confirm(out, original):
    """Rebuild in new processes before opening any of the previous results."""
    host = QuietHost()
    with host:
        run(out)
    rows = read(out / "cold.json")
    for row in rows:
        path = out / row["top"]
        row["artifacts"] = _artifacts(path)
        require(all(sha(path / name) == digest for name, digest in row["artifacts"].items()),
                "a repeated physical artifact changed")
    evidence = dict(format="minechip/cold-repeat-1", host=host.record, runs=rows,
                    hash_seed=os.getenv("PYTHONHASHSEED", "random"))
    (out / "repeat.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    check_repeat(original, evidence)
    print(f"PASS | {len(rows)} cold builds reproduced | {len(host.record['samples'])} host samples")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--repeat-of", type=Path, help="compare only after a new, idle-host run")
    args = parser.parse_args(argv)
    if args.repeat_of:
        require(args.out.resolve() != args.repeat_of.resolve(), "repeat needs a new directory")
        confirm(args.out, args.repeat_of)
    else:
        run(args.out)


if __name__ == "__main__":
    main()
