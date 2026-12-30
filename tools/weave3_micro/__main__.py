"""Run or replay isolated, matched Java 26.4 interconnect and clock trials.

Each letter is a fresh game process. Only real lever drives and lamp reads
cross the test boundary. The estimated RT bound never supplies a timer.
"""

from __future__ import annotations

import argparse
from importlib import import_module
import json
from pathlib import Path
import statistics
import uuid

from minechip.paths import ROOT
from rededa.export import runtime

from .meter import audit, measure, prepare, require, save, source
from .model import check_pair

CASES = {
    "word8": ("word", 1024, 192), "word16": ("word", 832, 192),
    "word32": ("word", 640, 192),
    "dust4": ("dust", 3072, 512), "dust8": ("dust", 2048, 384),
    "dust12": ("dust", 1536, 256), "rail": ("trunks", 1792, 384),
    "wall": ("trunks", 1536, 384), "hex32": ("hexbus", 1024, 192),
}
PRIMARY = tuple(CASES)
# Additional candidates use the same independent timing and replay rules.
# A replay of the original qualification must still address exactly its
# original fixtures. Select an extension with an explicit --case.
CASES["diagonal"] = ("diagonal", 2048, 384)


def fixtures(name, cycles, warmup):
    module = import_module("." + CASES[name][0], package=__package__)
    count = cycles + warmup + 1
    return check_pair(module.pairs(count)[name], count)


def summarize(pair, runs, order):
    require(order in ("ABBA", "BAAB") and len(runs) == 4
            and "".join(r["board"] for r in runs) == order
            and len({r["take"] for r in runs}) == 4, "invalid trial order or repeated take")
    require(len({(r["cycles"], r["warmup"]) for r in runs}) == 1, "unequal sample lengths")
    results = {}
    for key, fixture in zip("AB", pair, strict=True):
        records = [r for r in runs if r["board"] == key]
        elapsed = sum(r["elapsed_ns"] for r in records)
        cycles = sum(r["cycles"] for r in records)
        ticks = sum(r["ticks"] for r in records)
        rates = [r["cycles"] * 1e9 / r["elapsed_ns"] for r in records]
        require(min(rates) > 0, "empty trial")
        for metric in ("ticks", "neighbor_calls", "peak_per_gt", "output_edges",
                       "extra_edge_pairs", "observed_delay_rt"):
            require(records[0][metric] == records[1][metric], f"nonrepeatable {key} {metric}")
        times = [r["elapsed_ns"] for r in records]
        results[key] = dict(
            **fixture.geometry, details=fixture.details, elapsed_ns=elapsed, cycles=cycles,
            hz=cycles * 1e9 / elapsed, take_hz=rates, jitter=(max(times)-min(times))/min(times),
            gt_per_s=ticks * 1e9 / elapsed, gt_per_cycle=ticks / cycles,
            calls_per_cycle=sum(r["neighbor_calls"] for r in records) / cycles,
            **{k: records[0][k] for k in ("peak_per_gt", "peak_neighbors_per_gt",
                                         "extra_edge_pairs", "observed_delay_rt")},
        )
    a, b = results.values()
    comparisons = []
    for first, second in (runs[:2], runs[2:]):
        old, new = sorted([first, second], key=lambda x: x["board"])
        comparisons.append(old["elapsed_ns"] / new["elapsed_ns"] - 1)
    valid = all(r["host"]["valid"] for r in runs) and max(a["jitter"], b["jitter"]) <= 0.10
    # Throughput must improve in both adjacent comparisons. Check physical
    # costs independently, before deciding whether another reversed set is due.
    gates = dict(clean_stable=valid, faster_pairs=min(comparisons) > 0,
                 fewer_calls=b["calls_per_cycle"] < a["calls_per_cycle"],
                 no_extra_transitions=b["extra_edge_pairs"] == 0,
                 no_delay_penalty=b["observed_delay_rt"] <= a["observed_delay_rt"])
    if b["details"].get("dust_per_lane"):
        gates["faster_game_ticks"] = b["gt_per_s"] > a["gt_per_s"]
    if "pulse_sources" in b["details"]:
        gates["shared_word"] = (b["details"]["pulse_sources"] == 1
                                and b["details"]["control_sockets"] < a["details"]["control_sockets"]
                                and b["blocks"] < a["blocks"])
    return dict(order=order, boards=results, adjacent_gains=comparisons, valid=valid,
                gates=gates, passed=all(gates.values()), takes=[r["take"] for r in runs])


