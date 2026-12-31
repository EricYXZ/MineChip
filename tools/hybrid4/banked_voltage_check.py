"""Prove disjoint strength state and control sharing from complete multi-byte voxels.

Each nibble is first traced in the full array. It is then independently
re-extracted from a closed, backed projection, with exactly its own data,
write enable and common clock/address. Connectivity and delay must agree
pointwise before a local free-state proof can contribute to the union.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from rededa.pnr import signal_strength as ss
from tools.weave3_micro.meter import require

from . import lab_io as io, retained_lvs, retained_proof, retained_timing


def _projection(view, b, j):
    width = b.width
    inputs = [*b.inputs[4*j:4*j+4], *b.inputs[width:width+6], b.inputs[width+6+j//2], b.inputs[-1]]
    controls = set(inputs)
    outputs = b.outputs[4*j:4*j+4]
    todo = list(outputs)
    equations = {}
    positions = set()
    while todo:
        p = todo.pop()
        if p in equations:
            continue
        positions.add(p)
        op, parents, arg, _ = equations[p] = view.equation(p)
        if op in ("compare", "subtract"):
            require(arg < 0, "analog override on live byte channel")
        if view.at(p)[0] in ss._DIODES:
            positions.add(ss._add(p, ss._DOWN))
        if op == "lever":
            require(p in controls, "foreign data or byte mask drives this channel")
            positions.add(ss._add(p, view.at(p)[1]))
        todo.extend(parents)
    require(controls <= equations.keys(), "missing address, enable, clock or data bit")
    raw = {p: b.blocks[p] for p in sorted(positions)}
    single = SimpleNamespace(depth=8, width=4, reads=1, inputs=inputs, outputs=outputs,
                             probes=b.lane_probes[j], blocks=raw)
    candidate = retained_lvs.Array(single)
    require(candidate.eq == equations, "an adjacent lane changed the electrical graph")
    return candidate, positions


def extract(b):
    require(b.width in (8, 16, 24, 32) and b.reads == 1 and b.depth == 8
            and len(b.outputs) == len(set(b.outputs)) == b.width
            and len(b.inputs) == len(set(b.inputs)) == b.width + 7 + b.width//8
            and len(b.lane_probes) == b.width//4, "incomplete physical word interface")
    view = ss._Layout([(*p, raw) for p, raw in b.blocks.items()])
    require(view.controls == set(b.inputs), "unregistered external input")
    claimed = set()
    loops = set()
    times = set()
    channels = []
    for j in range(b.width//4):
        lane, points = _projection(view, b, j)
        claimed.update(points)
        times.add((lane.open_rt, lane.inhibit_rt, lane.close_rt))
        for cell in lane.cells:
            require(loops.isdisjoint(cell.loop), "aliased nibble feedback")
            loops.update(cell.loop)
        channels.append(lane)
    require(claimed == b.blocks.keys(), f"{len(b.blocks.keys() - claimed)} orphan blocks")
    require(len(times) == 1, f"byte write skew {sorted(times)}")
    return channels


def characterize(b, channels):
    union = {}
    observations = []
    for e in channels:
        for p, data in e.eq.items():
            require(union.setdefault(p, data) == data, "nonidentical shared conductor")
        observations.append(e.describe())
    size = [max(axis)-min(axis)+1 for axis in zip(*b.blocks, strict=True)]
    return dict(format="minechip/byte-array-1", width=b.width, depth=b.depth, pins=len(b.inputs),
                blocks=len(b.blocks), size=size, equations=len(union), state_bits=b.width*b.depth,
                write_groups=b.width//8, aperture_rt=observations[0]["aperture_rt"], skew_rt=0,
                lanes=observations, constraints=[retained_timing.bounds(e) for e in channels],
                layout=io.sha([[*p, s] for p, s in sorted(b.blocks.items())]))


def certify(b, folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    channels = extract(b)
    report = characterize(b, channels)
    proofs = []
    for j, e in enumerate(channels):
        proof = retained_proof.certify(e, folder / f"lane-{j:02d}", replay=replay)
        proofs.append(proof)
        print("LANE", j, proof["status"], proof["checked_bits"], flush=True)
    require(all(proof["status"] == "PROVED" for proof in proofs), "incomplete lane proof")
    report.update(status="SCREENED", proofs=proofs, checked_bits=sum(p["checked_bits"] for p in proofs))
    return io.freeze(folder / "summary.json", report, replay)
