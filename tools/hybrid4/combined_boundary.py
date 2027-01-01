"""Independent open-CPU miter with one physical ALU and both physical stores.

Arguments are the signed die, M1 trial, two array proof pairs, the two
earlier cut receipts and a new output directory. The earlier receipts bind
the choice, never discharge a joint endpoint. Use --replay on that directory.
"""

from __future__ import annotations

import argparse
from graphlib import CycleError
from pathlib import Path
from time import monotonic

from rededa.verify import redproof
from tools.weave3_micro.meter import digest, require
from . import arithmetic_boundary as ar, arithmetic_boundary_cell as cell
from . import arithmetic_boundary_proof as alu, arithmetic_boundary_topology as at
from . import combined_boundary_cross as cross, combined_boundary_graph as joined
from . import lab_io as io, pulse_cover_trial as pulse
from . import storage_boundary as store, storage_boundary_cells as arrays
from . import storage_boundary_proof as memory, storage_boundary_topology as st


FORMAT = "minechip/combined-physical-boundary-1"
PRIOR = ("header.json", "mapping.json", "result.json")
INPUTS = pulse.INPUTS


def _inventory(root):
    rows = {}
    for f in sorted(root.rglob("*")):
        require(not f.is_symlink() and not getattr(f, "is_junction", lambda: False)(),
                "redirected combined evidence")
        key = f.relative_to(root).as_posix()
        if f.is_file() and key not in ("result.json", "failed.json"):
            rows[key] = digest(f)
    return rows


def _prior(root, fmt, spec, graph):
    files = {p: digest(root / p) for p in PRIOR}
    header, mapping, result = (io.read(root / k) for k in PRIOR)
    require(header["format"] == result["format"] == fmt and result["status"] == "CUT_PROVED"
            and result["method"] == "compositional-and-direct" and header["direct"]
            and result["verdict"] == "DEFER" and not any(result[k] for k in ("routed", "scored", "java"))
            and files["header.json"] == result["header"] and files["mapping.json"] == result["mapping"],
            "an earlier cut has no corresponding direct receipt")
    direct = (result["proofs"]["direct"] if fmt == ar.FORMAT else
              result["checks"]["sides"]["B"]["direct"])
    top = "open_arithmetic_boundary" if fmt == ar.FORMAT else "open_storage_boundary"
    # Rebuild the prior miter as well as its two component digests. It binds
    # the choice of cut, never a premise used to prove the new comparison.
    _, metadata, _ = redproof._start(monotonic(), 60_000, spec, graph, top)
    require(direct["status"] == "PROVED" and not direct["mismatches"] and not metadata["undef_sources"]
            and direct["checked"] == len(spec.outputs) == metadata["checked_bits"]
            and direct["free"] == len(spec.inputs) == metadata["symbolic_variables"]
            and direct["physical"] == metadata["physical_graph_sha256"]
            and direct["reference"] == metadata["reference_sha256"]
            and direct["miter"] == metadata["miter_sha256"],
            "a prior direct receipt belongs to a different circuit or symbolic interface")
    return header, mapping, dict(files=files, miter=direct["miter"], checked=direct["checked"])


def _bind(c, files, pins, admission, arithmetic, storage):
    a, m = c.a, c.m
    ah, am, before_a = _prior(arithmetic, ar.FORMAT, a.cpu_oracle(direct=True), a.joined)
    sh, sm, before_s = _prior(storage, store.FORMAT, m.reference(extended=True), c.installed.graph)
    instruction = [a.ref.inputs[k] for k in pins["data_signals"]]
    require(ah["files"] == files == sh["project"] and ah["base"] == sh["base"] == io.BASE
            and ah["graph"] == sh["graph"] == a.g.digest()
            and am["instruction_bits"] == sh["free_instruction"] == instruction
            and len(instruction) == len(set(instruction)) and set(instruction) <= set(a.g.inputs)
            and am["free_q"] == sh["free_q"] == list(a.g.state)
            and am["independent_undefined"] == sh["independent_unknowns"] == sorted(a.g.unknown)
            and sh["inputs"] == list(a.g.inputs), "incompatible CPU, ROM or X/Z boundary")
    require(am["selected"] == 0 and io.sha(ah["m1"]) == io.sha(admission)
            and io.sha(am["pins"]) == io.sha(cell.pins(a.e, a.cut))
            and io.sha(am["circuits"]) == io.sha(a.signature()), "different arithmetic donor or splices")
    require(io.sha(sh["donor_receipts"]) == io.sha([array.binding for array in m.arrays])
            and io.sha(sm) == io.sha([store._mapping(a.g, cut, bank)
                                      for cut, bank in zip(m.cuts, m.arrays, strict=True)]),
            "changed slot, original Q, bit significance or address convention")
    require(before_a["checked"] == c.primary["arithmetic"]
            and before_s["checked"] == c.primary["storage"], "lost a previously proved observation")
    return dict(arithmetic=before_a, storage=before_s, instruction=instruction,
                physical_q=len(c.survey["states"]), state=list(a.g.state), unknown=sorted(a.g.unknown))


