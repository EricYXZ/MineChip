"""Offline, topology-only search for combinations of storage and word operations.

No command here changes the compiler, its floorplan, or a measured release.
Run on a prior project or replay the compact evidence without that project.
Each apparent surplus is a conditional sensitivity estimate. The named
Stage 1 experiments use different schedules and are not additive Java data.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import gzip
import json
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require

from . import domain_search_graph as graph, domain_search_cost as costing
from . import domain_search_prices as prices, domain_search_regions as groups
from . import domain_search_verify as verify, lab_io as io
from . import domain_search_masks as masks
from . import domain_search_modes as modes
from . import domain_search_footprint as footprint

FORMAT = "minechip/anonymous-domain-study-1"


def _snapshot(project, stage1, study, dest, take):
    def add(origin, path):
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        require(
            origin.is_file() and not origin.is_symlink() and not target.exists(),
            "missing, redirected or repeated domain input",
        )
        shutil.copyfile(origin, target)
        require(digest(origin) == digest(target), "incomplete domain input copy")

    for name in (
        "formal/gold.json",
        "formal/equivalence.json",
        "report.json",
        "netlist.json",
        "osc.json",
    ):
        if name != "osc.json" or (project / name).exists():
            add(project / name, Path("candidate") / name)
    for k, sub in prices.SOURCES.items():
        for name in ("selection.json", "timing/header.json", "timing/result.json"):
            add(stage1 / sub / name, Path("calibration") / sub / name)
        if k in modes.KEYS:
            modes.snapshot(stage1, sub, dest / "calibration" / sub / "timing")
    if take:
        for k in ("osc.json", "run-trace.csv", "status.json"):
            add(Path(take) / k, Path("activity") / k)
    costs = Path(prices.SOURCES["bridge"]) / "costs.json"
    add(stage1 / costs, Path("calibration") / costs)
    if study is not None:
        add(study, Path("path-study.json"))
        with (
            (project / "layout.json").open("rb") as raw,
            (dest / "candidate/layout.json.gz").open("xb") as out,
        ):
            with gzip.GzipFile(
                filename="", fileobj=out, mode="wb", mtime=0, compresslevel=3
            ) as stream:
                shutil.copyfileobj(raw, stream)


def _inventory(folder):
    paths = sorted(folder.rglob("*"))
    require(not any(p.is_symlink() for p in paths), "redirected domain archive")
    return {p.relative_to(folder).as_posix(): digest(p) for p in paths if p.is_file()}


def _cut_digest(cut):
    return io.sha(cut)


def _summary(row, rules):
    estimate = row[rules]
    return dict(
        ids=row["ids"],
        operations=row["operations"],
        q_bits=row["q_bits"],
        adc=estimate["adc"],
        dac=estimate["dac"],
        calls=estimate["linear_saved_calls"],
        blocks=estimate["linear_saved_blocks"],
        span=estimate["corridor_sensitivity"],
        compared_singly=row["marginal"][rules],
        limits=row["qualifiers"],
        cut_sha256=_cut_digest(row),
    )


def _price_stream(out, g, atoms, entries, pricebook, alternatives, *, replay):
    categories = ("independent_q", "typed_q")
    top = {key: [] for key in categories}
    boundary = {key: [] for key in categories}
    synergy = {key: [] for key in categories}
    corridors = {key: [] for key in categories}
    counts = Counter()
    statuses = Counter()
    issues = Counter()
    totals = Counter()
    single = {i: costing.cost(g, atoms, entries, pricebook, (i,)) for i in range(len(atoms))}
    with (
        out.open("rb" if replay else "xb") as file,
        gzip.GzipFile(
            filename="", fileobj=file, mode="rb" if replay else "wb", mtime=0, compresslevel=4
        ) as stream,
    ):
        for seq, ids in enumerate(alternatives, 1):
            row = costing.cost(g, atoms, entries, pricebook, ids)
            row["marginal"] = {}
            identifier = "single" if len(ids) == 1 else "joined"
            counts[identifier] += 1
            issues.update(row["qualifiers"])
            for key in categories:
                actual = row[key]
                prior = [single[i][key] for i in ids]
                marginal = dict(
                    adc_removed=sum(q["adc"] for q in prior) - actual["adc"],
                    dac_removed=sum(q["dac"] for q in prior) - actual["dac"],
                    calls=round(
                        actual["linear_saved_calls"] - sum(q["linear_saved_calls"] for q in prior),
                        6,
                    ),
                    blocks=round(
                        actual["linear_saved_blocks"]
                        - sum(q["linear_saved_blocks"] for q in prior),
                        6,
                    ),
                    all_alone_nonpositive=not any(q["positive_projection"] for q in prior),
                )
                row["marginal"][key] = marginal
            raw = json.dumps(row, separators=(",", ":"), allow_nan=False).encode("utf8") + b"\n"
            if replay:
                require(
                    stream.readline() == raw, f"domain candidate {seq} differs from the archive"
                )
            else:
                stream.write(raw)
            for key in categories:
                estimated = row[key]
                if estimated["positive_projection"]:
                    statuses[key + "_" + identifier + "_projected_positive"] += 1
                if row["interfaces"]["unexported_bits"]:
                    continue
                if identifier == "joined":
                    item = _summary(row, key)
                    changes = row["marginal"][key]
                    if (changes["adc_removed"] + changes["dac_removed"]) > 0:
                        boundary[key].append(item)
                    if estimated["positive_projection"] and changes["all_alone_nonpositive"]:
                        synergy[key].append(item)
                    span = estimated["corridor_sensitivity"]
                    if (
                        span
                        and changes["all_alone_nonpositive"]
                        and not estimated["positive_projection"]
                    ):
                        corridors[key].append(item)
                if row["parts"]:
                    top[key].append(_summary(row, key))
                totals[key + "_covered"] += int(bool(row["parts"]))
        if replay:
            require(not stream.read(1), "trailing domain records")

    def by_gain(rows):
        return sorted(rows, key=lambda n: (-n["calls"], -n["blocks"], n["ids"]))[:10]

    def by_boundary(rows):
        return sorted(rows, key=lambda n: (-n["compared_singly"]["calls"], n["ids"]))[:10]

    return dict(
        enumerated=dict(counts),
        scorable_subsets=dict(totals),
        projections=dict(statuses),
        issues=dict(issues),
        models={
            k: dict(
                projected=by_gain(top[k]),
                boundary_reuse=by_boundary(boundary[k]),
                crossing_only_count=sum(x["span"]["positive_at_reference"] for x in corridors[k]),
                shortest_crossings=sorted(
                    corridors[k],
                    key=lambda x: (
                        x["span"]["minimum_even_span"],
                        -x["span"]["channels"],
                        x["ids"],
                    ),
                )[:10],
                joined_only_count=len(synergy[k]),
                joined_only=by_gain(synergy[k]),
            )
            for k in categories
        },
    )


def run(folder, *, project=None, stage1=None, path_study=None, take=None, depth=3, replay=False):
    folder = Path(folder)
    src = folder / "inputs"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        if replay:
            depth = io.read(folder / "header.json")["depth"]
        else:
            _snapshot(
                Path(project), Path(stage1), Path(path_study) if path_study else None, src, take
            )
        project = src / "candidate"
        study = src / "path-study.json"
        header = dict(format=FORMAT, depth=depth, inputs=_inventory(src), base=io.BASE)
        io.freeze(folder / "header.json", header, replay)
        pricebook = prices.calibration(src / "calibration")
        io.freeze(folder / "prices.json", pricebook, replay)
        g, ref, topology = graph.load(project)
        ran = verify.rename(ref, g)
        verified = verify.validate(g, ref)
        atoms, entries = groups.discover(g, depth=depth)
        variants = groups.alternatives(atoms, depth=depth)
        moved = masks.audit(g, atoms, entries, pricebook)
        io.freeze(folder / "masks.json", moved, replay)
        structure = dict(
            anchors=entries,
            candidates=[dict(asdict(a), gates=sorted(a.gates)) for a in atoms],
            directed_links={str(k): sorted(v) for k, v in sorted(groups.links(atoms).items())},
        )
        io.freeze(folder / "regions.json", structure, replay)
        audit = _price_stream(
            folder / "cuts.jsonl.gz", g, atoms, entries, pricebook, variants, replay=replay
        )
        usage = verify.activity(project, g, ref, atoms, entries)
        usage["mode_sensitivity"] = modes.mix(usage, entries, pricebook)
        if (src / "activity").exists():
            extra = verify.activity(project, g, ref, atoms, entries, take=src / "activity")
            extra["mode_sensitivity"] = modes.mix(extra, entries, pricebook)
            usage["extended"] = extra
        timing = verify.physical(project, study if study.exists() else None, g, ref, atoms, entries)
        io.freeze(
            folder / "footprint.json",
            footprint.physical(project, ref, atoms, entries, pricebook),
            replay,
        )
        io.freeze(folder / "activity.json", usage, replay)
        io.freeze(folder / "critical.json", timing, replay)
        types = Counter(a.kind for a in atoms)
        result = dict(
            format=FORMAT,
            status="DEFER",
            scored=False,
            scope="bounded connected nibbles on the independent RTL reference",
            source=topology,
            renaming=ran,
            functional=verified,
            anchors=len(entries),
            operations=dict(types),
            search=audit,
            masked_nibbles=sum(len(x["moved_lanes"]) for x in moved),
            hashes={
                k: digest(folder / k)
                for k in (
                    "header.json",
                    "regions.json",
                    "prices.json",
                    "activity.json",
                    "critical.json",
                    "masks.json",
                    "footprint.json",
                    "cuts.jsonl.gz",
                )
            },
        )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(error=type(exc).__name__, message=io.public(exc), files=_inventory(folder)),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--stage1", type=Path)
    parser.add_argument("--path-study", type=Path)
    parser.add_argument(
        "--take", type=Path, help="optional completed same-source raw clock exposure"
    )
    parser.add_argument("--depth", type=int, default=3)
    args = parser.parse_args()
    if args.action == "run" and not (args.project and args.stage1):
        parser.error("run requires both --project and --stage1")
    result = run(
        args.folder,
        project=args.project,
        stage1=args.stage1,
        path_study=args.path_study,
        take=args.take,
        depth=args.depth,
        replay=args.action == "replay",
    )
    print(
        result["status"],
        result["operations"],
        result["search"]["enumerated"],
        {k: v["joined_only_count"] for k, v in result["search"]["models"].items()},
    )


if __name__ == "__main__":
    main()
