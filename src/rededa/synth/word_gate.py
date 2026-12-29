"""Find shared, signed write enables and bind independently extracted word tiles."""

from __future__ import annotations

from collections import defaultdict
from copy import copy
from dataclasses import dataclass

from . import cluster_logic, storage_cut


@dataclass(frozen=True)
class Word:
    enable: int
    landing: int
    names: tuple[str, ...]
    data: tuple[int, ...]


def detect(g, plan):
    """Collect exact D = WE ? DIN : Q matches at a common physical landing."""
    holds = defaultdict(list)
    visible = set(map(abs, g.outputs.values()))
    protected = set(getattr(g, "program_rom", {}).get("address", ()))
    for name, q in g.state_bits.items():
        if q in visible or name in protected or getattr(g, "initial_state", {}).get(name):
            continue
        arms = [(s, v) for s, v, keep in storage_cut._mux(g, g.next_bits[name]) if keep == q]
        if len(arms) == 1:
            ((enable, data),) = arms
            holds[enable, plan.end(name)].append((name, data))
    for (enable, level), pins in holds.items():
        while len(pins) >= 2:
            width = min(32, 1 << (len(pins).bit_length() - 1))
            names, data = zip(*pins[:width], strict=True)
            yield Word(enable, level, names, data)
            pins = pins[width:]


def stitch(g, words, tiles):
    """Map the compute cut with explicit WE/DIN and reconnect every extracted Q.

    Only the repeated word cells have voxel-level models here. All other
    logic is covered normally. Each outgoing Q is taken from the extracted
    read port, and each incoming D from the extracted, side-locked cell.
    """
    words = tuple(words)
    cut = copy(g)
    cut.next_bits, cut.outputs = g.next_bits.copy(), g.outputs.copy()
    seen = set()
    for i, word in enumerate(words):
        if seen.intersection(word.names) or len(set(word.names)) != len(word.names):
            raise ValueError("multiple drivers on a gated word")
        if not set(word.names) <= g.state_bits.keys() or f"$we{i}" in g.outputs:
            raise ValueError("unknown state or occupied write port")
        seen.update(word.names)
        cut.outputs[f"$we{i}"] = word.enable
        cut.next_bits.update(zip(word.names, word.data, strict=True))
    c = cluster_logic.cover(cut, share_arithmetic=True, share_addends=True, share_groups=True)
    physical = cluster_logic._physical(c, 6)
    nodes, state = physical["nodes"], physical["state"]
    compute = list(nodes)
    readbacks = {}
    for i, word in enumerate(words):
        tile = tiles[len(word.names)]
        pins = {tile["inputs"]["we"]: physical["outputs"].pop(f"$we{i}")}
        for j, name in enumerate(word.names):
            pins[tile["inputs"][f"din[{j}]"]] = physical["next"][name]
            pins[tile["state"][f"word[{j}]"]] = state[name]
        for node, (op, args) in tile["nodes"].items():
            if node not in pins:
                pins[node] = len(nodes) + 1
                nodes[pins[node]] = (op, [pins[a] for a in args])
        for j, name in enumerate(word.names):
            readbacks[state[name]] = pins[tile["outputs"][f"dout[{j}]"]]
            physical["next"][name] = pins[tile["next"][f"word[{j}]"]]
    for node in compute:
        op, args = nodes[node]
        nodes[node] = (op, [readbacks.get(v, v) for v in args])
    for key in ("outputs", "next"):
        physical[key] = {k: readbacks.get(v, v) for k, v in physical[key].items()}
    return physical, len(c.gates)