def _read(path):
    return json.loads(path.read_bytes())


def _replay(folder, pair, name, label, warmup):
    require(Path(name).name == name and name.startswith("w3_"), "invalid take reference")
    record = _read(folder / f"{name}.json")
    require(record["take"] == name and record["label"] == label and record["board"] == label[-1],
            "reordered measurement")
    host = _read(folder / f"{name}.host.json")
    require(host == record["host"] and host["samples"], "missing host record")
    observed = audit(ROOT / "build/lab" / name, pair["AB".index(label[-1])], warmup)
    require(all(record[k] == v for k, v in observed.items()), "raw telemetry mismatch")
    return record


def _exclude_incomplete(directory, manifest, takes):
    """Never pair a pre-interruption take with a later resumed session."""
    partial = {}
    for prefix in {label.rsplit("_", 1)[0] for label in takes}:
        order = prefix.split("_", 1)[0]
        expected = {f"{prefix}_{i}{k}" for i, k in enumerate(order)}
        present = expected & takes.keys()
        if len(present) < 4:
            partial.update({label: takes[label] for label in sorted(present)})
    if partial:
        save(directory / f"interrupted-{uuid.uuid4().hex[:10]}.json", partial)
        for label in partial:
            del takes[label]
        save(manifest, takes)


def campaign(folder, name, *, attempts=3, replay=False):
    """Resume only complete, independently replayed takes. Retain invalid sets."""
    directory = folder / name
    directory.mkdir(parents=True, exist_ok=True)
    _, cycles, warmup = CASES[name]
    pair = fixtures(name, cycles, warmup)
    for key, board in zip("AB", pair, strict=True):
        build = directory / key
        if not build.exists() and not replay:
            prepare(build, board)
        place, vectors = source(board)
        require((build / "place.mcfunction").read_text() == place
                and (build / "test.txt").read_text() == vectors, "fixture drift: choose fresh output")
    manifest = directory / "takes.json"
    takes = _read(manifest) if manifest.exists() else {}
    if not replay:
        _exclude_incomplete(directory, manifest, takes)
    reports, passed = [], False
    for order in ("ABBA", "BAAB"):
        for trial in range(attempts):
            runs = []
            for i, key in enumerate(order):
                label = f"{order}_{trial}_{i}{key}"
                if label in takes:
                    record = _replay(directory, pair, takes[label], label, warmup)
                else:
                    require(not replay, f"missing take {name} {label}")
                    record = measure(directory / key, pair["AB".index(key)], label, warmup)
                    takes[label] = record["take"]
                    save(manifest, takes)
                runs.append(record)
                print(f"{name} {label} {record['hz']:.4f} Hz, {record['gt_per_s']:.1f} GT/s,"
                      f" {record['calls_per_cycle']:.2f} calls, clean={record['host']['valid']}",
                      flush=True)
            report = summarize(pair, runs, order)
            reports.append(report)
            print(f"{name} {order} attempt {trial + 1} {report['gates']}", flush=True)
            if report["valid"]:
                break
        if not report["passed"]:
            break
        if order == "BAAB":
            passed = True
    valid = [r for r in reports if r["valid"]]
    qualified = passed and len(valid) == 2
    status = "ADMIT" if qualified else "REJECT" if reports[-1]["valid"] else "INVALID"
    result = dict(format="minechip/weave3-micro-1", name=name, game="Java 26.4", status=status,
                  cycles=cycles, warmup=warmup, sets=reports)
    if valid:
        result["min_paired_gain"] = min(x for r in valid for x in r["adjacent_gains"])
        result["median_paired_gain"] = statistics.median(
            x for r in valid for x in r["adjacent_gains"])
    dest = directory / "result.json"
    if replay:
        require(result == _read(dest), f"changed {name} report")
    else:
        save(dest, result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--case", action="append", choices=list(CASES))
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    if args.attempts < 1:
        parser.error("need at least one ABBA attempt")
    if not args.replay:
        require(runtime.load()["version"] == "26.4", "wrong Java test installation")
    invalid = []
    for name in args.case or PRIMARY:
        result = campaign(args.out, name, attempts=args.attempts, replay=args.replay)
        print(f"{name}: {result['status']}", flush=True)
        if result["status"] == "INVALID":
            invalid.append(name)
    if invalid:
        parser.exit(1, "Unstable or non-idle trials: " + ", ".join(invalid) + "\n")


if __name__ == "__main__":
    main()
