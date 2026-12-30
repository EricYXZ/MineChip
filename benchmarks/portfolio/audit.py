"""Attribute the measured points to every eligible family without running P&R twice."""

from __future__ import annotations

import csv
import io
import json
import math
from collections import Counter
from dataclasses import asdict

from benchmarks.mapping import run as mapping
from rededa import abcmap, fabric, lvs, optimize, padcheck, rtl, selection

from .capture import PINNED, digest, ensure

GROUPS = ("native", "standard-abc", "portfolio")
METRICS = ("score", "area", "volume", "blocks", "active", "delay_rt", "height")
STANDARD = {m for m in abcmap.MODES if m.startswith(("abc-simple-", "abc-binary-"))}


def family(mode):
    if mode in STANDARD:
        return "standard-abc"
    if mode in abcmap.MODES:
        return "hybrid"
    if mode in selection.MODES or mode in ("factor", "cut4d"):
        return "native"
    raise ValueError(f"unclassified recipe {mode}")


def circuit(model):
    ensure(
        not model["state"] and not model["next"] and model["clock"] is None,
        "expected combinational circuit",
    )
    c = fabric.Circuit(
        model["inputs"],
        {},
        None,
        outputs=model["outputs"],
        ties={int(k): v for k, v in model["constants"].items()},
    )
    live = set(c.sources)
    for label, cell in model["cells"].items():
        n = int(label)
        gate = fabric.Gate(tuple(cell["pins"]), cell["op"] in ("INV", "NAND"))
        ensure(
            gate.kind == cell["op"]
            and 1 <= len(gate.args) <= 6
            and n not in live
            and set(gate.args) <= live,
            "invalid captured gate",
        )
        c.gates[n] = gate
        live.add(n)
    ensure(set(c.outputs.values()) <= live, "unconnected output")
    return c


def _sites(plan, opt):
    if max(map(len, plan.rows)) <= 72 or not plan.depth:
        yield ("matrix", None)
    if plan.depth:
        for grid in optimize.grids(plan, opt):
            yield ("grid", list(grid))


def plan_table(circuits, rows, opt):
    """Mirror only production's plan identity and enumeration. No routing here."""
    groups = []
    seen = {}
    cursor = 0
    for name, c in circuits.items():
        for late, schedule in [(True, "late"), (False, "early")]:
            plan = fabric.plan(c, late)
            # This must be exactly the production key, not a Boolean or gate count heuristic.
            key = tuple(tuple(row.items()) for row in plan.rows)
            # Sharing is credited only if all physical source and sink assignments also match.
            interface = (
                tuple(c.inputs.items()),
                tuple(c.outputs.items()),
                tuple(c.ties.items()),
            )
            sites = list(_sites(plan, opt))
            if key in seen:
                owner, points, original, site_list = seen[key]
                ensure(
                    interface == original and site_list == sites,
                    f"same schedule but different physical boundary for {name}/{schedule}",
                )
            else:
                points = list(range(cursor, cursor + len(sites)))
                owner = len(groups)
                seen[key] = (owner, points, interface, sites)
                for topology, grid in sites:
                    ensure(cursor < len(rows), "missing route record")
                    row = rows[cursor]
                    ensure(
                        (row["mapper"], row["schedule"], row["topology"], row["grid"])
                        == (name, schedule, topology, grid),
                        f"production trial mismatch at {cursor}",
                    )
                    ensure(
                        row["gates"] == len(c.gates) and row["seed"] == opt.seed,
                        "original recipe mismatch",
                    )
                    cursor += 1
            groups.append(
                {
                    "mode": name,
                    "family": family(name),
                    "schedule": schedule,
                    "owner_plan": owner,
                    "points": points,
                }
            )
    ensure(cursor == len(rows), "unattributed route records")
    return groups


