"""Measure native selection against fresh ABC runs with the original mapping protocol."""

from __future__ import annotations

import argparse
import json
import tempfile
import zipfile
from pathlib import Path

from benchmarks.mapping import run as mapping
from rededa import optimize, rtl, selection

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"


def _native(path, top, pdk):
    graph = rtl.read_design(path, top, adder="auto", case_style="priority", frontend="slang")
    choices = selection.candidates(
        graph, pdk["fanin"], limit=5, objective=mapping.SETTINGS["objective"]
    )
    return {
        mode: mapping.adapter.canonical(c, graph, pdk["fanin"])
        for mode, c in choices.items()
    }


def run(out, cases=mapping.CASES):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    mapping._check(
        not any(
            (out / name).exists()
            for name in ("summary.json", "results.csv", "evidence.zip")
        ),
        "choose a fresh results directory",
    )
    pdk = json.loads(mapping.PDK.read_text(encoding="utf8"))
    versions = mapping._versions()
    for source in (Path(selection.__file__), Path(__file__)):
        versions["code_sha256"][
            source.resolve().relative_to(mapping.ROOT).as_posix()
        ] = mapping._sha(source.read_bytes())
    meta = {
        "version": 1,
        "conditions": mapping.SETTINGS,
        "weights": optimize.WEIGHTS[mapping.SETTINGS["objective"]],
        "versions": versions,
        "cases": {},
        "mapper": "rededa.selection",
    }
    winners = {}
    with tempfile.TemporaryDirectory(prefix="rededa-select-") as temporary:
        root = Path(temporary)
        (root / "weave26.json").write_bytes(mapping.PDK.read_bytes())
        for top, path in cases.items():
            work = root / top
            # Freeze all native structures before ABC sees the source.
            native = _native(path, top, pdk)
            mapping._check(
                len(native) == 5, f"{top} needs five distinct covers for this protocol"
            )
            variants, case = mapping.adapter.variants(path, top, work, pdk)
            variants["weave"] = native
            case["rtl_sha256"] = mapping._sha(path.read_bytes())
            case["native_modes"] = list(native)
            rows = mapping.search(top, variants, pdk)
            selected = {}
            for engine in mapping.GROUPS:
                row = mapping._select(rows, engine)
                selected[engine] = mapping._winner(
                    top, path, variants[engine][row["cover"]], row, pdk, work / engine
                )
            winners[top] = selected
            case["trials"] = {
                e: sum(r["engine"] == e for r in rows) for e in mapping.GROUPS
            }
            case["legal"] = {
                e: sum(r["engine"] == e and "score" in r for r in rows)
                for e in mapping.GROUPS
            }
            case["unique_placements"] = sum("identical_plan" not in r for r in rows)
            meta["cases"][top] = case
            mapping._json(work / "search.json", rows)
            print(top, {e: r["score"] for e, r in selected.items()}, flush=True)
        meta["comparison"] = mapping.summarize(winners)
        mapping._csv(root / "results.csv", winners)
        mapping._json(root / "manifest.json", meta)
        with zipfile.ZipFile(out / "evidence.zip", "x") as archive:
            for f in sorted(root.rglob("*")):
                if f.is_file() and f.name != "gold.log":
                    archive.writestr(
                        zipfile.ZipInfo(f.relative_to(root).as_posix()),
                        f.read_bytes(),
                        compress_type=zipfile.ZIP_DEFLATED,
                        compresslevel=9,
                    )
        (out / "results.csv").write_bytes((root / "results.csv").read_bytes())
    meta["archive_sha256"] = mapping._sha((out / "evidence.zip").read_bytes())
    (out / "summary.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8", newline="\n"
    )


def verify(folder=DATA, *, reprove=False):
    """Recheck physical extraction, archived solver queries and native winner identity."""
    folder = Path(folder)
    meta = mapping.verify(folder, reprove=reprove)
    mapping._check(meta.get("mapper") == "rededa.selection", "wrong mapper archive")
    pdk = json.loads(mapping.PDK.read_text(encoding="utf8"))
    with zipfile.ZipFile(folder / "evidence.zip") as archive:
        for top, case in meta["cases"].items():
            variants = _native(mapping.CASES[top], top, pdk)
            rows = json.loads(archive.read(f"{top}/search.json"))
            expected = [
                (mode, schedule, side)
                for mode in variants
                for schedule in ("early", "late")
                for side in mapping._grids(len(case["inputs"]), len(case["outputs"]))
            ]
            actual = [
                (r["cover"], r["schedule"], r["grid"])
                for r in rows
                if r["engine"] == "weave"
            ]
            mapping._check(
                list(variants) == case["native_modes"]
                and len(variants) == 5
                and actual == expected,
                f"{top} native trial mismatch",
            )
            best = mapping._select(rows, "weave")
            circuit = variants[best["cover"]]
            mapping._check(
                json.loads(json.dumps(circuit.as_dict()))
                == json.loads(archive.read(f"{top}/weave/circuit.json")),
                f"{top} native cover changed",
            )
    return meta


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    op = parser.add_mutually_exclusive_group()
    op.add_argument("--run", type=Path, help="fresh directory for a new full benchmark")
    op.add_argument(
        "--verify", type=Path, default=DATA, help="existing selection archive"
    )
    parser.add_argument(
        "--reprove",
        action="store_true",
        help="regenerate the 24 RTL equivalence proofs",
    )
    args = parser.parse_args(argv)
    if args.run:
        run(args.run)
    meta = verify(args.run or args.verify, reprove=args.reprove)
    print("Verified", len(meta["cases"]), "cases")
    for name, row in meta["comparison"].items():
        print(
            name,
            row["win"],
            "wins",
            row["tie"],
            "ties",
            row["loss"],
            "losses",
            row["ratio_geomean"],
        )


if __name__ == "__main__":
    main()
