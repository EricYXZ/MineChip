"""Plan and replay a detached timing-preserving physical lock-arm experiment.

The baseline is an actual signed Weave layout. Derive all candidates from
the latch electronics, never from user-visible names or placement tags.
This study has no route into production. Changes in operating speed must be
established separately on the native Java board.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json

from rededa.pnr import near_bank_lvs
from rededa.verify import lvs
from . import clock_leaf as leaf


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _boundary(e, changed):
    """Recheck every unedited gate's input, side lock and mechanism drive.

    Use the extracted physical contacts before any register/oscillator cut.
    Loads on the original lock outputs are effectively boundary ports. Their
    changing waveforms are checked separately, down to each real phase.
    """
    out = sha256()
    for p, kind in e.kinds.items():
        if p in changed:
            continue
        if kind in (lvs.BULB, lvs.TRAP, lvs.RAIL):
            sources = e.power(p)
        elif kind == "observer":
            sources = (lvs.shift(p, e.facing(p)),)
        elif p in e.inputs_by_device:
            sources = e.inputs_by_device[p]
        else:
            continue
        contact = (p, e.b[p], sources, e.dirs.get(p), e.locks.get(p), e.rec.get(p))
        out.update(repr(contact).encode("ascii"))
        out.update(b"\n")
    return out.hexdigest()


def _physical(e):
    """Compact record of the unchanged edge detectors and data D/Q terminals."""
    geometry = sorted(
        (r.get("master"), r.get("slave"), r.get("d"), r.get("tap"), r.get("observer"))
        for r in e.reg.values() if r.get("master")
    )
    return _hash((geometry, sorted(e.locks.items()), sorted(e.rec.items()),
                  sorted(e.qpins), sorted(e.wall_uses), sorted(e.observers)))


def _candidates(e):
    selected = []
    failed = []
    changed = {}
    preserve = set()
    counts = Counter(q for pins in e.inputs_by_device.values() for q in pins)
    for r in sorted((r for r in e.reg.values() if "master" in r), key=lambda r: r["master"]):
        try:
            site = leaf.locate(e, r["master"], r["slave"])
            before = leaf.transfer(e, site)
            proposal = leaf.propose(e, site, counts)
            reach = set(proposal)
            for p in proposal:
                reach.update(lvs.shift(p, d) for d in lvs.DIRECTIONS)
            leaf.require(not (changed.keys() & reach or preserve & proposal.keys()),
                         site.master, "overlapping clock substitutions")
        except lvs.RuleError as err:
            failed.append(dict(master=r["master"], error=err.info))
            continue
        changed.update(proposal)
        preserve.update(before["probes"])
        selected.append((site, before, proposal))
    return selected, failed, changed


def _aperture(e):
    near_bank_lvs._cut(e)
    wave = near_bank_lvs._Clock(e)
    timing = near_bank_lvs._timing(e, wave)
    leaf.require(timing["skew_rt"] == 0, None, "baseline has mismatched clock legs")
    leaf.require(
        timing["min_half_rt"] <= e.oscillator["half_rt"],
        None, "baseline ring is shorter than its data paths",
    )
    edges = sorted(
        (r["q"], r.get("d"), r.get("lock"), r.get("master_rt", r.get("open_rt")),
         r.get("slave_rt", r.get("close_rt")), r["hold_rt"])
        for r in e.reg.values()
    )
    return wave, dict(
        **{k: timing[k] for k in ("skew_rt", "insertion_rt", "min_bank_hold_rt",
                                  "feedback_rt", "readout_rt", "guard_rt", "min_half_rt",
                                  "setup_slack_rt")},
        pulse_count=len(timing["bank_pulses"]),
        aperture_sha256=_hash(edges),
        closed_edges=len(edges),
    )


def _fixes(changed):
    return [[*p, v] for p, v in sorted(changed.items())]


def _construct(layout, blocks):
    e = lvs.Extractor(layout, blocks)
    e.trace_devices()
    return e


def study(layout, *, activity=None):
    """Bounded-memory staged check. Never retain two full extraction indices."""
    if not layout.get("near_banks") or not layout.get("oscillator"):
        raise ValueError("requires a mixed storage board with a free-running clock")
    blocks = lvs.layout_blocks(layout)
    e = _construct(layout, blocks)
    selected, refused, changed = _candidates(e)
    # The shared-leaf slave side diode retains its old material. Its
    # immediate driver moves, so check that contact in transfer() as well.
    interior = set(changed) | {site.locks[1] for site, _, _ in selected}
    signature = _boundary(e, interior)
    physical = _physical(e)
    wave, schedule = _aperture(e)
    if activity is None:
        census = None
    else:
        census = activity(e, wave)
    for site, before, _ in selected:
        root_phase = 1 if site.common else -1
        leaf.require(
            wave.raw[site.trunk] == root_phase
            and all(wave.time[p] - wave.time[site.trunk] == dt
                    for p, (dt, _) in zip(site.locks, before["levels"], strict=True)),
            site.master, "cell transfer did not match the signed tree",
        )
    del e, wave
    before_count = len(blocks)
    originals = [[*p, blocks.get(p)] for p in sorted(changed)]
    for p, raw in changed.items():
        if raw is None:
            del blocks[p]
        else:
            blocks[p] = raw
    new = _construct(layout, blocks)
    leaf.require(_boundary(new, interior) == signature and _physical(new) == physical, None,
                 "an unrelated data gate, clock, mechanism or Q load changed")
    legs = []
    for site, before, patch in selected:
        other = leaf.locate(new, site.master, site.slave)
        leaf.require(other == site, site.master, "clock electrode or storage moved")
        after = leaf.transfer(new, site)
        leaf.require(
            before["levels"] == after["levels"] and after["calls"] < before["calls"]
            and after["changes"] <= before["changes"]
            and set(patch).intersection(new.inputs_by_device) <= after["probes"].keys(),
            site.master, "phase drift, extra switch or unproved new endpoint",
        )
        legs.append(dict(
            master=site.master, slave=site.slave, trunk=site.trunk,
            common=site.common, delay_rt=after["levels"][0][0],
            prior_calls=before["calls"], proposed_calls=after["calls"],
            before=before["clocks"], after=after["clocks"],
            before_writes=before["changes"], after_writes=after["changes"],
            endpoint_sha256=_hash(sorted(after["probes"].items())),
        ))
    return dict(
        format="minechip/offline-clock-leaves-1",
        status="SCREENED" if legs else "NO_FIT",
        measurement="static comparison only, no candidate Java throughput",
        timing=schedule,
        unmodified_electrical_boundary_sha256=signature,
        physical_terminals_sha256=physical,
        paired_bits=len(legs) + len(refused),
        replaced=len(legs),
        stationary_references=len(legs),
        added_comparator_entities=len(legs),
        blocks_before=before_count,
        blocks_after=len(blocks),
        projected_calls_saved=sum(d["prior_calls"] - d["proposed_calls"] for d in legs),
        projected_writes_saved=sum(d["before_writes"] - d["after_writes"] for d in legs),
        activity=census,
        legs=legs, excluded=refused, original=originals, edits=_fixes(changed),
    )


def execute(project, telemetry, folder, *, replay=False, adjacent=False):
    """Bind the raw run, signed layout and deterministic sparse edit witness."""
    from . import clock_census

    layout = project / "layout.json"
    spec = telemetry / "osc.json"
    if not spec.exists():
        spec = project / "osc.json"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    result_file = folder / "study.json"
    try:
        raw = json.loads(layout.read_bytes())
        spec_data = json.loads(spec.read_bytes())
        if adjacent:
            from . import clock_adjacent

            outcome = clock_adjacent.study(raw)
            leaf.require(
                spec_data["period_gt"] == raw["oscillator"]["period_gt"]
                and tuple(spec_data["root"]) == tuple(raw["oscillator"]["root"]),
                None, "wrong oscillator branch",
            )
            meter, _, _ = clock_census.measured(telemetry, spec_data["period_gt"])
            outcome["activity"] = dict(measured=meter)
        else:
            outcome = study(
                raw,
                activity=lambda e, wave: clock_census.cases(e, wave, telemetry, spec_data),
            )
        outcome["layout_sha256"] = clock_census.digest(layout)
        outcome["osc_sha256"] = clock_census.digest(spec)
        outcome["sensitivity"] = clock_census.scenario(
            outcome["activity"]["measured"], outcome["projected_calls_saved"],
        )
        payload = (json.dumps(outcome, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
        if replay:
            if result_file.read_bytes() != payload:
                raise ValueError("clock study replay differs")
        else:
            result_file.write_bytes(payload)
    except Exception as error:
        if not replay:
            import traceback

            failure = dict(status="ERROR", error=str(error), trace=traceback.format_exc())
            (folder / "failure.json").write_text(json.dumps(failure, indent=2), encoding="utf8")
        raise
    return outcome


def main(argv=None):
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("telemetry", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--adjacent", action="store_true")
    args = parser.parse_args(argv)
    result = execute(args.project, args.telemetry, args.folder, replay=args.replay,
                     adjacent=args.adjacent)
    subset = {k: v for k, v in result.items()
              if k not in ("original", "edits", "legs", "excluded")}
    subset["exclusion_reasons"] = dict(Counter(
        row["error"]["reason"] for row in result["excluded"]
    ))
    print(json.dumps(subset, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
