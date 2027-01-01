"""Price one previously proved arithmetic replacement on an unchanged die.

The earlier proof establishes the logical cut. This experiment asks a
different question: do individual signed launch sites and load incidences
survive the real mapper, and which exact routed material do they own?
No mapping hint, functional name or workload participates in discovery.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import arithmetic_boundary, arithmetic_boundary_topology as topology
from . import arithmetic_footprint_match as match, arithmetic_footprint_material as material
from . import lab_io as io, pulse_cover_trial


FORMAT = "minechip/arithmetic-footprint-1"
INPUTS = (*pulse_cover_trial.INPUTS, "layout.json", "physical.json", "route.json", "process.json")


def _bind(project, trial, prior, timeout_ms):
    verdict = arithmetic_boundary.run(project, trial, prior, replay=True, timeout_ms=timeout_ms)
    require(verdict["status"] == "CUT_PROVED" and not verdict["routed"] and not verdict["scored"],
            "a proved, non-routed arithmetic boundary is required")
    files, _, pins, _, ref, g, _ = pulse_cover_trial._load(project)
    for name in INPUTS:
        if name not in files:
            files[name] = digest(project / name)
    files["report.json"] = digest(project / "report.json")
    signed = io.read(project / "signoff.json")
    require(all(signed["bindings"][n] == files[n] for n in INPUTS if n != "signoff.json"),
            "unbound die material or routing checkpoint")
    mapping = io.read(prior / "mapping.json")
    header = io.read(prior / "header.json")
    cuts, _ = topology.discover(g, header["m1"]["width"])
    cut = cuts[mapping["selected"]]
    require(header["graph"] == g.digest() and len(cut.external) == verdict["scope_counts"]["external_incidences"]
            and tuple(s["receiver"] for s in mapping["circuits"]["splices"]) == cut.roots
            and set(cut.retained).isdisjoint(cut.replaced), "arithmetic certificate does not bind this graph")
    return (signed, pins, ref, g, cut,
            dict(files=files, arithmetic=digest(prior / "result.json"), proof_method=verdict["method"],
                 graph=g.digest(), joined_graph=verdict["joined_graph"], original_goals=verdict["original_goals"],
                 joint_goals=verdict["joint_goals"], interface=header["m1"]["contacts"]))


def _diagnose(width, matched):
    details = []
    for i in range(width):
        hits = {role: len(matched[f"{role}/{i}"]) for role in (
            "a", "b", "propagate", "add", "sub", "add_arm", "sub_arm", "result")}
        if hits["result"]:
            state = "RESULT"
        elif hits["add_arm"] and hits["sub_arm"]:
            state = "TWO_MASKS_NO_RESULT"
        elif hits["add"] and hits["sub"]:
            state = "TWO_SUMS_NO_RESULT"
        elif hits["add"] or hits["sub"]:
            state = "ONE_SUM_NO_RESULT"
        elif hits["propagate"]:
            state = "PROPAGATE_NO_SUM_OR_RESULT"
        else:
            state = "NO_STANDALONE_SUM_PROPAGATE_OR_RESULT"
        details.append(dict(bit=i, status=state, classes=hits))
    return dict(bits=details, classes=dict(Counter(r["status"] for r in details)),
                results=sum(bool(r["classes"]["result"]) for r in details),
                select=bool(matched["select"]),
                absent_operands=[k for k in matched if k.startswith(("a/", "b/")) and not matched[k]])


def _sites(circuit, matched):
    """Keep physical coordinates for every representative, including inverted copies."""
    interested = {abs(v) for group in matched.values() for v in group}
    positions = defaultdict(list)
    for n, code in enumerate(circuit.aliases):
        if abs(code) in interested:
            positions[abs(code)].append((n, 1 if code > 0 else -1, *circuit.positions[n]))
    require(set(positions) == interested, "a claimed voltage has no physical occurrence")
    return dict(positions)


def _bounds(detail, incidence, census, board_blocks, cell):
    reasons = []
    if census["results"] != cell["width"]:
        reasons.append("missing_standalone_result")
    if not census["select"] or census["absent_operands"]:
        reasons.append("missing_operand_or_selector")
    if incidence["counts"].get("PROVED", 0) != incidence["total"]:
        reasons.append("unresolved_original_load")
    summaries = {}
    for label, deck in detail["boards"].items():
        gaps = sorted(k for k, pins in deck["contact_map"].items()
                      if not pins and (k == "select" or k.startswith(("a/", "b/", "result/"))))
        obstacles = list(reasons)
        if gaps or deck["incomplete"]:
            obstacles.append("missing_fixed_mesh_electrode_or_open_fanin")
        if deck["blocked_collectors"]:
            obstacles.append("uncertified_physical_gate")
        if not deck["preserved_launches"]:
            obstacles.append("no_private_result_cone")
        # Count each scenario independently. The same word cannot earn
        # simultaneous credits from two alternative physical partitions.
        upper = deck["charged_once"] if not obstacles else None
        active = cell["variable_cone_blocks"]
        loose = deck["relaxed"].get("credit")
        summaries[label] = dict(
            obstacles=obstacles, missing_pins=gaps, unassigned_bits=sorted(deck["incomplete"]),
            recovered_results=sum(bool(r) for r in deck["roots"].values()),
            covered_gates=len(deck["private"]), shared_gates=len(deck["protected"]),
            local_material_only=deck["charged_once"], shared_or_reserved=deck["shared_or_reserved"],
            receiver_budget_rt=(None if deck["blocked_collectors"] else deck["clocks"]["minimum_allowance_rt"]),
            closed_subgraph_gates=len(deck["relaxed"]["eligible"]),
            closed_subgraph_free_replacement_credit=loose,
            closed_subgraph_floor=board_blocks-loose if loose is not None else None,
            free_donor_saving_ceiling=upper,
            free_donor_board_floor=board_blocks - upper if upper is not None else None,
            fixed_disjoint_m1_saving_ceiling=upper-active if upper is not None else None,
            fixed_disjoint_m1_board_floor=board_blocks-upper+active if upper is not None else None)
    return summaries


def _run(project, trial, prior, folder, replay, timeout_ms):
    signed, pins, ref, g, cut, source = _bind(project, trial, prior, timeout_ms)
    circuit = match.open_board(project, ref, g, pins)
    donor = material.cost_cell(trial)
    require(donor["contacts_sha256"] == source["interface"] and donor["width"] == cut.width,
            "substituted M1 geometry")
    source.update(format=FORMAT, physical=circuit.binding, m1=donor)
    io.freeze(folder / "header.json", source, replay)
    matches, witness = match.correspondence(g, circuit, cut, folder / "proofs",
                                             replay=replay, timeout_ms=timeout_ms)
    io.freeze(folder / "levels.json", witness, replay)
    io.freeze(folder / "sites.json", _sites(circuit, matches), replay)
    census = _diagnose(cut.width, matches)
    print("Physical result correspondence", census["classes"], flush=True)
    tested = match.loads(g, circuit, cut, matches, folder / "proofs",
                         replay=replay, timeout_ms=timeout_ms)
    io.freeze(folder / "loads.json", tested, replay)
    print("Cofactors", tested["counts"], flush=True)
    require(tested["total"] == len(cut.external), "unreported original load")
    priced = material.price(project, circuit, matches, donor, pins, signed["blocks"])
    io.freeze(folder / "material.json", priced, replay)
    bounds = _bounds(priced, tested, census, signed["blocks"], donor)
    admitted = any(r["free_donor_saving_ceiling"] is not None for r in bounds.values())
    names = ("header", "levels", "sites", "loads", "material")
    return dict(format=FORMAT, status="PRICED" if admitted else "NO_FIXED_BOUNDARY",
                scored=False, production=False, routed=False, java=False, verdict="DEFER",
                input_goals=source["original_goals"], literal_width=cut.width, die_blocks=signed["blocks"],
                matched=census, consumer_counts=tested["counts"], consumer_total=tested["total"],
                distinct_cofactors=tested["distinct_cofactors"],
                positive_levels=witness["screening"]["proposals"]-witness["rejected"],
                grades=bounds, donor=donor,
                evidence={k: digest(folder / f"{k}.json") for k in names},
                scope=[
                    "Settled level equivalence is proved on unrestricted input, Q and independent X/Z.",
                    "A failed sample excludes a candidate. Equal fingerprints alone earn no credit.",
                    "One cofactor checks each original load. Equivalent driver copies can be merged.",
                    "No match means no distinct signed voltage in the live extraction, not no equivalent circuit.",
                    "Only private mesh material at the fixed launch boundary is priced. Incomplete cases "
                    "receive no global savings figure. Neither deck can be added to the other.",
                    "The separate closed-subgraph relaxation grants all logic fed solely by the observed "
                    "fixed operand and comparison contacts free replacements. Its bound applies only "
                    "inside that subgraph. It is not evidence that the entire ALU is replaceable.",
                    "The fixed M1 estimate assumes no sharing with retained logic and zero adapter cost.",
                    "This is not a routed placement, timing qualification or demonstration of a speedup.",
                ])


def run(project, trial, arithmetic, folder, *, replay=False, timeout_ms=480_000):
    project, trial, arithmetic, folder = map(Path, (project, trial, arithmetic, folder))
    require(all(not folder.resolve().is_relative_to(path.resolve()) for path in (project, trial, arithmetic)),
            "footprint evidence overlaps immutable sources")
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        result = _run(project, trial, arithmetic, folder, replay, timeout_ms)
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            captured = {p.relative_to(folder).as_posix(): digest(p) for p in sorted(folder.rglob("*"))
                        if p.is_file() and not p.is_symlink()}
            io.freeze(folder / "failed.json", dict(format=FORMAT, status="FAILED", scored=False,
                                                     reason=io.public(exc), captured=captured), False)
        raise


def check_failure(folder):
    """Authenticate an unsuccessful attempt without treating it as a proof."""
    folder = Path(folder)
    record = io.read(folder / "failed.json")
    actual = {p.relative_to(folder).as_posix(): digest(p) for p in sorted(folder.rglob("*"))
              if p.is_file() and p != folder / "failed.json" and not p.is_symlink()}
    require(record["format"] == FORMAT and record["status"] == "FAILED" and record["scored"] is False
            and not (folder / "result.json").exists() and actual == record["captured"],
            "different failed attempt")
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "trial", "arithmetic", "folder"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=480_000)
    args = parser.parse_args(argv)
    if args.replay and (args.folder / "failed.json").is_file():
        print(check_failure(args.folder)["status"], "preserved partial attempt, no proof")
        return
    report = run(**vars(args))
    print(report["status"], report["verdict"], report["grades"])


if __name__ == "__main__":
    main()
