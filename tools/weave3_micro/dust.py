"""Isolated short-run comparisons with the same launch and observation contacts."""

from __future__ import annotations

import hashlib
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from rededa.verify import redproof
from rededa.verify.gold import Reference

from .model import Fixture

READER = "repeater[facing=west,delay=1]"
SWITCH = "lever[face=wall,facing=west]"
CONDUCTOR = "cyan_concrete"
WIRE = "redstone_wire[east=side,west=side,north=none,south=none]"


def extract(blocks, inputs, outputs):
    """Reconstruct *only* closed, flat, isolated channels, including supports.

    Traverse backwards from lamps to contacts. A diode after the target is
    compulsory: the weakly powered target cannot cascade through another block.
    All material must be consumed, so an extra source, wire, side lock or
    staircase invalidates the proof even when the sampled value is unchanged.
    """
    if len(inputs) != len(outputs) or len(set(inputs)) != len(inputs) or not inputs:
        raise ValueError("incomplete terminal list")
    seen, nodes, drivers, sinks, delays, lengths = set(), {}, {}, {}, [], []
    for i, point in enumerate(inputs):
        drivers[f"i{i}"] = len(nodes) + 1
        nodes[len(nodes) + 1] = ("IN", [])
    if any(abs(a[2] - b[2]) < 3 for i, a in enumerate(outputs) for b in outputs[:i]):
        raise ValueError("insufficient isolation")
    for i, (x, y, z) in enumerate(outputs):
        def take(kind, *, under=False):
            nonlocal x
            q = (x, y, z)
            if q in seen or blocks.get(q) != kind:
                raise ValueError(f"open or foreign material at {q}, expected {kind}")
            seen.add(q)
            if under:
                support = (x, y - 1, z)
                if blocks.get(support) != "glass":
                    raise ValueError(f"missing insulating support at {support}")
                seen.add(support)
            x -= 1

        take("redstone_lamp")
        delay = length = 0
        if blocks.get((x, y, z)) == READER:
            take(READER, under=True)
            delay += 1
            take("target")
            while blocks.get((x, y, z)) == WIRE:
                take(WIRE, under=True)
                length += 1
            if not 1 <= length <= 15:
                raise ValueError("insufficient redstone strength at target")
        else:
            while blocks.get((x, y, z)) == CONDUCTOR:
                take(CONDUCTOR)
                take(READER, under=True)
                delay += 1
            if delay < 2:
                raise ValueError("missing reference chain")
        take("lime_concrete")
        contact = x, y, z
        take(SWITCH)
        source = drivers[f"i{inputs.index(contact)}"]
        for _ in range(delay):
            nodes[len(nodes) + 1] = ("BUF", [source])
            source = len(nodes)
        sinks[f"o{i}"] = source
        delays.append(delay)
        lengths.append(length)
    if seen != set(blocks) or len(set(delays)) != 1 or len(set(lengths)) != 1:
        raise ValueError("unexpected coupling, unbalanced or incomplete short link")
    return dict(inputs=drivers, outputs=sinks, nodes=nodes), delays[0], lengths[0]


def _proof(graph):
    width = len(graph["inputs"])
    ref = Reference({f"i{i}": i + 1 for i in range(width)},
                    {f"o{i}": i + 1 for i in range(width)}, {}, {}, None, [],
                    hashlib.sha256(f"identity-{width}".encode()).hexdigest(), "identity", {})
    with TemporaryDirectory() as tmp:
        proof = redproof.prove(ref, graph, Path(tmp))
        if proof["status"] != "PROVED":
            raise ValueError(f"unproved short link: {proof}")
        return redproof.replay(ref, graph, Path(tmp))["status"]


def board(length, dust, cycles, *, width=32):
    blocks, inputs, outputs = {}, [], []
    for lane in range(width):
        z = 3 * lane + 1

        def put(x, raw, *, support=False):
            if support:
                blocks[x + 1, 71, z] = "glass"
            blocks[x + 1, 72, z] = raw
            return x + 1, 72, z

        inputs.append(put(-1, SWITCH))
        put(0, "lime_concrete")
        if dust:
            for x in range(1, length + 1):
                put(x, WIRE, support=True)
            put(length + 1, "target")
            put(length + 2, READER, support=True)
        else:
            for x in range(1, length + 3, 2):
                put(x, READER, support=True)
                put(x + 1, CONDUCTOR)
        outputs.append(put(length + 3, "redstone_lamp"))
    graph, delay, wires = extract(blocks, inputs, outputs)
    if wires != (length if dust else 0):
        raise ValueError("incorrect wire length")
    rng = Random(351)
    mask, value = (1 << width) - 1, 0
    stimuli = []
    for index in range(cycles):
        # Full-swing, hold, checkerboard, walking one and independent lanes.
        which = index % 16
        if which < 4:
            value = (0, mask, mask, mask // 3)[which]
        elif which == 4:
            value = 1 << ((index // 16) % width)
        elif which < 9:
            value ^= mask
        else:
            value = rng.getrandbits(width)
        word = f"{value:0{width}b}"
        stimuli.append((word, word))
    return Fixture(blocks, inputs, outputs, stimuli, 2 * delay + 24, {
        "delay_rt": delay, "span": length, "width": width, "pitch": 3,
        "dust_per_lane": wires, "target_strength": 16 - wires if wires else None,
        "lvs": "PASS", "redproof": _proof(graph), "monotone_outputs": True,
    })


def pairs(cycles):
    return {f"dust{n}": (board(n, False, cycles), board(n, True, cycles)) for n in (4, 8, 12)}
