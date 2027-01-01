"""Offline M1 substitution experiment on a signed open-instruction graph.

Usage: python -m tools.hybrid4.arithmetic_boundary PROJECT M1_TRIAL OUT
Repeat with --replay to verify the saved native traces. A cut is selected
only by gate functions, incidence, phase and the physical interface width.
This experiment neither generates a routed chip nor changes a compiler.
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import arithmetic_boundary_cell as cell
from . import arithmetic_boundary_proof as verification
from . import arithmetic_boundary_topology as topology
from . import domain_search_graph as graph, domain_search_regions as regions
from . import lab_io as io, pulse_cover_trial


FORMAT = "minechip/physical-addsub-cut-1"


def _crosscheck(g, cut):
    """Account for the previously published shared-selector estimate separately."""
    runs = graph.carry_runs(g)
    originals = []
    for r in runs:
        useful = len(r.sum) // 4 * 4
        owned = frozenset(abs(x) for seq in (r.propagated, r.carries, r.sum) for x in seq[:useful])
        originals.append(regions.Atom("carry", (), (), (r.cin,), owned))
    entries = []
    regions._paired(g, runs, originals, entries, 0)
    same = [entry for entry in entries if entry["selector"] == cut.select
            and tuple(runs[i] for i in entry["partners"]) == (cut.addition, cut.subtraction)]
    if same:
        require(len(same) == 1 and same[0]["retained_binary_gates"] == cut.retained
                and set(same[0]["internal_escapes"]) == {v[0] for v in cut.external},
                "side-branch ownership disagrees with the earlier region analysis")
    return dict(previous_candidates=len(entries), shared_selector_match=bool(same))


def _cost(g, cut):
    retained = set(cut.retained)
    return dict(reference_primitives=len(g.nodes), replaced_primitives=len(cut.replaced),
                kept_primitives=len(retained),
                kept_kinds=dict(Counter(g.nodes[n][0] for n in sorted(retained))),
                external_incidences=len(cut.external), external_sites=len({r[0] for r in cut.external}),
                kept_propagates=len(retained & {abs(n) for run in (cut.addition, cut.subtraction)
                                                for n in run.propagated}),
                kept_carries=len(retained & set((*cut.addition.carries, *cut.subtraction.carries))),
                result_bits=cut.width, digits=cut.width // 4, independent_flags=4)


def _report(project, trial, out, *, direct, timeout_ms, replay):
    files, _, pins, source, ref, g, _ = pulse_cover_trial._load(project)
    e, certified = cell.load(trial)
    choices, details = topology.discover(g, e.width)
    rename, alternate = topology.permute(source, e.width)
    goals = len(g.state) + len(g.outputs)
    require(len(g.inputs) >= len(pins["data_signals"]) and rename["graph_sha256"] == g.digest()
            and all(ref.inputs[k] in g.inputs for k in pins["data_signals"]),
            "open instruction inputs were constrained or removed")
    header = dict(format=FORMAT, base=io.BASE, files=files, m1=certified, graph=g.digest(),
                  direct=direct, permutation=rename, original_goals=goals,
                  free_inputs=len(g.inputs), free_instruction_bits=len(pins["data_signals"]),
                  free_q=len(g.state), free_unknowns=len(g.unknown),
                  visible_outputs=len(pins["visible_outputs"]), address_bits=len(pins["address_signals"]))
    io.freeze(out / "header.json", header, replay)
    io.freeze(out / "candidates.json", details, replay)
    summary = dict(format=FORMAT, scored=False, production=False, routed=False, java=False,
                   verdict="DEFER", header=digest(out / "header.json"),
                   candidates=digest(out / "candidates.json"), original_goals=goals,
                   scope="Settled logic only. No adapter, placement, clock or application speed claim.")
    if not choices:
        return dict(**summary, status="NO_COMPATIBLE_CUT", reasons=details["rejected"],
                    runs=details["runs"])
    cut = choices[0]
    agreement = _crosscheck(g, cut)
    assembly = verification.Composition(ref, g, cut, e)
    transcript = assembly.signature()
    shuffled = graph.anonymous(alternate)
    copy = verification.Composition(alternate, shuffled, topology.discover(shuffled, e.width)[0][0], e)
    require(copy.signature() == transcript, "renumbering changed physical pin assignments or circuit")
    del copy
    mapping = dict(selected=0, pins=cell.pins(e, cut), circuits=transcript,
                   free_q=list(g.state), independent_undefined=sorted(g.unknown),
                   instruction_bits=[ref.inputs[k] for k in pins["data_signals"]])
    io.freeze(out / "mapping.json", mapping, replay)
    reports = verification.prove(assembly, out / "proofs", replay=replay, direct=direct,
                                 timeout_ms=timeout_ms)
    primary = goals + len(cut.retained) + len(cut.external) + cut.width + len(assembly.aim)
    actual = len(assembly.joined["outputs"])
    require(reports["original"]["checked"] == reports["shell"]["checked"] == primary
            and reports["physical"]["checked"] == certified["checked"] + 5 * cut.width
            and reports["omitted-input"]["checked"] + 1 == reports["physical"]["checked"]
            and actual == primary + certified["checked"] + 4 * cut.width
            and (not direct or reports["direct"]["checked"] == actual),
            "incomplete endpoint accounting across the proof cut")
    return dict(**summary, status="CUT_PROVED", mapping=digest(out / "mapping.json"),
                method="compositional-and-direct" if direct else "compositional",
                physical_mask_input_bits=4 * cut.width, joint_goals=actual,
                original_m1_goals=certified["checked"], scope_counts=_cost(g, cut),
                prior_region=agreement, proofs=reports, joined_graph=transcript["joined"])


def run(project, trial, folder, *, replay=False, direct=False, timeout_ms=120_000):
    """Never overwrite a previous attempt. Replays also bind the proof mode."""
    project, trial, folder = map(Path, (project, trial, folder))
    if replay:
        direct = io.read(folder / "header.json")["direct"]
    else:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        result = _report(project, trial, folder, direct=direct, timeout_ms=timeout_ms, replay=replay)
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(folder / "failed.json", dict(format=FORMAT, status="FAILED",
                                                    scored=False, reason=io.public(exc)), False)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("project", "trial", "folder"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--direct", action="store_true", help="also run the unpartitioned physical miter")
    parser.add_argument("--timeout-ms", type=int, default=120_000)
    parser.add_argument("--replay", action="store_true")
    result = run(**vars(parser.parse_args(argv)))
    print(result["status"], result["verdict"], result.get("scope_counts", result.get("reasons")))


if __name__ == "__main__":
    main()
