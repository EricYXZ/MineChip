"""Nested shared enables on the open-instruction graph of an actual routed board.

Eligibility comes only from paired physical captures. Operation counts are
reported after selection. A Boolean proof alone never authorizes a clock tap.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from random import Random

from rededa.synth import word_gate
from rededa.verify import gold
from tools.weave3_micro.meter import digest, require

from . import domain_search_graph as graph, domain_search_verify as logic
from . import lab_io as io, pulse_cover as cut, pulse_cover_proof


INPUTS = ("signoff.json", "osc.json", "program-rom.json", "firmware/program.hex",
          "firmware/socket/gold.json", "firmware/socket/binding.json", "firmware/socket/redproof.json")
FORMAT = "minechip/paired-aperture-1"


def _load(project):
    files = {p: digest(project / p) for p in INPUTS}
    sign = io.read(project / INPUTS[0])
    osc = io.read(project / INPUTS[1])
    pins = io.read(project / INPUTS[2])
    binding = io.read(project / INPUTS[5])
    proof = io.read(project / INPUTS[6])
    require(all(sign["bindings"][p] == files[p] for p in INPUTS[1:])
            and proof["status"] == binding["status"] == "PROVED"
            and binding["cpu_sha256"] == files[INPUTS[4]]
            and binding["program_sha256"] == files[INPUTS[3]]
            and binding["checked_bits"] == proof["checked_bits"]
            and sign["top"] == proof["top"] == binding["top"]
            and binding["projected_address"] == pins["address_q"]
            and binding["free_instruction_bits"] == len(pins["data_signals"]),
            "unbound open control or deployed program")
    cells = osc["registers"]
    names = [r["name"] for r in cells]
    require(len(set(names)) == len(cells) == proof["state_bits"], "missing physical Q")
    module = io.read(project / INPUTS[4])["modules"][sign["top"]]
    source = gold.decode(module, names)
    require(list(source.state) == names and len(source.gates) == proof["reference_gates"]
            and len(source.inputs) == proof["data_bits"] and len(source.outputs) == proof["output_bits"]
            and len(cells) + len(source.outputs) == binding["checked_bits"]
            and set(source.outputs) == set(pins["visible_outputs"]) | set(pins["address_signals"]),
            "RTL reference and contact order differ")
    eligible = []
    for i, row in enumerate(cells):
        if "master" in row or "slave" in row:
            require("master" in row and "slave" in row and "storage" not in row
                    and row["master"] != row["slave"], "unmatched master/slave pair")
            eligible.append(i)
        else:
            require("storage" in row and "q" in row, "unclassified register")
    ref = graph.renumber(source)
    network = graph.anonymous(ref)
    require(len(network.unknown) == proof["undef_sources"], "undefined controls were merged")
    return files, osc, pins, source, ref, network, eligible


def _active(levels, guard, mask):
    hold = mask
    for pin in guard:
        hold &= logic._value(pin, levels, mask)
    return mask ^ hold


def price(g, choices):
    """Use the same balanced arbitrary-state streams and cost margin as word_gate."""
    rng = Random(276)
    half = word_gate._SAMPLES // 2
    inputs = {}
    for q in (*g.inputs, *g.state, *sorted(g.unknown)):
        first = rng.getrandbits(half)
        inputs[q] = first | ((first ^ ((1 << half)-1)) << half)
    levels = logic.evaluate(g, inputs, word_gate._MASK)
    return {test: word_gate._cost(_active(levels, test, word_gate._MASK))
            for test in dict.fromkeys(c.condition for c in choices)}


def exercise(project, osc, pins, ref, g, selected):
    """Reconstruct every launch word from the frozen pre-edge physical Q vector."""
    program = [int(s, 16) for s in (project / "firmware/program.hex").read_text().split()]
    seq = osc["expected"]
    n = len(seq)
    labels = list(ref.state)
    slots = {name: i for i, name in enumerate(labels)}
    states = [osc.get("resetQ", "".join(str(ref.initial_state.get(key, 0)) for key in labels)),
              *(row["q"] for row in seq)]
    require(n > 0 and set(osc["inputs"]) == {"0"}
            and len(osc["inputs"]) == len(g.inputs) - len(pins["data_signals"]) + 1
            and all(set(row) <= {"0", "1"} and len(row) == len(labels) for row in states)
            and len(program) == 1 << len(pins["address_q"]), "not a held-zero launch programme")
    addresses = [sum(int(row[slots[k]]) << bit for bit, k in enumerate(pins["address_q"]))
                 for row in states]
    words = [program[a] for a in addresses]
    inputs = dict.fromkeys(g.inputs, 0)
    for i, k in enumerate(pins["data_signals"]):
        inputs[ref.inputs[k]] = sum(((w >> i) & 1) << j for j, w in enumerate(words))
    inputs.update({q: logic._packed(states, i) for i, q in enumerate(g.state)})
    bits = (1 << n) - 1
    mask = (bits << 1) + 1
    named = dict(zip(ref.outputs, g.outputs, strict=True))
    results = []
    for x in (0, mask):
        levels = logic.evaluate(g, {**inputs, **dict.fromkeys(g.unknown, x)}, mask)
        for q, d in g.next.items():
            require(logic._value(d, levels, mask) & bits == levels[q] >> 1,
                    "proposed opening measured on a different state sequence")
        for i, key in enumerate(pins["visible_outputs"]):
            require(logic._value(named[key], levels, mask) >> 1
                    == logic._packed([e["out"] for e in seq], i), "different observed lamps")
        for i, key in enumerate(pins["address_signals"]):
            node = named[key]
            require(logic._value(node, levels, mask) ==
                    sum(((w >> i) & 1) << j for j, w in enumerate(addresses)), "wrong fetch pointer")
        result = []
        for group in selected:
            enabled = _active(levels, group[0].condition, mask) & bits
            changes = []
            for c in group:
                diff = (levels[c.site] ^ (levels[c.site] >> 1)) & bits
                require(not diff & ~enabled, "inhibited state changed")
                changes.append(diff.bit_count())
            result.append(dict(writes=enabled.bit_count(), changes=sum(changes)))
        results.append(result)
    return dict(edges=n, goals=len(g.state) + len(g.outputs), distinct_addresses=len(set(addresses)),
                observations=results, both_undefined_assignments_equal=results[0] == results[1])


def _rank(g, eligible, **settings):
    candidates = cut.choices(g, [g.state[i] for i in eligible], **settings)
    exact = cut.cover(candidates)
    return candidates, exact


def run(project, folder, *, replay=False):
    project, folder = Path(project), Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    files, osc, pins, source, ref, g, eligible = _load(project)
    settings = dict(depth=6, literals=8)
    frozen = dict(format=FORMAT, settings=settings, files=files, paired=eligible,
                  width=word_gate.WIDTH, graph=g.digest())
    io.freeze(folder / "header.json", frozen, replay)
    options, raw = _rank(g, eligible, **settings)
    ids = list(range(2, 2+len(source.state)+len(source.inputs)+len(source.gates)))
    Random(391).shuffle(ids)
    equivalent = graph.anonymous(graph.renumber(graph.renumber(source, ids)))
    require(equivalent.digest() == g.digest() and _rank(equivalent, eligible, **settings) == (options, raw),
            "hold decision changed under graph renumbering")
    costs = price(g, options)
    accepted = cut.cover([v for v in options if costs[v.condition]["accepted"]])
    groups = Counter(c.condition for c in options)
    arms = [[asdict(option) for option in group] for group in raw]
    io.freeze(folder / "choices.json", arms, replay)
    require(raw, "no shared aperture to evaluate")
    proof = pulse_cover_proof.prove(g, raw, folder / "proof", replay=replay)
    trial = exercise(project, osc, pins, ref, g, raw)
    summary = dict(format=FORMAT, scored=False, production=False, verdict="DEFER", status="CUT_PROVED",
                   header=digest(folder / "header.json"), choices=digest(folder / "choices.json"),
                   candidates=len(options), candidate_bits=len({c.site for c in options}),
                   eligible=len(eligible), renumbered=len(ids), original_inputs=len(g.inputs),
                   free_states=len(g.state), undefined=len(g.unknown), proof=proof,
                   controls=[dict(condition=k, size=n, **costs[k]) for k, n in groups.items()],
                   full=cut.footprint(g, raw), priced=cut.footprint(g, accepted),
                   remaining=[list(c.condition) for group in accepted for c in group[:1]],
                   post_selection=trial)
    return io.freeze(folder / "result.json", summary, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    row = run(**vars(p.parse_args(argv)))
    print(row["status"], row["full"], row["priced"], row["proof"], row["post_selection"])


if __name__ == "__main__":
    main()
