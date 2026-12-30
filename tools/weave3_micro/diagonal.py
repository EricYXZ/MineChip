"""Compare two upright lifts and two planar steps against four side torches.

The launch and capture junctions, one-tick isolators, facing at each external
port and vector order are identical. All 28 monotone paths on the two-block
lattice are present, including all rotations and the alternating three bends.
No transport output or intermediate conductor is shared between lanes.
"""

from __future__ import annotations

from collections import Counter
from itertools import permutations
from random import Random
from tempfile import TemporaryDirectory

from rededa import lvs, redproof
from rededa.gold import Reference
from rededa.verify.ticks import Device, Network

from .model import Fixture, check_pair

_SOLID = "orange_concrete"
_GLASS = ("cyan_stained_glass", "blue_stained_glass")
_CARDINAL = ("east", "south", "west", "north")
_BASE = ((0, 0, 0, 0), *sorted(set(permutations((0, 0, 1, 1)))))
_ORDERS = tuple(sorted(set(permutations("RRUU"))))
LANES = 4 * len(_BASE)


def _vectors(cycles):
    rng = Random(417)
    mask = (1 << LANES) - 1
    words = (0, mask, mask, 0, 0, mask // 3, 2 * (mask // 3), mask // 3)
    for i in range(cycles):
        phase = i % 16
        if phase < len(words):
            value = words[phase]
        elif phase == 8:
            value = 1 << ((i // 16) % LANES)
        else:
            value = rng.getrandbits(LANES)
        word = f"{value:0{LANES}b}"
        yield word, word


def _lane(blocks, index, diagonal):
    rotation, pattern = divmod(index, len(_BASE))
    route = tuple((rotation + side) % 4 for side in _BASE[pattern])
    anchor = 8 + 16 * pattern, 72, 8 + 16 * rotation

    def put(p, raw):
        if p in blocks:
            raise ValueError(f"diagonal fixture overlap at {p}")
        blocks[p] = raw
        return p

    def step(p, side, length=1):
        return lvs.shift(p, lvs.SIDE[_CARDINAL[side]], length)

    def diode(p, side):
        put(lvs.shift(p, lvs.DOWN), _GLASS[side % 2])
        put(p, f"repeater[facing={_CARDINAL[(side+2) % 4]},delay=1]")

    first, last = route[0], route[-1]
    pin = put(step(anchor, first, -3), f"lever[face=wall,facing={_CARDINAL[(first+2) % 4]}]")
    put(step(anchor, first, -2), _SOLID)
    diode(step(anchor, first, -1), first)
    p = put(anchor, _SOLID)
    if diagonal:
        for side in route:
            torch = put(step(p, side), f"redstone_wall_torch[facing={_CARDINAL[side]}]")
            p = put(lvs.shift(torch, lvs.UP), _SOLID)
    else:
        # Both axial runs have length two. Permute their positions among the
        # two upright lifts to exercise all six orders found in routed limbs.
        second = next((side for side in route if side != first), first)
        axes = iter((first, second))
        for action in _ORDERS[index % len(_ORDERS)]:
            if action == "R":
                side = next(axes)
                diode(step(p, side), side)
                p = put(step(p, side, 2), _SOLID)
            else:
                put(lvs.shift(p, lvs.UP), "redstone_torch")
                p = put(lvs.shift(p, lvs.UP, 2), _SOLID)
    diode(step(p, last), last)
    return pin, put(step(p, last, 2), lvs.LAMP)


def _recover(e, lamp, used):
    """Walk actual drivers and require a single serial, fully supported limb."""
    def take(p, block):
        if p in used or e.kind(p) != block:
            raise ValueError(f"aliased or missing {block} at {p}")
        used.add(p)

    path = [lamp]
    while path[-1] not in e.inputs:
        p = path[-1]
        pins = e.inputs_by_device.get(p, ())
        if len(pins) != 1 or pins[0] in path:
            raise ValueError(f"non-serial diagonal path at {p}")
        path.append(pins[0])
    path.reverse()
    if len(path) != 8:
        raise ValueError("wrong number of physical stages")
    lever, launch, *body, reader, out = path
    take(lever, "lever")
    take(out, lvs.LAMP)

    def repeater(p):
        take(p, "repeater")
        take(lvs.shift(p, lvs.DOWN), _GLASS[int(bool(e.dirs[p][2]))])
        if e.delay[p] != 1 or p in e.locks:
            raise ValueError(f"invalid isolated diode at {p}")
        return lvs.shift(p, e.dirs[p], -1)

    mount = lvs.shift(launch, e.dirs[launch])
    take(mount, _SOLID)
    if e.prop(lever, "face") != "wall" or lvs.shift(lever, e.facing(lever), -1) != mount:
        raise ValueError("lever does not drive the isolated input")
    start = previous = repeater(launch)
    take(start, _SOLID)
    bends, kind = [], []
    for p in body:
        if lvs.shift(p, e.dirs[p]) != previous:
            raise ValueError(f"unrelated launch contact at {p}")
        if e.kind(p) == "repeater":
            target = repeater(p)
            kind.append("R")
        else:
            if e.kind(p) not in lvs.TORCH:
                raise ValueError(f"unsupported lift at {p}")
            take(p, e.kind(p))
            target = lvs.shift(p, lvs.UP)
            kind.append("W" if e.kind(p) == "redstone_wall_torch" else "U")
            if kind[-1] == "W":
                bends.append(e.facing(p))
        take(target, _SOLID)
        previous = target
    if lvs.shift(reader, e.dirs[reader]) != previous or repeater(reader) != out:
        raise ValueError("wrong receiver contact")
    dx, dy, dz = (v-u for u, v in zip(start, previous, strict=True))
    if dy != 4 or abs(dx)+abs(dz) != 4 or dx % 2 or dz % 2:
        raise ValueError("unmatched planar or vertical displacement")
    profile = "".join(kind)
    if profile != "WWWW" and sorted(kind) != list("RRUU"):
        raise ValueError("wrong polarity or mixed reference transport")
    return path, profile, tuple(bends)


def _preflight(e, paths, inputs):
    """Check every forced and held level from the settled, all-low word."""
    devices, probes = {}, {}
    for i, path in enumerate(paths):
        devices[path[0]] = Device("source")
        level = 0
        for p in path[1:-1]:
            invert = e.kind(p) in lvs.TORCH
            if invert:
                level = 15 - level
            devices[p] = Device("torch" if invert else "repeater", e.pin(p), initial=level)
        probes[i] = path[-2]
    stream = list(_vectors(20))
    events = [(1 + 16 * t, q, 15 * int(word[i])) for t, (word, _) in enumerate(stream)
              for i, q in enumerate(inputs)]
    run = Network(devices, probes=probes).run(events, 16 * len(stream) + 2)
    if run["warning_counts"]:
        raise ValueError(f"unstable staircase transport {run['warning_counts']}")
    samples = run["samples"]
    for i in probes:
        actual = [(v["gt"], v["signals"][i]) for u, v in zip(samples, samples[1:])
                  if u["signals"][i] != v["signals"][i]]
        expected = [(1 + 16*t + 12, 15 * int(word[i])) for t, (_, word) in enumerate(stream)
                    if word[i] != (stream[t-1][1][i] if t else "0")]
        if not actual or actual != expected:
            raise ValueError(f"incorrect edge or hold on diagonal lane {i}")
    return dict(status="PASS", vectors=len(stream), tested_interval_gt=16)


def audit(board):
    """Prove identity and terminal delay from the emitted blocks alone."""
    if len(board.inputs) != LANES or len(board.outputs) != LANES:
        raise ValueError("missing diagonal lane")
    layout = dict(inputs={f"d{i}": p for i, p in enumerate(board.inputs)},
                  outputs={f"q{i}": p for i, p in enumerate(board.outputs)})
    e = lvs.Extractor(layout, board.blocks)
    result = e.extract()
    for p in board.blocks:
        if any(e.prop(p, state, "false") != "false" for state in ("powered", "locked", "waterlogged")):
            raise ValueError(f"precharged or wet test fixture at {p}")
    if e.locks or any(e.arr[q] != 6 for q in board.outputs):
        raise ValueError("unbalanced or side-locked diagonal transport")
    used = set()
    rows = [_recover(e, q, used) for q in board.outputs]
    if used != board.blocks.keys():
        raise ValueError("unaccounted material in diagonal fixture")
    profiles = Counter(profile for _, profile, _ in rows)
    forms = {shape for _, _, shape in rows if shape}
    if forms:
        if len(forms) != LANES or profiles != {"WWWW": LANES}:
            raise ValueError("incomplete orientation coverage")
    elif len(profiles) != 6:
        raise ValueError("incomplete reference order coverage")
    counts = Counter(sum(u != v for u, v in zip(path, path[1:])) for path in forms)
    drivers = {f"d{i}": i+2 for i in range(LANES)}
    outputs = {f"q{i}": i+2 for i in range(LANES)}
    gold = Reference(drivers, outputs, {}, {}, None, [], "", "diagonal identity", {})
    with TemporaryDirectory() as tmp:
        report = redproof.prove(gold, result.graph, tmp)
        if report["status"] != "PROVED":
            raise ValueError("diagonal equivalence failed")
        redproof.replay(gold, result.graph, tmp)
    return dict(
        delay_rt=6, core_delay_rt=4, rise=4, planar_distance=4, lanes=LANES,
        core_blocks_per_lane=8 if forms else 10, bends={str(k): v for k, v in sorted(counts.items())},
        link="side_torch_stair" if forms else "two_upright_lifts_and_two_planar_steps",
        orders=dict(sorted(profiles.items())), lvs="PASS", materials=result.stats["materials"],
        preflight=_preflight(e, [path for path, _, _ in rows], board.inputs), monotone_outputs=True,
        redproof={key: report[key] for key in (
            "status", "checked_bits", "physical_graph_sha256", "miter_sha256",
            "reference_sha256", "evidence_sha256",
        )},
    )


def pairs(cycles: int) -> dict[str, tuple[Fixture, Fixture]]:
    if type(cycles) is not int or cycles < 1:
        raise ValueError("expected a positive cycle count")
    pair = []
    for diagonal in (False, True):
        blocks = {}
        pins = [_lane(blocks, i, diagonal) for i in range(LANES)]
        inputs, outputs = map(list, zip(*pins, strict=True))
        board = Fixture(blocks, inputs, outputs, list(_vectors(cycles)), 32, {})
        board.details.update(audit(board))
        pair.append(board)
    a, b = pair
    if a.inputs != b.inputs or a.outputs != b.outputs or a.geometry["chunks"] != b.geometry["chunks"]:
        raise ValueError("unmatched endpoints or chunk footprint")
    return {"diagonal": check_pair((a, b), cycles)}
