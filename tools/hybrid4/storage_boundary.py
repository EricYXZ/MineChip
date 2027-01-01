"""Physical memory interface composition on a signed open-instruction reference.

Run "python -m tools.hybrid4.storage_boundary PROJECT FILE_PAIR BYTE_PAIR OUT".
Replay the four immutable folders with the same command and --replay.
No game, fitter, RTL synthesis, or closed-program trace is used as an oracle.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from graphlib import CycleError
from pathlib import Path
from random import Random

from tools.weave3_micro.meter import digest, require

from . import domain_search_graph as dg, lab_io as io, pulse_cover_trial
from . import storage_boundary_cells as cells, storage_boundary_negative as negative
from . import storage_boundary_proof as proof, storage_boundary_topology as topology
from .short_bank_replay import _inventory

FORMAT = "minechip/open-storage-boundary-1"
INPUTS = pulse_cover_trial.INPUTS


def permute(source, shapes, expected, *, seed=0x448103):
    """Independently rename public endpoints and renumber every primitive."""
    names = sorted(set(source.inputs) | set(source.state) | set(source.outputs)
                   | ({source.clock} if source.clock else set()))
    rng = Random(seed)
    ids = list(range(len(names)))
    rng.shuffle(ids)
    aliases = {name: f"n{i}" for name, i in zip(names, ids, strict=True)}
    count = len(source.inputs) + len(source.state) + len(source.gates)
    numbers = list(range(2, count + 2))
    rng.shuffle(numbers)

    def rename(table):
        return {aliases[k]: v for k, v in table.items()}

    alternate = replace(
        source, inputs=rename(source.inputs), outputs=rename(source.outputs),
        state=rename(source.state), next_state=rename(source.next_state),
        initial_state=rename(source.initial_state), clock=aliases.get(source.clock),
    )
    g = dg.anonymous(dg.renumber(dg.renumber(alternate, numbers)))
    found = topology.discover(g, shapes)
    require(found == expected, "topology or byte assignment depends on an identifier or raw gate ID")
    return dict(seed=seed, identifiers=len(names), wires=count, assignment=io.sha([ids, numbers]),
                graph=g.digest(), scope="anonymous proof-graph relabeling")


def _mapping(g, cut, library):
    """Attach every logical bit to its physical cell and significance, not just its bus."""
    rows = []
    indices = {q: i for i, q in enumerate(g.state)}
    for side, units in library.members.items():
        count = 0
        for unit in units:
            for key, value in unit.terminals.items():
                if key[0] != "q":
                    continue
                _, slot, bit = key
                q = cut.columns[bit].state[slot]
                point, power = value
                rows.append(dict(
                    side=side, unit=unit.index, slot=slot, code=cut.shape.codes[slot], bit=bit,
                    q=q, ordinal=indices[q], original_d=g.next[q], physical_q=point,
                    significance=power, group=cut.index(bit),
                ))
                count += 1
        events = [r for r in rows if r["side"] == side]
        require(count == len(cut.state) == len({r["q"] for r in events})
                == len({(r["physical_q"], r["significance"]) for r in events}),
                "a native bit or strength position is not bijective with a real Q")
    incidence = sorted((r, *edge) for r in cut.roots for edge in g.fan(r))
    holes = sorted(set(range(1 << cut.shape.address_bits)) - set(cut.shape.codes))
    return dict(
        selection=asdict(cut), slots=rows, missing_codes=holes, read_loads=incidence,
        removed_read_and_hold=sorted(cut.retired), retained_outlets=sorted(cut.roots),
        old_unknown_defaults=sum(abs(r.default) in g.unknown for c in cut.columns for r in c.reads),
    )


def prove(assembly, folder, *, replay=False, direct=False, timeout_ms=120_000):
    settings = dict(replay=replay, timeout_ms=timeout_ms)
    baseline = proof.check(folder / "source", assembly.reference(extended=False),
                           assembly.original(), **settings)
    print("recovered original", baseline["checked"], "free", baseline["free"], flush=True)
    expected = assembly.reference(extended=True)
    reports = {}
    goals = len(assembly.g.state) + len(assembly.g.outputs)
    require(baseline["checked"] == goals and len(expected.inputs) == baseline["free"] + 1,
            "an architectural observation or clock edge was constrained")
    for side in ("A", "B"):
        contract = assembly.assemble(side, physical=False)
        actual = assembly.assemble(side, physical=True)
        source = assembly.signature(contract)
        installed = assembly.signature(actual)
        require(source["shell"] == installed["shell"] and source["controls"] == installed["controls"]
                and sum(r["count"] + r["state"] for r in installed["branches"])
                == sum(u.proof["goals"] for a in assembly.arrays for u in a.members[side]),
                "the bound physical instances did not discharge every local obligation")
        checked = proof.check(folder / f"joined-{side}", expected, contract.graph,
                              expect=None, **settings)
        print("joined", side, checked["status"], checked["checked"], flush=True)
        row = reports[side] = dict(composed=checked, logical_context=source,
                                    physical_context=installed)
        if direct:
            row["direct"] = proof.check(folder / f"direct-{side}", expected, actual.graph,
                                        expect=checked["status"], **settings)
            print("fully expanded", side, row["direct"]["status"], flush=True)
        del contract, actual
    return dict(source=baseline, sides=reports, checked=len(expected.outputs),
                original=goals, additional=len(expected.outputs)-goals)


def _run(project, file_trial, byte_trial, folder, *, replay, direct, timeout_ms):
    files, _, pins, source, ref, g, _ = pulse_cover_trial._load(project)
    instruction = [ref.inputs[name] for name in pins["data_signals"]]
    n = len(g.state) + len(g.outputs)
    require(set(instruction) <= set(g.inputs) and len(set(instruction)) == len(instruction) == 32
            and len(g.state) == 1779 and len(pins["visible_outputs"]) == 24
            and len(pins["address_signals"]) == 6 and n == 1809,
            "the signed unrestricted CPU interface is incomplete")
    arrays = tuple(cells.load(path) for path in (file_trial, byte_trial))
    print("both physical pairs replayed", flush=True)
    shapes = tuple(a.shape for a in arrays)
    require([(s.depth, s.width, s.groups) for s in shapes] == [(31, 32, 1), (8, 32, 4)],
            "the paired memory contracts were exchanged or changed")
    found = topology.discover(g, shapes)
    rename = permute(source, shapes, found)
    require(rename["graph"] == g.digest(), "the independent graph permutation changed a primitive")
    cuts, traces = found
    header = dict(
        format=FORMAT, base=io.BASE, project=files, direct=direct, numeric_permutation=rename,
        donor_receipts=[a.binding for a in arrays], graph=g.digest(),
        free_instruction=instruction, free_q=list(g.state), independent_unknowns=sorted(g.unknown),
        inputs=list(g.inputs), public_bits=len(pins["visible_outputs"]),
        address_bits=len(pins["address_signals"]),
        public_indices=[list(ref.outputs).index(k) for k in pins["visible_outputs"]],
        address_indices=[list(ref.outputs).index(k) for k in pins["address_signals"]],
    )
    io.freeze(folder / "header.json", header, replay)
    io.freeze(folder / "discovery.json", traces, replay)
    summary = dict(
        format=FORMAT, header=digest(folder / "header.json"),
        discovery=digest(folder / "discovery.json"), verdict="DEFER", scored=False, routed=False,
        production=False, java=False, architectural_goals=n, state_bits=len(g.state),
        instruction_bits=len(instruction), unknown_bits=len(g.unknown),
        scope="Stable combinational reads and a symbolic update/hold edge. No global timing or routing claim.",
    )
    adversarial = {}
    for mode, target in (("byte", arrays[1]), ("hole", arrays[0]), ("masked", arrays[1])):
        adversarial[mode] = negative.prove(
            target, mode, folder / "negative" / mode, replay=replay, timeout_ms=timeout_ms,
        )
        print("negative", mode, adversarial[mode]["status"], flush=True)
    summary["faults"] = adversarial
    if not cuts:
        conflict = negative.conflict(g, traces, folder / "conflict", replay=replay,
                                     timeout_ms=timeout_ms)
        partial = []
        for index, array in enumerate(arrays):
            solo, _ = topology.discover(g, (array.shape,))
            if not solo:
                continue
            assembly = proof.Assembly(ref, g, solo, (array,))
            result = prove(assembly, folder / f"partial-{index}", replay=replay,
                           direct=direct, timeout_ms=timeout_ms)
            partial.append(dict(index=index, checks=result, selection=_mapping(g, solo[0], array)))
        return dict(**summary, status="NO_COMPATIBLE_CUT", conflict=conflict,
                    independently_checked_subsets=partial)
    mappings = [_mapping(g, cut, library) for cut, library in zip(cuts, arrays, strict=True)]
    io.freeze(folder / "mapping.json", mappings, replay)
    try:
        connected = proof.Assembly(ref, g, cuts, arrays)
        checked = prove(connected, folder / "proofs", replay=replay, direct=direct,
                        timeout_ms=timeout_ms)
    except CycleError as exc:
        chain = exc.args[1]
        require(len(chain) > 1 and chain[0] == chain[-1], "invalid asynchronous cycle witness")
        return dict(**summary, status="INCOMPATIBLE", mapping=digest(folder / "mapping.json"),
                    conflict=dict(reason="combinational dependency through proposed read port",
                                  cycle=chain))
    ok = all(v["composed"]["status"] == "PROVED" for v in checked["sides"].values())
    return dict(
        **summary, status="CUT_PROVED" if ok else "INCOMPATIBLE",
        mapping=digest(folder / "mapping.json"), checks=checked,
        replaced_state_bits=sum(len(cut.state) for cut in cuts),
        unchanged_state_bits=len(g.state)-sum(len(cut.state) for cut in cuts),
        four_bit_sites=sum(len(cut.state) for cut in cuts)//4,
        method="compositional-and-direct" if direct else "compositional",
    )


def run(project, file_trial, byte_trial, folder, *, replay=False, direct=False, timeout_ms=120_000):
    """Use only seven signed project inputs and the two complete frozen donor pairs."""
    project, file_trial, byte_trial, folder = map(Path, (project, file_trial, byte_trial, folder))
    require(all(not folder.resolve().is_relative_to(src.resolve())
                for src in (project, file_trial, byte_trial)), "write proof outside all source archives")
    if replay:
        direct = io.read(folder / "header.json")["direct"]
    else:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        row = _run(project, file_trial, byte_trial, folder, replay=replay,
                   direct=direct, timeout_ms=timeout_ms)
        inventory = _inventory(folder)
        inventory.pop("result.json", None)
        row["files_sha256"] = io.sha(inventory)
        return io.freeze(folder / "result.json", row, replay)
    except Exception as exc:
        if not replay:
            io.freeze(folder / "failed.json", dict(format=FORMAT, status="FAILED", verdict="DEFER",
                      kind=type(exc).__name__, reason=io.public(exc), files=_inventory(folder)), False)
        raise


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for label in ("project", "file_trial", "byte_trial", "folder"):
        p.add_argument(label, type=Path)
    p.add_argument("--direct", action="store_true")
    p.add_argument("--replay", action="store_true")
    p.add_argument("--timeout-ms", type=int, default=120_000)
    result = run(**vars(p.parse_args(argv)))
    print(result["status"], result["verdict"], result["files_sha256"])


if __name__ == "__main__":
    main()
