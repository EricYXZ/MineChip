"""Attempt an actual overlay on an immutable routed CPU, retaining all failures.

There is no release path from this harness. Even a successful static splice
requires a new physical cold run and an independent Java comparison.
"""
from __future__ import annotations

from collections import Counter
import gc
from hashlib import sha256
import json
from pathlib import Path

from rededa.pnr import near_bank, near_bank_lvs, near_bank_proof
from rededa.verify import lvs

from . import (
    address_capture,
    address_fast_receipt,
    address_fast_source,
    address_fast_study,
    address_install,
    address_install_verify,
    short_bank,
    short_bank_proof,
)
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _inventory, _read


def _physical(project, archive):
    """Restore only the audited six-axis footprint and retain all other actual blocks."""
    original, _, _, receipt, plan = address_fast_study._validate(archive)
    check(receipt["status"] == "CANDIDATE" and not plan["rejected"]
          and all(row["retained"] == 1 for row in plan["accepted"]),
          "installation requires production-supported complete shafts")
    projection = _read(archive / "projection.json")
    witness = _read(archive / "witness.json")
    check(address_fast_receipt.verify(original, projection, plan, witness) == receipt["shape"],
          "the source geometry is not the approved physical overlay")
    readback = (project / "layout.json").read_bytes()
    check(sha256(readback).hexdigest() == original["layout_sha256"],
          "base layout differs from the original measured design")
    chip = json.loads(readback)
    del readback
    actual, pool = {}, {}
    for x, y, z, raw, *_ in chip.pop("blocks"):
        check((x, y, z) not in actual, "duplicate material in the original board")
        actual[x, y, z] = pool.setdefault(raw, raw)
    check(address_fast_receipt.shell(actual, plan["accepted"]) == witness,
          "adjacent original support cells changed")
    for x, y, z, old, new in plan["delta"]:
        check(actual.get((x, y, z)) == old and new, "stale source overlay or unexpected erase")
        actual[x, y, z] = new
    gc.collect()
    area = address_install.select(chip, projection)
    e = lvs.Extractor(chip, actual)
    old_check = address_fast_source._checked(e)
    check(old_check == receipt["audit"]["after"],
          "the original transparent circuit has a different clock or graph")
    check(_json(address_fast_source._slice(e, projection)) == _json(projection["devices"]),
          "physical launch changed before placement")
    bank_dir = project / "banks" / str(list(chip["near_banks"]).index(area))
    signed = near_bank_proof.replay(bank_dir, extractor=e, timeout_ms=180000)
    bare = json.loads((bank_dir / "bare.json").read_bytes())
    check(signed["status"] == "PROVED" and signed["binding"]["names"] == chip["near_banks"][area]["names"]
          and signed["spec"]["rows"] == projection["rows"]
          and signed["spec"]["width"] == projection["width"]
          and signed["spec"]["groups"] == 1, "wrong old memory proof or aperture")
    return e, area, bare, signed, old_check, projection


def _master(archive, projection):
    limits = address_capture.bounds(projection)
    native = near_bank.make(projection["rows"], projection["width"], south_read=True)
    contract = short_bank_proof.boundary(native, near_bank_lvs._probe(native))
    del native
    master = short_bank.make(contract.rows, len(contract.outputs), shared=True, share_data=True)
    old = near_bank_lvs._probe(master)
    hold = address_capture.build(master, limits)
    recorded = archive / "hold"
    approved = _read(recorded / "summary.json")
    image = _json(dict(
        blocks=[[*p, raw] for p, raw in sorted(hold.blocks.items())],
        inputs=hold.inputs, outputs=hold.outputs, clock=hold.clock, registers=hold.registers,
    ))
    check(image == (recorded / "electrodes.json").read_bytes()
          and sha256(image).hexdigest() == approved["electrodes_sha256"]
          and sha256(_json(projection)).hexdigest() == approved["projection_sha256"]
          and approved["proof"]["status"] == "PROVED"
          and approved["faults"]["negative"]["status"] == "COUNTEREXAMPLE",
          "the real guarded bank differs from the tested device")
    return (master, old), hold, contract, limits, approved


def _protect(e, layout, blocks):
    """No material in the ROM service region or any neighboring face may change."""
    from rededa.pnr import hex_program

    info = e.layout["program_rom"]
    check(info == layout["program_rom"] and "hex" in info, "the editable cartridge was changed")
    coordinates = [tuple(p) for _, _, p in hex_program.contacts(info)]
    check(len(coordinates) == len(set(coordinates)) > 0, "overlapping or missing service ports")
    protected = set(coordinates)
    for q in coordinates:
        protected.update(lvs.shift(q, v) for v in (*lvs.SIDE.values(), lvs.UP, lvs.DOWN))
    check(all(e.b.get(q) == blocks.get(q) for q in protected),
          "a writable reference is obstructed or its neighborhood changed")
    return dict(
        sockets=len(coordinates), protected=len(protected),
        physical_sha256=sha256(_json([[*q, blocks.get(q)] for q in sorted(protected)])).hexdigest(),
    )