def group_stats(group, plans, rows, ns):
    selected = [p for p in plans if group == "portfolio" or p["family"] == group]
    # Retain the first eligible spelling even when a different family was the
    # producer of this exact schedule. Attribute one measured result per key.
    names = {}
    for p in selected:
        for i in p["points"]:
            names.setdefault(i, p)
    legal = [i for i in names if "score" in rows[i]]
    ensure(legal, f"no legal point for {group}")
    chosen = min(legal, key=lambda i: rows[i]["score"])
    p = names[chosen]
    first = rows[chosen]
    nominal = sum(len(p["points"]) for p in selected)
    return {
        "recipes": len({p["mode"] for p in selected}),
        "schedules": len(selected),
        "distinct_plans": len({p["owner_plan"] for p in selected}),
        "nominal": nominal,
        "unique": len(names),
        "deduplicated": nominal - len(names),
        "from_other_groups": sum(
            group != "portfolio" and family(rows[i]["mapper"]) != group for i in names
        ),
        "legal": len(legal),
        "rejected": len(names) - len(legal),
        "eligible_ns": sum(ns[i] for i in names),
        "winner": {
            "point": chosen,
            "recipe": p["mode"],
            "schedule": p["schedule"],
            "producer": first["mapper"],
            "producer_schedule": first["schedule"],
            "topology": first["topology"],
            "grid": first["grid"],
            "final_grid": first.get("final_grid"),
            "height": first["size"][1],
            "size": first["size"],
            **{
                k: first[k]
                for k in (
                    "score",
                    "area",
                    "volume",
                    "blocks",
                    "active",
                    "delay_rt",
                    "gates",
                    "stages",
                )
            },
        },
    }


def measure(z, point, row):
    layout = json.loads(z.read(f"points/{point}.json"))
    result = lvs.extract(layout)
    metrics = mapping._metrics(layout, result, padcheck.verify(layout, result))
    ensure(
        [metrics[k] for k in ("x", "height", "z")] == row["size"],
        "physical bounds mismatch",
    )
    ensure(
        all(row[k] == metrics[k] for k in METRICS if k != "height"),
        "physical metric mismatch",
    )
    return result.graph


def comparable_options(options, recorded):
    """Project newer, disabled features out of an older combinational recipe.

    A non-default value, unknown field or active option is never discarded.
    """
    current = asdict(options)
    # Frozen captures name the retired defaults. Reconstruct their exact
    # contract for comparison without enabling a second router at runtime.
    if "router" in recorded or "shrink_passes" in recorded:
        current.update(router="adaptive", shrink_passes=None)
    inactive = {
        "clock_gating": False, "input_span": None, "clock_span": None, "clock_line": None,
        "max_blocks": None, "max_period_gt": None, "max_peak_per_gt": None, "activity_edges": 0,
        "activity_inputs": None, "activity_wall_peak": 0, "wall_phases": 1, "lamp_panel": None,
    }
    if current["lamp_panel"] is None:
        inactive["panel_deck"] = True
    if not current["console"]:
        inactive["console_depth"] = 10
    for name, default in inactive.items():
        if name not in recorded and current[name] == default and type(current[name]) is type(default):
            del current[name]
    return current


