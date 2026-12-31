"""Offline study of the shortest legal registered address returns.

The old Q trace, independent seed, real 5,068-endpoint phase miter, adverse
launch windows, two evaluation orders and complete ordered address sweep
are retained. Timing transfer is reported separately from a routed CPU.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from rededa.verify import lvs

from . import (
    address_capture_study,
    address_capture_sweep,
    address_fast,
    address_fast_receipt,
    address_fast_source,
    short_bank_wave,
)
from .address_capture import bounds
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _inventory, _read


def _stimuli(original, modified, basis):
    """Compare each issued state pattern under both physical propagation schedules."""
    seed, count = basis["seed"], basis["samples"]
    rng = Random(seed)
    values = dict(
        archived=original["observations"],
        independent=["".join(str(rng.getrandbits(1)) for _ in original["sources"])
                     for _ in range(count)],
    )
    tests = {}
    for family, states in values.items():
        for edge in ("first", "last"):
            for reverse in (False, True):
                key = family + "-" + edge + ("-reverse" if reverse else "-forward")
                old = short_bank_wave.wave(original, states, release=edge, reverse=reverse)
                new = short_bank_wave.wave(modified, states, release=edge, reverse=reverse)
                old_hash, new_hash = (sha256(_json(r)).hexdigest() for r in (old, new))
                check(old_hash == basis["trials"][key]["address_sha256"],
                      "source replay changed the archived adverse launch")
                check(old["controls_sha256"] == new["controls_sha256"]
                      and old["initial"] == new["initial"]
                      and [f["final"] for f in old["frames"]] == [f["final"] for f in new["frames"]],
                      "return replacement changed an address word")
                tests[key] = dict(
                    cycles=len(states), control_sha256=old["controls_sha256"],
                    original_sha256=old_hash, accelerated_sha256=new_hash,
                    original_extra=old["extra"], accelerated_extra=new["extra"],
                    original_changes=old["cone_changes"], accelerated_changes=new["cone_changes"],
                )
    check(any(r["original_extra"] for r in tests.values()),
          "no retained input hazard in the reference suite")
    return tests


def _budget(derived, suffix, half):
    """Price each measured leg individually. No bit permutation is assumed."""
    times = derived["timing"]["output_rt"]
    loads = []
    for role, row in suffix["suffix"].items():
        for i, (arrival, delay) in enumerate(zip(times, row["delay_rt"], strict=True)):
            if delay is not None:
                loads.append((arrival + delay, i, role, arrival, delay))
    peak, bit, role, terminal, remaining = max(loads)
    return dict(
        controlling_bit=bit, controlling_path=role, terminal_rt=terminal, suffix_rt=remaining,
        latest_rt=peak, half_rt=half, required_half_rt=(peak + 13) // 2,
        setup_slack_rt=2*half - 12 - peak,
    )


def _damaged(original, modified, plan, surface):
    """A reversed actuator must fail actual geometry even with unchanged Boolean ports."""
    bad = deepcopy(plan)
    pole = tuple(bad["accepted"][0]["door"])
    match, = (r for r in bad["delta"] if tuple(r[:3]) == pole)
    old = match[4]
    match[4] = old.replace("facing=north", "facing=south")
    check(match[4] != old, "no mutable actuator for the electrical control")
    try:
        address_fast_receipt.verify(original, modified, bad, surface)
    except lvs.RuleError as exc:
        check(exc.info["rule"] == "EDGE.TRAP", "unexpected physical rejection")
        return dict(status="REJECT", position=pole, original=old, replacement=match[4],
                    rule=exc.info["rule"])
    raise ValueError("reversed physical actuator was accepted")


def _validate(folder):
    original = _read(folder / "original.json")
    basis = _read(folder / "basis.json")
    suffix = _read(folder / "suffix.json")
    source = _read(folder / "source.json")
    selection = _read(folder / "selection.json")
    check(source["from_die"] == original["layout_sha256"] == suffix["layout_sha256"]
          and source["original_sha256"] == basis["projection_sha256"] == sha256(_json(original)).hexdigest()
          and source["basis_sha256"] == suffix["local_sha256"] == sha256(_json(basis)).hexdigest()
          and source["suffix_sha256"] == sha256(_json(suffix)).hexdigest(),
          "unbound timing or state reference")
    target = address_fast.ceiling(basis, suffix, source["target"]["half_rt"])
    columns, analysis = address_fast.columns(original, target)
    check(source["target"] == selection["target"] == target
          and _json(selection["selected"]) == _json([asdict(c) for c in columns])
          and _json(selection["screen"]) == _json(analysis)
          and _json(source["before"]) == _json(bounds(original)), "physical phase selection changed")
    decisions = selection["plan"]
    expected = {c.bulb: asdict(c) for c in columns}
    actual = {}
    for row in (*decisions["accepted"], *decisions["rejected"]):
        pin = tuple(row["bulb"])
        check(pin in expected and pin not in actual, "missing, duplicate or unpriced physical shaft")
        actual[pin] = {k: row[k] for k in expected[pin]}
        check(_json(actual[pin]) == _json(expected[pin]), "address timing or column selection changed")
    check(expected.keys() == actual.keys() and selection["options"]["partial"] == source["partial"],
          "shaft roster or physical mode differs")
    for row in decisions["accepted"]:
        check(row["saving_rt"] >= row["required_rt"] and (source["partial"] or row["retained"] == 1),
              "the selected physical height does not meet the requested cutoff")
    return original, basis, suffix, source, selection["plan"]


def exercise(folder, *, replay=False):
    """Read the timing overlay and execute all unchanged isolated gates."""
    folder = Path(folder)
    original, basis, suffix, source, plan = _validate(folder)
    if source["status"] == "REJECT":
        check(source.get("rejected") or source.get("unsupported")
              or source.get("after", {}).get("last_rt", 0) > source["target"]["last_rt"]
              or not plan["accepted"], "unsupported negative result")
        return dict(status="REJECT", verdict="REJECT", reason=source["reason"])
    check(source["status"] == "CANDIDATE" and not plan["rejected"], "incomplete column budget")
    projected = _read(folder / "projection.json")
    surface = _read(folder / "witness.json")
    check(sha256(_json(projected)).hexdigest() == source["projection_sha256"]
          and sha256(_json(surface)).hexdigest() == source["witness_sha256"]
          and _json(bounds(projected)) == _json(source["after"])
          and source["after"]["last_rt"] <= source["target"]["last_rt"],
          "source body, side supports or physical window changed")
    shape = address_fast_receipt.verify(original, projected, plan, surface)
    before, after = (source["audit"][k] for k in ("before", "after"))
    check(shape == source["shape"] and before["graph_sha256"] == after["graph_sha256"]
          and before["skew_rt"] == after["skew_rt"] == 0
          and before["insertion_rt"] == after["insertion_rt"]
          and before["state_bits"] == after["state_bits"]
          and after["min_bank_hold_rt"] >= 3, "clock, cut or activation geometry no longer agrees")
    fault = _damaged(original, projected, plan, surface)
    waves = _stimuli(original, projected, basis)
    half = source["target"]["half_rt"]
    chip = folder / "hold"
    new = address_capture_study.run(
        projected, chip, samples=basis["samples"], seed=basis["seed"],
        test_half_rt=half, replay=replay,
    )
    check(new["proof"]["status"] == "PROVED"
          and new["proof"]["checked_bits"] == basis["proof"]["checked_bits"]
          and new["proof"]["state_bits"] == basis["proof"]["state_bits"]
          and new["faults"]["negative"]["status"] == "COUNTEREXAMPLE",
          "a phase, branch, state or negative goal was dropped")
    for key, comparison in waves.items():
        check(comparison["accelerated_sha256"] == new["trials"][key]["address_sha256"]
              and new["trials"][key]["writes_sha256"] == basis["trials"][key]["writes_sha256"],
              "a trace or a logical write was switched during comparison")
    sweep = {}
    for reverse in (False, True):
        tag = "reverse" if reverse else "forward"
        timed = address_capture_sweep.run(
            chip, folder / (tag + ".json"), reverse=reverse, replay=replay,
        )
        check(timed["ordered_pairs"] == (1 << (2 * len(original["pins"])))
              and not sum(timed["measurement"]["extra_edges"].values()), "incomplete challenge")
        sweep[tag] = dict(ordered_pairs=timed["ordered_pairs"], raw_edges=timed["raw_edges"],
                          measurement=timed["measurement"])
    old = _budget(basis, suffix, half)
    current = _budget(new, suffix, half)
    result = dict(
        format="minechip/address-fast-transfer-1", status="SCREENED" if current["setup_slack_rt"] >= 0
        else "REJECT", verdict="DEFER",
        scope="Existing CPU suffix plus a separately verified memory. New placement and Java pending.",
        original=old, proposed=current, recovered_rt=old["latest_rt"]-current["latest_rt"],
        waveforms=waves, shape=shape, fault=fault, sweep=sweep,
        checked_bits=new["proof"]["checked_bits"], state_bits=new["proof"]["state_bits"],
        phase_sha256=sha256(_json(new)).hexdigest(),
    )
    _file(folder / "transfer.json", result, replay)
    return result


def replay(path, *, expected_sha256=None):
    """Reload the source slice, geometry and both pressure orders without compiling RTL."""
    folder = Path(path)
    if folder.is_file():
        check(folder.name in ("transfer.json", "source.json"), "incorrect address transfer manifest")
        folder = folder.parent
    files = _inventory(folder)
    digest = sha256(_json(files)).hexdigest()
    check(expected_sha256 is None or expected_sha256 == digest, "changed address transfer evidence")
    result = exercise(folder, replay=True)
    check(files == _inventory(folder), "archive changed while replaying")
    return dict(
        format="minechip/address-fast-replay-1", status="REPLAYED", verdict=result["verdict"],
        files=len(files), evidence_sha256=digest, measured=result["status"],
        checked_bits=result.get("checked_bits"), proposed=result.get("proposed"),
    )


def main(argv=None):
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--layout", type=Path)
    p.add_argument("--reference", type=Path)
    p.add_argument("--suffix", type=Path)
    p.add_argument("--half", type=int)
    p.add_argument("--partial", action="store_true")
    args = p.parse_args(argv)
    if args.layout is None:
        result = replay(args.folder)
    else:
        if not (args.reference and args.suffix and args.half):
            p.error("generation requires --reference, --suffix and --half")
        address_fast_source.prepare(
            args.layout, args.reference, args.suffix, args.folder,
            half_rt=args.half, partial=args.partial,
        )
        result = exercise(args.folder)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