def check(folder, spec, physical, *, replay, timeout_ms):
    """A native trace or a native counterexample. No timed-out claim is accepted."""
    require(spec.inputs == physical["inputs"] and spec.outputs.keys() == physical["outputs"].keys(),
            "missing or free joint miter endpoints")
    opts = dict(top="open_combined_boundary", timeout_ms=timeout_ms)
    if not replay:
        attempt = redproof.prove(spec, physical, folder, lemmas=True, **opts)
        require(attempt["status"] in ("PROVED", "COUNTEREXAMPLE"),
                f"{folder.name}: {attempt['status']} {attempt.get('reason', '')}")
    result = redproof.replay(spec, physical, folder, **opts)
    require(result["checked_bits"] == len(spec.outputs)
            and result["symbolic_variables"] == len(spec.inputs)
            and not result["undef_sources"], "missing proof goal, X/Z assignment, input or old state")
    mismatch = [x["name"] for x in result.get("counterexample", {}).get("mismatches", [])]
    require((result["status"] == "PROVED" and not mismatch) or
            (result["status"] == "COUNTEREXAMPLE" and mismatch), "unverified native comparison")
    names = ["redproof.json", "redproof.trace"] + (["counterexample.json"] if mismatch else [])
    return dict(status=result["status"], checked=result["checked_bits"], free=result["symbolic_variables"],
                distinct_goals=result["distinct_goals"], mismatches=mismatch, miter=result["miter_sha256"],
                source=result["reference_sha256"], installed=result["physical_graph_sha256"],
                files={k: digest(folder / k) for k in names})


def prove(c, folder, *, replay, timeout_ms):
    settings = dict(replay=replay, timeout_ms=timeout_ms)
    paths = cross.transfers(c)
    observations = io.freeze(folder / "transfers.json", paths, replay)
    evidence = dict(registered_routes=len(observations))
    if paths:
        oracle, actual, altered, link = cross.window(c, paths[0])
        io.freeze(folder / "crossing.json", link, replay)
        good = check(folder / "cross", oracle, actual, **settings)
        bad = check(folder / "inverted-receiver", oracle, altered, **settings)
        evidence.update(following=good, fault=bad)
        if bad["status"] == "COUNTEREXAMPLE":
            witness = io.read(folder / "inverted-receiver/counterexample.json")
            evidence["fault_edge"] = witness["inputs"]["edge"]
        print("Two-frame receiver", good["status"], bad["status"], bad["mismatches"], flush=True)
        del oracle, actual, altered
    print("Joint direct comparison", len(c.spec.outputs), "free", len(c.spec.inputs), flush=True)
    complete = check(folder / "direct", c.spec, c.graph, **settings)
    evidence["direct"] = complete
    if complete["status"] != "PROVED" or (paths and good["status"] != "PROVED"):
        status = "INCOMPATIBLE"
    elif not paths:
        status = "NO_REGISTERED_WITNESS"
    elif (bad["status"] != "COUNTEREXAMPLE" or evidence.get("fault_edge") != 1
          or set(bad["mismatches"]) != {"following_result", "following_operand"}):
        status = "WEAK_FAULT_WITNESS"
    else:
        status = "CUT_PROVED"
    return status, evidence


