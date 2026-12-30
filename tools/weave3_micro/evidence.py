"""Create a compact cross-checkable summary from a fully replayed campaign."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import zipfile

from minechip.paths import ROOT

from .__main__ import CASES, PRIMARY, campaign
from .meter import digest, require, save


def combine(result, directory):
    """Preserve rejected and noisy trials separately and never pool invalid sets."""
    records, paired = [], []
    used = set()
    for comparison in result["sets"]:
        for name in comparison["takes"]:
            require(name not in used, "same Java process used in more than one comparison")
            used.add(name)
            row = json.loads((directory / f"{name}.json").read_bytes())
            records.append({k: v for k, v in row.items() if k != "host"} | {
                "counted": comparison["valid"], "host_valid": row["host"]["valid"],
                "host_sha256": digest(directory / f"{name}.host.json"),
            })
        if comparison["valid"]:
            paired.extend(comparison["adjacent_gains"])
    counts = Counter(r["board"] for r in records if r["counted"])
    require(counts["A"] == counts["B"] and counts["A"] in (2, 4), "no complete valid ABBA")
    require((len(paired) == 4 and min(paired) > 0 and result["sets"][-1]["passed"])
            == (result["status"] == "ADMIT"), "admission differs from paired evidence")
    summary = {}
    for name, board in result["sets"][-1]["boards"].items():
        rows = [r for r in records if r["board"] == name and r["counted"]]
        cycles = sum(r["cycles"] for r in rows)
        seconds = sum(r["elapsed_ns"] for r in rows) / 1e9
        summary[name] = dict(
            **{k: board[k] for k in ("blocks", "size", "volume", "chunks", "details")},
            cycles=cycles, measured_delay_rt=max(r["observed_delay_rt"] for r in rows),
            peak_per_gt=max(r["peak_per_gt"] for r in rows),
            peak_neighbors_per_gt=max(r["peak_neighbors_per_gt"] for r in rows),
            extra_edge_pairs=sum(r["extra_edge_pairs"] for r in rows),
            calls_per_cycle=sum(r["neighbor_calls"] for r in rows) / cycles,
            gt_per_s=sum(r["ticks"] for r in rows) / seconds, hz=cycles / seconds,
            worst_set_jitter=max(r["boards"][name]["jitter"] for r in result["sets"] if r["valid"]),
        )
    return dict(status=result["status"], boards=summary, paired_gains=paired,
                gates=[dict(order=r["order"], **r["gates"]) for r in result["sets"]], takes=records)


def export(root, *, attempts=4, archive=None, cases=PRIMARY):
    data = {}
    for name in cases:
        require(name in CASES and name not in data, "unrecognized or repeated case")
        result = campaign(root, name, attempts=attempts, replay=True)
        require(result["status"] != "INVALID", f"no valid classification for {name}")
        data[name] = combine(result, root / name)
    if archive:
        # Include observation files only. Never distribute game, client, mod,
        # user settings, player or session files from the lab directories.
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for name, case in data.items():
                for item in ("takes.json", "result.json"):
                    z.write(root / name / item, f"{name}/{item}")
                for take in case["takes"]:
                    folder = take["take"]
                    for suffix in (".host.json", ".json"):
                        z.write(root / name / (folder + suffix), f"{name}/{folder}{suffix}")
                    for item, sha in take["hashes"].items():
                        path = ROOT / "build/lab" / folder / item
                        require(digest(path) == sha, "capture changed during packaging")
                        z.write(path, f"{name}/{folder}/{item}")
        with zipfile.ZipFile(archive) as z:
            require(z.testzip() is None, "damaged capture archive")
    return dict(format="minechip/weave3-micro-summary-1", game="Java 26.4", cases=data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--attempts", type=int, default=4)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--case", action="append", choices=list(CASES))
    args = parser.parse_args(argv)
    data = export(args.campaign, attempts=args.attempts, archive=args.archive, cases=args.case or PRIMARY)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    save(args.out, data)


if __name__ == "__main__":
    main()
