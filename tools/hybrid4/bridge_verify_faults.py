"""Physical bridge defects, including a hidden pre-restoration strength error."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from rededa import redproof
from rededa.pnr import signal_strength as ss
from tools.weave3_micro.meter import require

from . import lab_io as io
from .bridge_extract import Extracted
from .bridge_proof import miter
from .bridge_verify import integer_check


def leak_arm(board, port):
    require(port in ("a", "i"), "unknown selection arm")
    trial = deepcopy(board)
    p = trial.probes["arm", port, 0]
    require("mode=subtract" in trial.blocks[p], "expected a physical mask")
    trial.blocks[p] = trial.blocks[p].replace("mode=subtract", "mode=compare")
    return trial


def flattened_threshold(board):
    """A compare at three has the same truth value as positive (4 - input).

    Their strengths differ before the one-bit restorer. The physical ADC
    residues, both banks of registers, all lamps and state transitions agree.
    """
    nominal = Extracted(board)
    q = nominal.points["gap", "x", 0, 4]
    ref = nominal.eq[q][1][0]
    require(
        board.blocks[ref] == "composter[level=4]" and "mode=subtract" in board.blocks[q],
        "missing independent four-threshold",
    )
    b = deepcopy(board)
    b.blocks[q] = b.blocks[q].replace("mode=subtract", "mode=compare")
    b.blocks[ref] = "composter[level=3]"
    return b


def skewed_aperture(board, *, commit=False):
    e = Extracted(board)
    side = e.eq[e.back[0] if commit else e.front[0]][1][1]
    current = e.eq[side][3]
    b = deepcopy(board)
    b.blocks[side] = b.blocks[side].replace(f"delay={current}", f"delay={current % 4 + 1}")
    return b


def suppress_branch(board):
    """Convert a unary branch driver to a physically inhibited comparator."""
    e = Extracted(board)
    stop = e.probes["any", e.lanes - 1]
    q = e.eq[e.back[-1]][1][0]
    while q != stop:
        kind, src, _, _ = e.eq[q]
        require(len(src) == 1 and kind in ("max", "repeater"), "ambiguous final branch")
        if kind == "repeater":
            _, direction, _ = ss._parse(board.blocks[q])
            dx, _, dz = direction
            for delta in ((dz, 0, dx), (-dz, 0, -dx)):
                power = ss._add(q, delta)
                if power in board.blocks or any(
                    ss._add(power, d) in e.outputs for d in ss._DIRECTIONS
                ):
                    continue
                face = next(name for name, v in ss._FACING.items() if v == direction)
                trial = deepcopy(board)
                trial.blocks[q] = f"comparator[mode=subtract,facing={face}]"
                trial.blocks[power] = "redstone_block"
                trial.late.append(power)
                return trial
        (q,) = src
    raise ValueError("no isolated branch diode for a physical fault")


def _check(e, path, *, omit, replay):
    reference, graph, bits = miter(e)
    if omit:
        pos = sorted(e.points, key=repr).index(("gap", "x", 0, 4))
        remove = {f"tap{pos}_{k}" for k in range(4)}
        keep = {k: v for k, v in reference.outputs.items() if k not in remove}
        reference = replace(reference, outputs=keep)
        graph["outputs"] = {k: graph["outputs"][k] for k in keep}
        bits -= 4
    if not replay:
        redproof.prove(reference, graph, path, timeout_ms=120000, lemmas=True)
    checked = redproof.replay(reference, graph, path, timeout_ms=120000)
    expected = "PROVED" if omit else "COUNTEREXAMPLE"
    require(
        checked["status"] == expected and checked["checked_bits"] == bits,
        "unclassified or undetected bridge defect",
    )
    return dict(
        status=expected, checked_bits=bits, omitted_bits=4 if omit else 0, hashes=io.hashes(path)
    )


def study(board, folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    records = []
    cases = [
        ("payload", leak_arm(board, "a")),
        ("immediate", leak_arm(board, "i")),
        ("threshold", flattened_threshold(board)),
        ("aperture", skewed_aperture(board)),
    ]
    modern = (
        not replay
        or io.read(folder / "summary.json")["format"] == "minechip/hybrid4-bridge-faults-2"
    )
    if modern:
        cases.extend(
            [("commit", skewed_aperture(board, commit=True)), ("branch", suppress_branch(board))]
        )
    for tag, changed in cases:
        edits = [
            [*p, board.blocks.get(p, "air"), raw]
            for p, raw in sorted(changed.blocks.items())
            if raw != board.blocks.get(p)
        ]
        require(edits, "inert bridge fault")
        row = dict(case=tag, edits=edits)
        if tag in ("aperture", "commit"):
            try:
                Extracted(changed)
            except ValueError as exc:
                require("skew" in str(exc), "unrelated aperture failure")
                row.update(stage="LVS", reason=str(exc))
            else:
                raise ValueError("skewed lock clock was not detected")
        else:
            e = Extracted(changed)
            try:
                integer_check(e)
            except ValueError as exc:
                failure = str(exc)
            else:
                raise ValueError("altered strength escaped integer check")
            proofs = []
            if tag == "threshold":
                proofs.append(_check(e, folder / (tag + "-omitted"), omit=True, replay=replay))
            proofs.append(_check(e, folder / (tag + "-full"), omit=False, replay=replay))
            row.update(stage="RedProof", reason=failure, mutant_sha256=e.digest, proofs=proofs)
        records.append(row)
    result = dict(
        format=f"minechip/hybrid4-bridge-faults-{2 if modern else 1}",
        status="PASS",
        original_sha256=Extracted(board).digest,
        cases=records,
    )
    return io.freeze(folder / "summary.json", result, replay)