def _run(project, trial, file_trial, byte_trial, arithmetic, storage, folder, *, replay, timeout_ms):
    files, _, pins, raw, ref, g, _ = pulse._load(project)
    e, admission = cell.load(trial)
    banks = tuple(arrays.load(p) for p in (file_trial, byte_trial))
    shapes = tuple(t.shape for t in banks)
    print("Real M1 and both physical array pairs replayed", flush=True)
    choices, ad = at.discover(g, e.width)
    selections, sd = st.discover(g, shapes)
    pa, _ = at.permute(raw, e.width)
    ps = store.permute(raw, shapes, (selections, sd))
    require(pa["graph_sha256"] == ps["graph"] == g.digest(), "renumbering changed the open graph")
    header = dict(format=FORMAT, base=io.BASE, files=files, graph=g.digest(), m1=admission,
                  array_receipts=[dict(result=b.binding["result"], inventory=b.binding["inventory"],
                                       contacts=io.sha(b.binding)) for b in banks],
                  arithmetic_permutation=pa, storage_permutation=ps)
    io.freeze(folder / "header.json", header, replay)
    io.freeze(folder / "discovery.json", dict(arithmetic=ad, storage=sd), replay)
    summary = dict(format=FORMAT, verdict="DEFER", production=False, scored=False, java=False,
                   routed=False, original=len(g.outputs)+len(g.state), instruction=len(pins["data_signals"]),
                   state=len(g.state), unknown=len(g.unknown), width=e.width,
                   scope="Open CPU logic, one symbolic update and an independent registered fault window. "
                         "No placed adapters, timing result, game measurement or compiler change.")
    if not choices or not selections:
        return dict(**summary, status="NO_COMPATIBLE_CUT")
    overview = joined.survey(g, choices[0], selections)
    if overview["conflicts"]:
        io.freeze(folder / "overlap.json", overview, replay)
        return dict(**summary, status="INCOMPATIBLE", reasons=overview["conflicts"])
    try:
        a = alu.Composition(ref, g, choices[0], e)
        m = memory.Assembly(ref, g, selections, banks)
        c = joined.Combined(a, m)
    except CycleError as exc:
        cycle = exc.args[1]
        require(len(cycle) > 1 and cycle[0] == cycle[-1], "invalid loop witness")
        return dict(**summary, status="INCOMPATIBLE", cycle=cycle)
    release = _bind(c, files, pins, admission, arithmetic, storage)
    mapping = c.receipt()
    io.freeze(folder / "mapping.json", dict(binding=release, **mapping), replay)
    print("Junctions", len(overview["escape_receivers"]), "physical Q", len(overview["states"]),
          "all local taps", c.local["goals"], "signed pairs", c.local["distinct_signed_pairs"], flush=True)
    status, reports = prove(c, folder, replay=replay, timeout_ms=timeout_ms)
    return dict(**summary, status=status, checks=reports, primary=c.primary, physical_q=release["physical_q"],
                local_goals=c.local["goals"], distinct_local_pairs=c.local["distinct_signed_pairs"],
                splices=len(c.a.cut.roots), side_loads=len(overview["escape_receivers"]),
                root_loads=len(overview["root_receivers"]), free=len(c.spec.inputs), checked=len(c.spec.outputs))


def run(project, trial, file_trial, byte_trial, arithmetic, storage, folder, *, replay=False, timeout_ms=1_200_000):
    roots = tuple(map(Path, (project, trial, file_trial, byte_trial, arithmetic, storage)))
    folder = Path(folder)
    require(all(not folder.resolve().is_relative_to(r.resolve()) for r in roots),
            "combined output overlaps a signed source")
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    else:
        require(not (folder / "failed.json").exists(), "an incomplete attempt cannot be upgraded")
    try:
        report = _run(*roots, folder, replay=replay, timeout_ms=timeout_ms)
        report["files"] = _inventory(folder)
        return io.freeze(folder / "result.json", report, replay)
    except Exception as exc:
        if not replay:
            io.freeze(folder / "failed.json", dict(format=FORMAT, status="FAILED", scored=False,
                      verdict="DEFER", reason=io.public(exc), files=_inventory(folder)), False)
        raise


def check_failure(folder):
    folder = Path(folder)
    report = io.read(folder / "failed.json")
    require(not (folder / "result.json").exists() and report["format"] == FORMAT
            and report["verdict"] == "DEFER" and report["status"] == "FAILED" and not report["scored"]
            and report["files"] == _inventory(folder), "different or promoted failed comparison")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("project", "trial", "file_trial", "byte_trial", "arithmetic", "storage", "folder"):
        parser.add_argument(k, type=Path)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=1_200_000)
    args = parser.parse_args(argv)
    if args.replay and (args.folder / "failed.json").is_file():
        print(check_failure(args.folder)["status"], "preserved attempt, no proof")
        return
    result = run(**vars(args))
    print(result["status"], result["verdict"], result.get("checked"), result.get("free"))


if __name__ == "__main__":
    main()
