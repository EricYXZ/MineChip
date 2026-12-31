"""Physical controls for strength signoff, including an output-invisible defect."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from . import hybrid_rom, hybrid_rom_proof, lvs, redproof


def _need(condition, reason):
    if not condition:
        raise ValueError("strength fault study: " + reason)


def _compare(blocks, point):
    raw = blocks[point]
    _need("mode=subtract" in raw, "mutation expected a subtractor")
    return raw.replace("mode=subtract", "mode=compare")


def _proof(model, folder, replay, *, omit=None):
    gold, net, _ = hybrid_rom_proof.miter(model)
    if omit is not None:
        # Retain every bit of every other endpoint, including the residue,
        # correction, restored bit, bus, every word mask and every output.
        n = sorted(model.points, key=repr).index(omit)
        excluded = {f"probe{n}_{i}" for i in range(4)}
        _need(excluded <= gold.outputs.keys(), "missing raw threshold goal")
        gold = replace(gold, outputs={k: v for k, v in gold.outputs.items() if k not in excluded})
        net["outputs"] = {k: net["outputs"][k] for k in gold.outputs}
    if not replay:
        _need(not folder.exists(), "refuse to replace a proof")
        redproof.prove(gold, net, folder, timeout_ms=180000, lemmas=True)
    result = redproof.replay(gold, net, folder, timeout_ms=180000)
    verdict = "COUNTEREXAMPLE" if omit is None else "PROVED"
    _need(result["status"] == verdict, "unexpected verdict for physical fault")
    return dict(
        status=verdict,
        omitted=list(omit) if omit else [],
        checked_bits=result["checked_bits"],
        hashes={p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())},
    )


def study(layout, folder, *, replay=False):
    """Recover all edited models from blocks and replay witnesses from disk.

    At a threshold of four, compare(3, x) has precisely the same nonzero
    set as max(4-x, 0), but usually a different magnitude. Ordinary digital
    lamps and even all other interior goals cannot distinguish this pair.
    """
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    blocks = lvs.layout_blocks(layout)
    model = hybrid_rom.inspect(layout, blocks)
    first = model.channels[0]
    index = first.bits[0] // 4
    gap = index, 4, "threshold"
    threshold = model.points[gap]
    source = model.eq[threshold][1][0]
    _need(model.eq[source] == ("constant", (), 4, 0), "missing physical threshold source")
    row = first.rows[0]
    edits = (
        ("unstable", {row.hi: "composter[level=7]"}),
        ("low-reference", {row.lo: "redstone_block"}),
        ("mask-mode", {row.mask: _compare(blocks, row.mask)}),
        ("reference-mode", {row.ref: _compare(blocks, row.ref)}),
        ("disconnected-bus", {model.points[index, 0, "prior"]: "glass"}),
        ("output-delay", {first.out[0]: blocks[first.out[0]].replace("delay=1", "delay=2")}),
    )
    cases = []

    def record(tag, changes):
        _need(all(blocks[p] != raw for p, raw in changes.items()), "ineffective physical change")
        return dict(label=tag, edits=[[*p, blocks[p], raw] for p, raw in sorted(changes.items())])

    for tag, changes in edits:
        case = record(tag, changes)
        try:
            hybrid_rom.inspect(layout, blocks | changes)
        except ValueError as failure:
            case.update(lvs="REJECT", diagnostic=str(failure))
        else:
            raise ValueError("unrejected physical fault " + tag)
        cases.append(case)
    for hidden in (False, True):
        changes = {threshold: _compare(blocks, threshold)}
        if hidden:
            changes[source] = "composter[level=3]"
        tag = "masked-gap" if hidden else "wrong-threshold"
        case = record(tag, changes)
        candidate = hybrid_rom.Socket(layout["program_rom"], blocks | changes, partial=False)
        try:
            hybrid_rom.inspect(layout, blocks | changes)
        except ValueError as failure:
            case.update(lvs="REJECT", diagnostic=str(failure))
        else:
            raise ValueError("undetected ADC error " + tag)
        if hidden:
            case["all_other_goals"] = _proof(candidate, folder / (tag + "-other"), replay, omit=gap)
        case["full"] = _proof(candidate, folder / (tag + "-full"), replay)
        cases.append(case)
    report = dict(
        format="minechip/hex-program-faults-1",
        status="PASS",
        geometry_sha256=hybrid_rom_proof._sha([[p, blocks[p]] for p in sorted(model.eq)]),
        cases=cases,
    )
    hybrid_rom_proof._emit(folder / "summary.json", report, replay)
    return report