def analyze(z, top, path):
    ensure(
        z.testzip() is None and len(z.namelist()) == len(set(z.namelist())),
        "bad points archive",
    )
    record = json.loads(z.read("search.json"))
    rows = record["rows"]
    opt = optimize.Options(mapper="portfolio")
    settings = comparable_options(opt, record["options"])
    ensure(
        record["options"] == settings
        and record["weights"] == list(optimize.WEIGHTS[opt.objective]),
        "production options changed",
    )
    ensure(
        record["top"] == top and record["frozen_sha256"] == PINNED,
        "different holdout definition",
    )
    ensure(
        record["rtl_sha256"] == digest(path.read_bytes())
        and z.read("input.sv") == path.read_bytes(),
        "source mismatch",
    )
    ensure(z.read("weave26.json") == mapping.PDK.read_bytes(), "PDK mismatch")
    boundary = json.loads(z.read("production-graph.json"))
    graph = rtl.read_design(path, top, adder="auto", case_style="priority", frontend="slang")
    ensure(
        boundary
        == json.loads(
            json.dumps(
                {"inputs": graph.inputs, "outputs": graph.outputs, "nodes": graph.nodes}
            )
        ),
        "the preprocessed input graph changed",
    )
    ensure(
        z.read("abcmap/cut.v") == abcmap._cut(graph).encode("ascii")
        and z.read("abcmap/map.ys") == abcmap._script().encode("ascii"),
        "ABC did not receive the same graph and four-library script",
    )
    models = json.loads(z.read("circuits.json"))
    circuits = {name: circuit(model) for name, model in models.items()}
    for c in circuits.values():
        ensure(
            list(c.inputs) == list(boundary["inputs"])
            and list(c.outputs) == list(boundary["outputs"]),
            "port order changed",
        )
    metadata = json.loads(z.read("abcmap/manifest.json"))
    for file, h in metadata["sha256"].items():
        ensure(digest(z.read("abcmap/" + file)) == h, "changed ABC mapping artifact")
    for mode, h in metadata["modes"].items():
        ensure(
            mode in models
            and digest(json.dumps(models[mode], separators=(",", ":")).encode()) == h,
            f"ABC candidate does not match the captured mapper output: {mode}",
        )
    ensure(
        set(abcmap.MODES) <= circuits.keys() and {"cut4d", "factor"} <= circuits.keys(),
        "missing candidate families",
    )
    ensure(
        1 <= len(set(selection.MODES) & circuits.keys()) <= 5
        and set(metadata["modes"]) == set(abcmap.MODES),
        "unexpected composition",
    )
    times = record["trial_ns"]
    ensure(len(times) == len(rows) and all(t > 0 for t in times), "bad trial timing")
    ensure(sum(times) == record["timing_ns"]["physical"], "trial timing mismatch")
    for i, r in enumerate(rows):
        ensure(("score" in r) != ("rejected" in r), "unknown search disposition")
        ensure(
            ("score" in r) == (f"points/{i}.json" in z.namelist()),
            "physical evidence mismatch",
        )
        if "score" in r:
            ensure(r["score"] == optimize.score(r, opt.objective), "inconsistent score")
    plans = plan_table(circuits, rows, opt)
    groups = {group: group_stats(group, plans, rows, times) for group in GROUPS}
    best = groups["portfolio"]["winner"]["point"]
    ensure(
        record["winner"] == best
        and [i for i, r in enumerate(rows) if r.get("selected")] == [best],
        "production selected a different winner",
    )
    ensure(groups["portfolio"]["unique"] == len(rows), "physical row count mismatch")
    return {
        "top": top,
        "cpu": record["cpu"],
        "rtl_sha256": record["rtl_sha256"],
        "timing_ns": record["timing_ns"],
        "plans": plans,
        "groups": groups,
        "rejects": dict(Counter(r["rejected"] for r in rows if "rejected" in r)),
    }, rows


def summarize(cases):
    groups = {}
    for name in GROUPS:
        group = [case["groups"][name] for case in cases.values()]
        totals = {k: sum(row[k] for row in group) for k in group[0] if k != "winner"}
        totals["winning_families"] = dict(
            Counter(family(row["winner"]["recipe"]) for row in group)
        )
        groups[name] = totals
    comparison = {}
    for baseline in GROUPS[:-1]:
        points = {}
        for top, case in cases.items():
            a = case["groups"]["portfolio"]["winner"]
            b = case["groups"][baseline]["winner"]
            points[top] = {metric: a[metric] / b[metric] for metric in METRICS}
        comparison[baseline] = {
            "wins": sum(p["score"] < 1 for p in points.values()),
            "ties": sum(p["score"] == 1 for p in points.values()),
            "losses": sum(p["score"] > 1 for p in points.values()),
            "ratio_geomean": {
                metric: math.exp(
                    sum(math.log(p[metric]) for p in points.values()) / len(points)
                )
                for metric in METRICS
            },
            "per_case": points,
        }
    total_time = {
        k: sum(c["timing_ns"][k] for c in cases.values())
        for k in next(iter(cases.values()))["timing_ns"]
    }
    return {
        "groups": groups,
        "timing_ns": total_time,
        "strictly_better_than_both": [
            top
            for top, c in cases.items()
            if c["groups"]["portfolio"]["winner"]["score"]
            < min(c["groups"][base]["winner"]["score"] for base in GROUPS[:-1])
        ],
        "comparisons": comparison,
        "distinct_winners": sum(
            len({g["winner"]["point"] for g in c["groups"].values()})
            for c in cases.values()
        ),
    }


def spreadsheet(cases):
    rows = []
    for top, c in cases.items():
        for k, g in c["groups"].items():
            w = g["winner"]
            rows.append(
                {
                    "top": top,
                    "group": k,
                    **{j: g[j] for j in g if j not in ("winner", "eligible_ns")},
                    "eligible_route_s": round(g["eligible_ns"] / 1e9, 5),
                    **{
                        key: ("x".join(map(str, v)) if isinstance(v, list) else v)
                        for key, v in w.items()
                    },
                    "proof": c["proofs"][str(w["point"])]["status"],
                }
            )
    f = io.StringIO()
    writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return f.getvalue().encode()