def _measure(blocks):
    old = Counter()
    chunks = set()
    low = [10**9] * 3
    high = [-10**9] * 3
    for q, v in blocks.items():
        old[lvs.parse(v)[0]] += 1
        chunks.add((q[0]//16, q[2]//16))
        for i, pos in enumerate(q):
            low[i] = min(low[i], pos)
            high[i] = max(high[i], pos)
    return dict(blocks=len(blocks), materials=dict(old), chunks=len(chunks), low=low, high=high)


def run(project, archive, folder, *, lift=4, replay=False, spaced=False, brace=False):
    """Reconstruct a frozen original and check a proposed in-place installation."""
    project, archive, folder = map(Path, (project, archive, folder))
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    stage = "source"
    result = dict(
        format="minechip/address-install-screen-1", verdict="DEFER", lift=lift,
        frozen_sha256=sha256(_json(_inventory(archive))).hexdigest(),
    )
    if brace:
        result["brace"] = True
    try:
        initial, name, raw, signed, prior, projection = _physical(project, archive)
        result["original"] = dict(
            timing=prior, master_sha256=signed["evidence_sha256"], **_measure(initial.b),
        )
        result["signature"] = dict(
            layout_sha256=projection["source_layout_sha256"], projected_sha256=projection["layout_sha256"],
            process_sha256=sha256((project / "process.json").read_bytes()).hexdigest(),
        )
        stage = "body"
        standalone, hold, contract, limits, approved = _master(archive, projection)
        if spaced:
            from . import address_install_spacing as spacing

            blocked = spacing.spacing(initial, raw, initial.layout["near_banks"][name], standalone[0])
            steps = spacing.pairs(contract.rows, set(blocked))
            master, hold = spacing.build(standalone[0], steps, limits)
            standalone = master, near_bank_lvs._probe(master)
            result["spacing"] = dict(blocked=blocked, rows=steps, master=short_bank_proof.metrics(
                master, standalone[1],
            ))
        stage = "splice"
        layout, blocks, plan = address_install.build(
            initial, name, raw, hold, pdk=json.loads((project / "process.json").read_bytes()), lift=lift,
            move_clock=spaced, brace=brace,
        )
        result["plan_sha256"] = _file(folder / "plan.json", plan, replay)
        stage = "service"
        result["rom"] = _protect(initial, layout, blocks)
        result["proposed"] = _measure(blocks)
        original = address_install_verify.prior(initial, name, raw, plan)
        del raw, initial
        gc.collect()
        stage = "installed"
        checked = address_install_verify.audit(
            lvs.Extractor(layout, blocks), name, plan, standalone, hold, contract,
            projection, limits, original, proof_folder=folder / "phase", replay=replay,
        )
        result.update(audit=checked)
        stage = "qualification"
        check(checked["sample_phase"]["checked_bits"] == approved["proof"]["checked_bits"]
              and checked["sample_phase"]["hashes"]["gold.json"] == approved["proof"]["hashes"]["gold.json"]
              and (spaced or checked["sample_phase"]["miter_sha256"] == approved["proof"]["miter_sha256"]),
              "installed phase mapping differs from the full projected proof")
        check(checked["clock"]["skew_rt"] == 0 and checked["clock"]["min_bank_hold_rt"] >= 3
              and checked["clock"]["insertion_rt"] == prior["insertion_rt"]
              and checked["clock"]["complete_rt"] <= prior["feedback_rt"]
              and checked["clock"]["required_half_rt"] <= prior["min_half_rt"],
              "new physical paths make the CPU slower or violate hold")
        result.update(status="SCREENED", stage=stage)
    except (ValueError, lvs.RuleError) as exc:
        if replay:
            previous = _read(folder / "summary.json")
            if previous["status"] != "REJECT":
                raise
        result.update(status="REJECT", verdict="REJECT", stage=stage, reason=str(exc))
    _file(folder / "summary.json", result, replay)
    return result


def replay(project, archive, folder, *, expected_sha256=None):
    folder = Path(folder)
    files = _inventory(folder)
    digest = sha256(_json(files)).hexdigest()
    check(expected_sha256 is None or expected_sha256 == digest, "changed installation evidence")
    index = _read(folder / "summary.json")
    result = run(project, archive, folder, lift=index["lift"], replay=True,
                 spaced="spacing" in index, brace=index.get("brace", False))
    check(files == _inventory(folder), "installation replay is not read-only")
    return dict(
        status="REPLAYED", evidence_sha256=digest, files=len(files),
        verdict=result["verdict"], measured=result["status"], stage=result["stage"],
    )
