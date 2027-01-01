"""Read the proved arithmetic residue back from positioned electrical nodes.

This addendum needs no SAT search. Its parent is the independently replayed
physical correspondence study. It never mutates that study or the die.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from tools.weave3_micro.meter import require, digest
from . import lab_io as io, mesh_rescue_budget as budget


def timing(cts, timing, *, target=700):
    """Apply the mixed-register signoff inequalities, with the other terms fixed."""
    guard = cts["guard_rt"]
    feedback, readout, insertion = (cts[k] for k in ("feedback_rt", "readout_rt", "insertion_rt"))
    require(type(target) is int and target >= 72 and not target % 4
            and all(type(n) is int and n >= 0 for n in (guard, feedback, readout, insertion)),
            "invalid physical period or timing budget")
    paths = dict(feedback=feedback, readout=readout, insertion=insertion)
    terms = dict(feedback=feedback + guard, readout=readout + guard, insertion=2 * (insertion + 6))
    floor = {key: 4 * ((n+1)//2) for key, n in terms.items()}
    minimum = max(72, *floor.values())
    require(minimum == 4 * cts["min_half_rt"] == timing["minimum_oscillator_gt"]
            and cts["skew_rt"] == timing["static_sink_skew_gt"] == 0
            and cts["source"]["period_gt"] == timing["oscillator_gt"]
            == minimum + timing["period_slack_gt"], "ring inequalities differ from signoff")
    limits = dict(feedback=target//2 - guard, readout=target//2 - guard, insertion=target//4 - 6)
    return dict(period_gt=timing["oscillator_gt"], minimum_gt=minimum, terms_rt=paths,
                guard_rt=guard, single_term_floors_gt=floor,
                feedback_free_floor_gt=max(72, floor["readout"], floor["insertion"]),
                target_gt=target, limits_rt=limits,
                required_cuts_rt={k: max(0, v - limits[k]) for k, v in paths.items()})


def _selection(report, levels, locations):
    rejected = set()
    for row in levels["proofs"]:
        require(row["status"] in ("COUNTEREXAMPLE", "PROVED"), "unverified level correspondence")
        rejected.update(row["refuted"])
    accepted = {tuple(value) for key, value in levels["offers"].items() if key not in rejected}
    require(len(accepted) == report["positive_levels"] and
            (not accepted or levels["proofs"][-1]["status"] == "PROVED"),
            "missing successful level certificate")
    selected = []
    absent = []
    for i in range(report["literal_width"]):
        key = f"result/{i}"
        codes = levels["accepted"][key]
        if not codes:
            absent.append(i)
        for signed in codes:
            require((levels["requests"][key], signed) in accepted, "result tap lacks native proof")
            for n, phase, x, y, z in locations[str(abs(signed))]:
                require(phase in (-1, 1), "invalid physical phase")
                selected.append(dict(bit=i, node=n, point=[x, y, z],
                                     phase=phase * (1 if signed > 0 else -1), signed_class=signed))
    require(len(set(r["bit"] for r in selected)) == report["matched"]["results"]
            and len(absent) + report["matched"]["results"] == report["literal_width"],
            "partial result-contact enumeration")
    return selected, absent


def run(project, study, folder, *, replay=False):
    project, study, folder = map(Path, (project, study, folder))
    require(all(not folder.resolve().is_relative_to(p.resolve()) for p in (project, study)),
            "would modify an issued archive")
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    report = io.read(study / "result.json")
    inputs = io.read(study / "header.json")
    require(report["format"] == "minechip/arithmetic-footprint-1"
            and report["verdict"] == "DEFER" and not report["scored"]
            and all(digest(study / f"{key}.json") == report["evidence"][key]
                    for key in ("header", "levels", "sites")), "different footprint study")
    files = {p: digest(project / p) for p in ("physical.json", "layout.json", "report.json", "signoff.json")}
    sign, stats = (io.read(project / n) for n in ("signoff.json", "report.json"))
    require(all(s == inputs["files"][name] for name, s in files.items())
            and all(files[k] == sign["bindings"][k] for k in ("physical.json", "layout.json"))
            and stats["formal"]["physical_graph_sha256"] == sign["physical_graph_sha256"]
            and stats["blocks"] == sign["blocks"] == report["die_blocks"],
            "different electrical, timing or geometric source")
    selected, absent = _selection(report, io.read(study / "levels.json"), io.read(study / "sites.json"))
    physical = io.read(project / "physical.json")
    ids = {s["node"] for s in selected}
    users = defaultdict(list)
    for s, (_, pins) in physical["nodes"].items():
        for i, v in enumerate(pins):
            if abs(v) in ids:
                users[abs(v)].append((int(s), i))
    context = ids | {u for rows in users.values() for u, _ in rows}
    context.update(abs(v) for key in ids for v in physical["nodes"][str(key)][1])
    positions = {n: physical["positions"][str(n)] for n in sorted(context)}
    equations = {n: physical["nodes"][str(n)] for n in sorted(context)}
    del physical
    critical = [tuple(r[:3]) for r in stats["critical_path"]]
    needed = set(map(tuple, positions.values())) | set(critical)
    observed = {}
    for x, y, z, state, _, role in budget.rows(project / "layout.json"):
        p = x, y, z
        if p in needed:
            require(p not in observed, "overlapping material at an observed junction")
            observed[p] = dict(state=state, role=role)
    require(set(observed) == needed, "missing junction or critical-path material")
    for item in selected:
        n = item["node"]
        require(item["point"] == positions[n], "misplaced arithmetic contact")
        item["uses"] = [dict(node=k, pin=i, other_sources=[v for j, v in enumerate(equations[k][1])
                                                          if j != i]) for k, i in users[n]]
    context = [dict(node=n, point=p, op=equations[n][0], sources=equations[n][1], **observed[tuple(p)])
               for n, p in positions.items()]
    path = Counter()
    for row in stats["critical_path"]:
        part = observed[tuple(row[:3])]
        require(part["state"].partition("[")[0] == row[3], "wrong critical-path device")
        path[part["role"]] += 1
    bounds = timing(stats["cts"], sign["timing"])
    result = dict(format="minechip/arithmetic-junctions-1", status="ANALYSIS", scored=False,
                  routed=False, verdict="DEFER", parent_sha256=digest(study / "result.json"),
                  files=files, occurrences=selected, absent_bits=absent, sites=context, timing=bounds,
                  critical_path=dict(length=len(critical), roles=dict(path), path_sha256=io.sha(stats["critical_path"])),
                  scope="The path histogram counts recorded contact positions, not RT. The timing "
                        "floors retain all unmodified constraints. No new chip was timed or placed.")
    return io.freeze(folder / "result.json", result, replay)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("project", "study", "folder"):
        p.add_argument(key, type=Path)
    p.add_argument("--replay", action="store_true")
    data = run(**vars(p.parse_args()))
    print(data["status"], data["occurrences"], data["timing"])
