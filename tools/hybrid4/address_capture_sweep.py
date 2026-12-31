"""Challenge all ordered address changes with extra, deliberately staggered pulses.

This is a robustness test inside the measured per-bit launch bounds. It
overapproximates the realizable CPU inputs and does not replace the recorded
source projection or the independent stage proof.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from random import Random

from rededa.pnr import near_bank, near_bank_lvs

from . import address_capture, address_capture_events, address_capture_inspect
from . import short_bank, short_bank_proof
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _read


def walk(bits):
    """An Euler circuit of the complete directed address graph, loops included."""
    n = 1 << bits
    stack = [0]
    counter = [n] * n
    reverse = []
    while stack:
        here = stack[-1]
        if counter[here]:
            counter[here] -= 1
            stack.append(counter[here])
        else:
            reverse.append(stack.pop())
    result = reverse[::-1]
    check(result[0] == result[-1] == 0 and len(result) == n*n + 1
          and len(set(zip(result, result[1:]))) == n*n, "incomplete ordered address sweep")
    return result


def _attack(before, after, contacts):
    events = []
    for i, (first, last) in enumerate(contacts):
        check(last - first >= 4, "this bit cannot host a separated adverse pulse")
        initial = 15 * (before >> i & 1)
        final = 15 * (after >> i & 1)
        events.append((2 * first, i, 15 - initial))
        if initial != final:
            events.append((2 * ((first + last) // 2), i, initial))
        events.append((2 * last, i, final))
    return dict(final=after, events=sorted(events))


def run(folder, out, *, seed=0x43B147, reverse=False, replay=False):
    """Preload the physical words and require an exact read after every pulse train."""
    folder = Path(folder)
    data = _read(folder / "projection.json")
    manifest = _read(folder / "summary.json")
    check(manifest["projection_sha256"] == sha256(_json(data)).hexdigest(),
          "challenged source is not the signed projection")
    limits = address_capture.bounds(data)
    rows, width = tuple(data["rows"]), data["width"]
    baseline = near_bank.make(rows, width, south_read=True)
    contract = short_bank_proof.boundary(baseline, near_bank_lvs._probe(baseline))
    native = short_bank.make(rows, width, shared=True, share_data=True)
    pair = near_bank_lvs._probe(native)
    trial = address_capture.build(native, limits)
    physical = _json(dict(blocks=[[*q, v] for q, v in sorted(trial.blocks.items())],
                          inputs=trial.inputs, outputs=trial.outputs,
                          registers=trial.registers, clock=trial.clock))
    check(physical == (folder / "electrodes.json").read_bytes()
          and sha256(physical).hexdigest() == manifest["electrodes_sha256"],
          "different physical receiver")
    limits["half_rt"] = manifest["test_half_rt"] or limits["half_rt"]
    guard = address_capture_inspect.inspect(native, trial, pair, contract, limits)
    rng = Random(seed)
    writes = [(rng.getrandbits(width), code, 0, 1) for code in rows]
    check(len({d for d, *_ in writes}) == len(rows), "aliased preload")
    frames = [dict(final=0, events=[]) for _ in writes]
    order = walk(len(contract.read_address))
    for before, after in zip(order, order[1:]):
        frames.append(_attack(before, after, limits["contacts"]))
        writes.append((writes[-1][0], rows[-1], after, 0))
    wave = dict(initial=0, frames=frames)
    measure = address_capture_events.run(
        native, pair, contract, wave, writes, limits, guarded=guard, reverse=reverse,
    )
    check(measure["write_opens"] == measure["write_closes"] == len(rows) * width
          and not any(measure["extra_edges"].values()), "missed preload or excess read response")
    result = dict(
        format="minechip/address-capture-sweep-1", status="SCREENED", seed=seed, reverse=reverse,
        ordered_pairs=len(order)-1, raw_edges=sum(len(frame["events"]) for frame in frames),
        half_rt=limits["half_rt"], source_sha256=manifest["projection_sha256"],
        body_sha256=manifest["electrodes_sha256"], schedule_sha256=sha256(_json([wave, writes])).hexdigest(),
        measurement=measure,
    )
    _file(Path(out), result, replay)
    return result


def replay(folder, record):
    """Recreate the entire directed sweep, including its update order and preload."""
    specimen = _read(Path(record))
    result = run(folder, record, seed=specimen["seed"], reverse=specimen["reverse"], replay=True)
    return dict(
        status="REPLAYED", evidence_sha256=sha256(_json(result)).hexdigest(),
        ordered_pairs=result["ordered_pairs"], raw_edges=result["raw_edges"],
        extra_edges=sum(result["measurement"]["extra_edges"].values()),
    )
