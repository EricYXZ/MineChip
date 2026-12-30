"""Record one unmodified optimize.search per frozen top, including physical failures."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from benchmarks.mapping import run as baseline
from rededa import abcmap, fabric, optimize, rtl, selection, weave

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HOLD = HERE.parent / "holdout"
PINNED = "f5caa5c31f50a5982b2c24fc17cb180d1f69245116414e1a945518e37238d214"
DATA = HERE / "data"


def ensure(valid, why):
    if not valid:
        raise ValueError(why)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def raw(x):
    return (json.dumps(x, separators=(",", ":"), ensure_ascii=False) + "\n").encode(
        "utf8"
    )


def put(z, key, data):
    z.writestr(ZipInfo(key), data, compress_type=ZIP_DEFLATED, compresslevel=6)


def single_core():
    import psutil

    process = psutil.Process()
    allowed = process.cpu_affinity()
    process.cpu_affinity([allowed[-1]])
    ensure(len(process.cpu_affinity()) == 1, "cannot limit measurement to one CPU")
    for key in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[key] = "1"
    return process.cpu_affinity()[0]


def sources():
    frozen = (HOLD / "frozen.json").read_bytes()
    ensure(digest(frozen) == PINNED, "holdout definition changed")
    meta = json.loads(frozen)
    paths = {name: HOLD / "rtl" / (name + ".sv") for name in meta["ordered_cases"]}
    for top, path in paths.items():
        ensure(
            digest(path.read_bytes()) == meta["source_sha256"][top],
            f"different RTL: {top}",
        )
    ensure(
        digest((Path(__file__).resolve().parents[1] / "holdout/frozen_v2/weave26.json").read_bytes())
        == meta["mapper_source_sha256"]["rededa/weave26.json"],
        "different PDK",
    )
    return paths


def versions():
    versions = baseline._versions()
    files = [
        "synth/selection.py",
        "synth/abcmap.py",
        "synth/refine.py",
        "pnr/sat_route.py",
        "synth/weave.py",
        "pnr/checkpoint.py",
    ]
    for f in [Path(__file__), *(ROOT / "src/rededa" / name for name in files)]:
        versions["code_sha256"][f.resolve().relative_to(ROOT).as_posix()] = digest(
            f.read_bytes()
        )
    return versions


def layout(top, chip):
    # Retain the actual block positions and block states. Do not give the
    # independent extractor equations, labels or the mapper circuit.
    return {
        "format": "weave/2",
        "top": top,
        "inputs": chip.inputs,
        "outputs": chip.outputs,
        "pads": chip.pads,
        "registers": chip.registers,
        "events": chip.events,
        "clock": chip.clock,
        "low": chip.low,
        "high": chip.high,
        "size": chip.size,
        "blocks": [[*pos, b] for pos, b in chip.blocks.items()],
    }


class Recorder(list):
    """Read-only observation. The wrapped functions return their original objects."""

    def __init__(self, top, g, z):
        super().__init__()
        self.top = top
        self.g = g
        self.z = z
        self.active = None
        self.chip = None
        self.circuits = {}
        self.timing = {
            "native_mapping": 0,
            "abc_mapping": 0,
            "other_native_mapping": 0,
            "capture": 0,
        }
        self.trial_ns = []

    def finish(self):
        if self.active is None:
            return
        now = perf_counter_ns()
        self.trial_ns.append(now - self.active)
        self.active = None
        row = self[-1]
        ensure(("score" in row) != ("rejected" in row), "incomplete physical result")
        if "score" in row:
            ensure(self.chip is not None, "accepted trial without a captured chip")
            ensure(len(self.chip.blocks) == row["blocks"], "wrong captured geometry")
            put(
                self.z, f"points/{len(self) - 1}.json", raw(layout(self.top, self.chip))
            )
        self.chip = None
        self.timing["capture"] += perf_counter_ns() - now

    def append(self, row):
        self.finish()
        super().append(row)
        self.active = perf_counter_ns()

    def observe_chip(self, fn):
        def wrapped(*args, **kw):
            self.chip = fn(*args, **kw)
            return self.chip

        return wrapped

    def observe_plan(self, fn):
        def wrapped(*args, **kw):
            self.finish()
            return fn(*args, **kw)

        return wrapped

    def observe_map(self, fn, label):
        def wrapped(g, *args, **kw):
            if g is not self.g:
                return fn(g, *args, **kw)
            self.finish()
            start = perf_counter_ns()
            mapped = fn(g, *args, **kw)
            self.timing[label] += perf_counter_ns() - start
            if label == "other_native_mapping":
                mode = args[0] if args else kw["mode"]
                self.circuits[mode] = mapped
            else:
                self.circuits.update(mapped)
            return mapped

        return wrapped

    def search(self, pdk, options, work):
        # Only these module references in this isolated process are observed.
        # No route is chosen, edited, skipped or repeated here.
        with ExitStack() as stack:
            for module, attr, wrapper in (
                (optimize, "Chip", self.observe_chip(optimize.Chip)),
                (fabric, "plan", self.observe_plan(fabric.plan)),
                (
                    fabric,
                    "cover",
                    self.observe_map(fabric.cover, "other_native_mapping"),
                ),
                (
                    selection,
                    "candidates",
                    self.observe_map(selection.candidates, "native_mapping"),
                ),
                (
                    abcmap,
                    "candidates",
                    self.observe_map(abcmap.candidates, "abc_mapping"),
                ),
            ):
                stack.enter_context(patch.object(module, attr, wrapper))
            start = perf_counter_ns()
            best, chip, result = optimize.search(
                self.g, pdk, options, self, workdir=work
            )
            self.finish()
            self.timing["search_including_capture"] = perf_counter_ns() - start
        where = next(i for i, r in enumerate(self) if r is best)
        ensure(len(self) == len(self.trial_ns), "trial timings incomplete")
        ensure(
            best.get("selected") and best["mapper"] in self.circuits,
            "unknown selected circuit",
        )
        ensure(
            best["blocks"] == len(chip.blocks) and result.stats["max_dust"] == 0,
            "unexpected physical winner",
        )
        ensure(self.circuits[best["mapper"]] == chip.plan.c, "winner circuit changed")
        self.timing["physical"] = sum(self.trial_ns)
        return where


def capture(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    ensure(not any(out.iterdir()), "choose an empty output directory")
    cpu = single_core()
    paths = sources()
    options = optimize.Options(mapper="portfolio")
    pdk = weave.load_process(weave.PDK)
    ver = versions()
    (out / "points").mkdir()
    for top, path in paths.items():
        print(f"{top} | production portfolio search on logical CPU {cpu}", flush=True)
        start = perf_counter_ns()
        graph = rtl.read_design(path, top, adder="auto", case_style="priority", frontend="slang")
        load_time = perf_counter_ns() - start
        ensure(
            not graph.clock and len(graph.nodes) <= 500,
            "expected a small combinational top",
        )
        target = out / "points" / (top + ".zip")
        with (
            tempfile.TemporaryDirectory(prefix="rededa-portfolio-") as temp,
            ZipFile(target, "x") as z,
        ):
            work = Path(temp) / "abcmap"
            log = Recorder(top, graph, z)
            best = log.search(pdk, options, work)
            meta = {
                "schema": 1,
                "top": top,
                "cpu": cpu,
                "versions": ver,
                "options": asdict(options),
                "weights": list(optimize.WEIGHTS[options.objective]),
                "frozen_sha256": PINNED,
                "rtl_sha256": digest(path.read_bytes()),
                "rtl_nodes": len(graph.nodes),
                "winner": best,
                "rows": list(log),
                "trial_ns": log.trial_ns,
                "timing_ns": {"elaboration": load_time, **log.timing},
            }
            put(z, "search.json", raw(meta))
            put(
                z,
                "circuits.json",
                raw({name: c.as_dict() for name, c in log.circuits.items()}),
            )
            put(
                z,
                "production-graph.json",
                raw(
                    {
                        "inputs": graph.inputs,
                        "outputs": graph.outputs,
                        "nodes": graph.nodes,
                    }
                ),
            )
            put(z, "input.sv", path.read_bytes())
            put(z, "weave26.json", (Path(__file__).resolve().parents[1] / "holdout/frozen_v2/weave26.json").read_bytes())
            for f in sorted(work.iterdir()):
                if f.is_file():
                    put(z, "abcmap/" + f.name, f.read_bytes())
        row = log[best]
        print(
            top,
            row["mapper"],
            row["score"],
            len(log),
            "physical trials",
            round(log.timing["search_including_capture"] / 1e9, 2),
            "s",
            flush=True,
        )
    ensure(list(sources()) == list(paths), "input files changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    capture(parser.parse_args().out)
