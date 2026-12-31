"""Recover legal byte write strobes without assuming equality of independent ports."""

from __future__ import annotations

from dataclasses import replace
from random import Random

from tools.weave3_micro.meter import require

from . import domain_search_regions as regions
from . import domain_search_verify as verify


def fold(g, atom, meta):
    """Derive data operands and old logic subsumed by a conditional local strobe."""
    selected = {}
    for move in meta["write_masks"]:
        lane = move["lane"]
        if lane in selected:
            # Two interchangeable read ports require a new area and fanout
            # choice. Do not silently select either one for the proposal.
            selected[lane] = None
        else:
            selected[lane] = move
    moves = {i: m for i, m in selected.items() if m is not None}
    if not moves:
        return None, {}
    gates = set(atom.gates)
    inputs = []
    controls = set()
    for i, word in enumerate(atom.inputs):
        if i not in moves:
            inputs.append(word)
            continue
        m = moves[i]
        controls.add(m["mask"])
        for bit in word:
            gates.update(g.select_gates(bit))
            if m["override"] is not None:
                controls.add(m["override"])
                (low,) = (b for s, _, b in g.select(bit) if s == m["override"])
                gates.update(g.select_gates(low))
        inputs.extend(m["payloads"])
    return replace(
        atom,
        inputs=tuple(inputs),
        gates=frozenset(gates),
        controls=(*atom.controls, *sorted(controls)),
    ), moves


def _check(g, atom, meta, moves, levels, plane):
    lanes = len(atom.inputs)

    def value(v):
        return verify._value(v, levels, plane)

    checks = 0
    active = 0
    for i, move in sorted(moves.items()):
        mask = value(move["mask"])
        override = value(move["override"]) if move["override"] is not None else 0
        operands = move["payloads"]
        for row in range(meta["depth"]):
            enabled = override | mask
            for condition in meta["write_qualifiers"][row]:
                enabled &= value(condition)
            active += enabled.bit_count()
            state = atom.storage[row * lanes + i]
            for j, q in enumerate(state):
                d = value(operands[0][j])
                if len(operands) == 2:
                    d = (d & override) | (value(operands[1][j]) & (plane ^ override))
                changed = (enabled & d) | ((plane ^ enabled) & value(q))
                require(changed == value(g.next[q]), "illegal masked read-to-hold replacement")
                checks += 1
    return checks, active


def audit(g, atoms, entries, book, *, trials=256):
    """Structural proof first. The independent free-state samples are additional checks."""
    rng = Random(912235)
    plane = (1 << trials) - 1
    order = (*g.inputs, *g.state, *sorted(g.unknown))
    values = verify.evaluate(g, {p: rng.getrandbits(trials) for p in order}, plane)
    records = []
    for index, meta in enumerate(entries):
        if not meta.get("write_masks"):
            continue
        atom = atoms[index]
        replaced, moves = fold(g, atom, meta)
        if replaced is None:
            continue
        checks, active = _check(g, atom, meta, moves, values, plane)
        before = regions.boundary(g, [atom])
        after = regions.boundary(g, [replaced])
        added_selectors = {m["override"] for m in moves.values() if m["override"] is not None}
        added_mux = sum(m["override"] is not None for m in moves.values())
        moved_enables = {(m["override"], m["mask"]) for m in moves.values()}
        rates = book["local"]
        delta = {kind: (len(before[kind]) - len(after[kind])) for kind in ("adc", "dac")}
        margin = (
            sum(rates[k]["calls"] * n for k, n in delta.items())
            - added_mux * rates["mux"]["calls"]
            - len(added_selectors) * rates["selector"]["calls"]
        )
        records.append(
            dict(
                anchor=index,
                moved_lanes=sorted(moves),
                new_qualifier_functions=len(moved_enables),
                payload_muxes=added_mux,
                added_selector_controls=len(added_selectors),
                original_gates=len(atom.gates),
                subsumed_functions=len(replaced.gates - atom.gates),
                d_endpoints=checks,
                independent_q_trials=trials,
                strobed_words=active,
                dac_change=delta["dac"],
                adc_change=delta["adc"],
                interface_only_saved_calls=round(margin, 6),
                binary_override_alternative=dict(
                    new_binary_mux_bits=4 * added_mux,
                    adc=len(before["adc"]),
                    dac=len(before["dac"]),
                    additional_converters=0,
                    scope="leave the override in binary and pack only the selected payload",
                ),
                unpriced=["new-strobe-fanout", "new-setup-and-hold", "unassigned-sites"],
                original=before,
                proposed=after,
                externally_used_intermediate=bool(after["unexported_bits"]),
                promotion=False,
            )
        )
    return records
