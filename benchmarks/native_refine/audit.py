"""Reconstruct native trial eligibility from gates, schedules and measured sites."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict
from pathlib import Path
from statistics import geometric_mean

from benchmarks.portfolio import audit as physical
from benchmarks.portfolio.capture import digest, ensure
from benchmarks.portfolio.capture import sources as original_sources
from rededa import fabric, native_refine, optimize, rtl, selection, weave

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
PINNED = "3e2ad92c6642d70309086af4af833dd06b9c2218d6bb15e90e9f3a1610b3e683"
GROUPS = ("default", "extra", "expanded", "capped")
METRICS = ("score", "area", "volume", "blocks", "active", "delay_rt")
STANDARD = ("factor", "parity", "sop", "cut3", "cut4d")


def sources():
    frozen = (HERE / "frozen.json").read_bytes()
    ensure(digest(frozen) == PINNED, "changed experiment source list")
    base = original_sources()
    paths = {**base, **{p.stem: p for p in sorted((HERE / "rtl").glob("*.sv"))}}
    ensure(
        len(base) == 9
        and len(paths) == 15
        and {k: digest(p.read_bytes()) for k, p in paths.items()} == json.loads(frozen),
        "different RTL or case list",
    )
    return paths


def _equivalent(c, g, words):
    """Exhaustive combinational equality for every captured circuit, not just winners."""
    ensure(
        list(c.inputs) == list(g.inputs) and list(c.outputs) == list(g.outputs),
        "port mismatch",
    )
    values = {v: words[g.inputs[k]] for k, v in c.inputs.items()}
    values.update({k: words[1] if b else 0 for k, b in c.ties.items()})
    for i, gate in c.gates.items():
        w = words[1]
        for j in gate.args:
            w &= values[j]
        values[i] = w ^ (words[1] if gate.inv else 0)
    ensure(
        all(values[v] == words[g.outputs[k]] for k, v in c.outputs.items()),
        "wrong candidate function",
    )


def _sites(batch, records, graph, words, offset):
    """Identify one actual trial per unique schedule and grid of this search."""
    if not records:
        ensure(batch == "extra", "missing default search")
        return [], []
    opt = optimize.Options(mapper="auto" if batch == "default" else "select")
    expected = asdict(opt)
    # Older combinational captures predate the optional sequential console
    # depth. With no console, this option never reaches placement.
    if not expected["console"] and "console_depth" not in records["options"]:
        expected.pop("console_depth", None)
    ensure(records["options"] == expected, "non-default search options")
    modes = records["candidates"]
    ensure(modes == list(records["circuits"]), "candidate order mismatch")
    if batch == "default":
        ensure(
            tuple(modes[-5:]) == STANDARD
            and 6 <= len(modes) <= 10
            and set(modes[:-5]) <= set(selection.MODES),
            "incorrect default recipe",
        )
    else:
        ensure(
            tuple(modes) == native_refine.MODES[: len(modes)] and 1 <= len(modes) <= 2,
            "wrong refinement names",
        )
    rows = records["rows"]
    times = records["trial_ns"]
    ensure(
        len(rows) == len(times)
        and all(type(t) is int and t > 0 for t in times)
        and sum(times) == records["time"]["physical"],
        "incomplete timing records",
    )
    seen = {}
    sites = []
    for mode, model in records["circuits"].items():
        c = physical.circuit(model)
        _equivalent(c, graph, words)
        for late, schedule in [(True, "late"), (False, "early")]:
            plan = fabric.plan(c, late)
            key = tuple(tuple(row.items()) for row in plan.rows)
            terminals = (
                tuple(c.inputs.items()),
                tuple(c.outputs.items()),
                tuple(c.ties.items()),
            )
            if key in seen:
                ensure(
                    seen[key] == terminals, "identical schedule exposes different pins"
                )
                continue
            seen[key] = terminals
            for topology, grid in physical._sites(plan, opt):
                i = len(sites)
                ensure(i < len(rows), "missing placement attempt")
                r = rows[i]
                ensure(
                    (
                        r["mapper"],
                        r["schedule"],
                        r["topology"],
                        r["grid"],
                        r["gates"],
                        r["seed"],
                    )
                    == (mode, schedule, topology, grid, len(c.gates), opt.seed),
                    "schedule or placement mismatch",
                )
                ensure(
                    ("score" in r) != ("rejected" in r), "ambiguous placement outcome"
                )
                if "score" in r:
                    x, h, z = r["size"]
                    ensure(
                        r["area"] == x * z
                        and r["volume"] == x * h * z
                        and r["score"] == optimize.score(r, opt.objective),
                        "inconsistent die or score",
                    )
                sites.append(
                    ((key, topology, tuple(grid or ())), terminals, offset + i)
                )
    ensure(len(sites) == len(rows), "unattributed placement")
    legal = [i for i, r in enumerate(rows) if "score" in r]
    selected = [i for i, r in enumerate(rows) if r.get("selected")]
    expected = [min(legal, key=lambda i: rows[i]["score"])] if legal else []
    ensure(selected == expected, "recorded winner is not the production minimum")
    return sites, rows


def budgets(default, extra):
    """The capped counterfactual spends exactly the original trial count."""
    seen = {key: interface for key, interface, _ in default}
    base = [i for _, _, i in default]
    fresh = []
    for key, interface, i in extra:
        if key in seen:
            ensure(seen[key] == interface, "cross-group pin mismatch")
        else:
            fresh.append(i)
    return {
        "default": base,
        "extra": fresh,
        "expanded": base + fresh,
        "capped": (fresh + base)[: len(base)],
    }


def select(indices, rows, times):
    legal = [i for i in indices if "score" in rows[i]]
    result = {
        "points": len(indices),
        "legal": len(legal),
        "physical_ns": sum(times[i] for i in indices),
        "winner": None,
    }
    if legal:
        i = min(legal, key=lambda n: rows[n]["score"])
        r = rows[i]
        result["winner"] = {
            "point": i,
            **{
                k: r[k]
                for k in (
                    "mapper",
                    "gates",
                    "schedule",
                    "topology",
                    "grid",
                    "size",
                    *METRICS,
                )
            },
        }
    return result


def analyze(z, path, *, remap=False):
    ensure(
        z.testzip() is None and len(z.namelist()) == len(set(z.namelist())),
        "damaged points archive",
    )
    ensure(
        z.read("input.sv") == path.read_bytes()
        and z.read("weave26.json") == weave.PDK.read_bytes(),
        "changed source or process",
    )
    meta = json.loads(z.read("search.json"))
    ensure(
        meta["top"] == path.stem
        and meta["source_list"] == PINNED
        and meta["weights"] == list(optimize.WEIGHTS["balanced"]),
        "different experiment",
    )
    g = rtl.read_design(path, path.stem, adder="auto", case_style="priority")
    ensure(g.clock is None, "expected combinational graph")
    words = selection._lanes(g)
    ensure(words is not None, "unbounded exhaustive verification")
    records = meta["searches"]
    base, r0 = _sites("default", records["default"], g, words, 0)
    extra, r1 = _sites("extra", records["extra"], g, words, len(r0))
    if remap:
        from .run import mappings

        for family in ("default", "extra"):
            ensure(
                mappings(g, family) == records[family].get("circuits", {}),
                "mapping replay differs",
            )
    rows = r0 + r1
    required = {"search.json", "input.sv", "weave26.json"}
    required.update(f"points/{i}.json" for i, r in enumerate(rows) if "score" in r)
    ensure(required == set(z.namelist()), "missing or extraneous physical artifact")
    times = records["default"]["trial_ns"] + records["extra"].get("trial_ns", [])
    groups = {k: select(ids, rows, times) for k, ids in budgets(base, extra).items()}
    return {
        "groups": groups,
        "shared": len(extra) - groups["extra"]["points"],
        "rtl_sha256": digest(path.read_bytes()),
        "mapping_cpu_ns": meta["mapping_cpu_ns"],
        "recipes": {k: len(v.get("circuits", {})) for k, v in records.items()},
    }, rows


def winners(case):
    return sorted(
        {row["winner"]["point"] for row in case["groups"].values() if row["winner"]}
    )


def summarize(cases):
    result = {}
    for group in GROUPS:
        entries = [
            (case["groups"]["default"]["winner"], case["groups"][group])
            for case in cases
        ]
        pairs = [(a, b["winner"]) for a, b in entries if b["winner"]]
        stats = {
            k: sum(b[k] for _, b in entries) for k in ("points", "legal", "physical_ns")
        }
        stats.update(
            n=len(pairs),
            wins=sum(b["score"] < a["score"] for a, b in pairs),
            ties=sum(b["score"] == a["score"] for a, b in pairs),
            losses=sum(b["score"] > a["score"] for a, b in pairs),
        )
        stats["geomean_pct"] = (
            {
                k: round(100 * (geometric_mean(b[k] / a[k] for a, b in pairs) - 1), 4)
                for k in METRICS
            }
            if pairs
            else {}
        )
        result[group] = stats
    result["mapping_cpu_ns"] = {
        k: sum(c["mapping_cpu_ns"][k] for c in cases) for k in ("default", "extra")
    }
    result["distinct_proofs"] = sum(len(winners(c)) for c in cases)
    return result


def summary(cases):
    rows = list(cases.values())
    return {
        "regression": summarize(rows[:9]),
        "new": summarize(rows[9:]),
        "all": summarize(rows),
    }


def table(cases):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    fields = ("point", "mapper", "schedule", "topology", "gates", *METRICS)
    writer.writerow(("top", "group", "points", "legal", "physical_s", *fields, "proof"))
    for top, case in cases.items():
        for group, row in case["groups"].items():
            prefix = [
                top,
                group,
                row["points"],
                row["legal"],
                round(row["physical_ns"] / 1e9, 5),
            ]
            best = row["winner"]
            if best:
                writer.writerow(
                    [
                        *prefix,
                        *(best[k] for k in fields),
                        case["proofs"][str(best["point"])]["status"],
                    ]
                )
            else:
                writer.writerow([*prefix, *([""] * len(fields)), "N/A"])
    return output.getvalue().encode("ascii")
