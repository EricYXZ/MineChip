"""Independent phase-only replay for the signed M2 cold experiments.

The published Java experiment read every comparator at each settled phase.
It did not read all 4-bit amplitudes on intervening GTs. These receipts are
deliberately distinct from a native voltage-monitor-1 trace. No world,
compiler, game launch, derived expected values or signed inputs are changed.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import replace
import hashlib
from pathlib import Path
import re

from tools.weave3_micro.meter import digest, require

from . import cold, lab_io as io, mem_workload as workload
from . import voltage_monitor as mon, voltage_q as vq, voltage_q_evidence as evidence


FORMAT = "minechip/voltage-phase-archive-1"
_CAPTURE = ("samples.csv", "states.csv", "test.txt", "timing.csv", "initial.csv", "status.json")


def _snapshot(source, destination):
    release = io.read(source / "result.json")["releases"]["B"]["name"]
    require(re.fullmatch(r"cold-B-[0-9]{3}", release), "unknown release identity")
    save = source / release
    evidence._snapshot(source, save, destination)
    evidence._copy(source / "result.json", destination / "campaign.json")
    for i in range(4):
        for k in _CAPTURE:
            evidence._copy(save / f"stage{i}" / k, destination / "cold" / f"stage{i}" / k)


def _csv(path, columns):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        require(reader.fieldnames == columns.split(","), "unrecognised phase columns")
        for row in reader:
            require(None not in row and None not in row.values(), "malformed signed phase")
            yield row


def _verified(root):
    record = io.read(root / "campaign.json")
    released = record["releases"]["B"]
    rows = io.read(root / "cold/result.json")
    attempts = released["attempts"]
    require(
        record["classification"] == "PASS"
        and all(record["gates"].values())
        and record["base"] == io.BASE
        and record["selection"] == digest(root / "selection.json")
        and released["result"] == rows
        and released["name"] == attempts[-1]["attempt"]
        and [a["status"] for a in attempts].count("CLOSED") == 1
        and attempts[-1]["status"] == "CLOSED"
        and attempts[-1]["receipt"] == digest(root / "cold/result.json"),
        "not the original accepted B cold chain",
    )
    require(
        len(rows["rounds"]) == 4 and len({r["take"] for r in rows["rounds"]}) == 4,
        "unrelated or incomplete launches",
    )
    for n, take in enumerate(rows["rounds"]):
        stage = root / "cold" / f"stage{n}"
        launch = io.read(stage / "launch.json")
        for k in _CAPTURE:
            require(
                digest(stage / k) == take["hashes"][k] == launch["raw_sha256"][k],
                f"changed phase evidence {n}/{k}",
            )
    return rows["rounds"]


def _probe_indices(board, header, folder):
    comparators, locks = cold._pins(board)
    physical = comparators + locks
    require(
        len(physical) == len(set(physical)) and io.sha(physical) == header["probes_sha256"],
        "changed physical probe sequence",
    )
    for n in range(4):
        with (folder / f"stage{n}" / "test.txt").open("r", encoding="utf-8-sig") as stream:
            probes = [
                tuple(map(int, line.split()[1:])) for line in stream if line.startswith("probe ")
            ]
        require(probes == physical, "signed script and extracted contacts disagree")
    return {p: i for i, p in enumerate(physical)}, len(comparators)


def _q(e, phase):
    return "".join(map(str, vq.raw_bits(e, phase.words))) + phase.held


def _projection(plan, levels, expected):
    got = plan.bits(levels)
    require(
        got == expected and tuple(levels) == plan.level_values(expected),
        "physical voltage Q differs from the independent word model",
    )
    return got


def _verify_clock(sample, observed, phase):
    require(
        sample == observed and sample == str(int(sample)) and phase == "PASS",
        "reordered or failed phase sample",
    )


def _signed_faults(e, plan, values, expected, stage, vector, tick):
    """Mutate copies of real values, never files. All failures are replayed."""
    results = []

    def reject(case, fn, **details):
        try:
            fn()
        except ValueError as exc:
            results.append(dict(case=case, reason=io.public(exc), **details))
        else:
            raise ValueError(f"accepted altered physical evidence: {case}")

    require(plan.bits(values) == expected, "fault source must be unmodified")
    powered = tuple(15 if v else 0 for v in values)
    reject(
        "powered",
        lambda: _projection(plan, powered, expected),
        modified=sum(a != b for a, b in zip(values, powered, strict=True)),
    )
    j = next(i for i, x in enumerate(values) if 0 < x < 15)
    changed = list(values)
    changed[j] = values[j] + 1 if values[j] != 14 else 13
    reject(
        "nonzero_to_nonzero",
        lambda: _projection(plan, changed, expected),
        contact=j,
        prior=values[j],
        replacement=changed[j],
    )
    swapped = list(plan.contacts)
    original = swapped[j]
    swapped[j] = replace(original, slots=original.slots[::-1])
    reject("swapped_slot_weight", lambda: replace(plan, contacts=tuple(swapped)).bind(e), contact=j)
    repeated = list(plan.contacts)
    repeated[j] = replace(original, xyz=plan.contacts[(j + 1) % len(repeated)].xyz)
    reject("shared_physical_adc", lambda: replace(plan, contacts=tuple(repeated)), contact=j)
    crossed = list(plan.contacts)
    k = next(i for i, c in enumerate(crossed) if c.kind == "A" and values[i] != values[j])
    crossed[j], crossed[k] = (
        replace(crossed[j], xyz=crossed[k].xyz),
        replace(crossed[k], xyz=crossed[j].xyz),
    )
    reject("crossed_ring", lambda: replace(plan, contacts=tuple(crossed)).bind(e), contacts=[j, k])
    reject(
        "stale_sample_gt",
        lambda: _verify_clock(str(tick + 1), str(tick), "PASS"),
        prior=tick,
        replacement=tick + 1,
    )
    return dict(
        stage=stage,
        vector=vector,
        tick=tick,
        source_levels="".join(mon.HEX[x] for x in values),
        source_q=expected,
        rejected=results,
    )


def _phases(folder, stage, rows, expected, plan, e, indices, comparator_count, saves, path, replay):
    root = folder / f"stage{stage}"
    (initial,) = _csv(
        root / "initial.csv",
        "tick,inputs,clock,observed,observed_q,settled_gt,quiet_gt,pending_ticks,status",
    )
    first = last = int(initial["tick"])
    require(
        initial["status"] == "PASS"
        and initial["observed"] == expected[0].held
        and initial["inputs"] == expected[0].drive
        and initial["pending_ticks"] == "0"
        and initial["observed_q"] == "",
        "unmatched pre-drive image",
    )
    samples = _csv(root / "samples.csv", "tick,inputs,expected,observed,cell_power_hex,status")
    states = _csv(
        root / "states.csv", "vector,tick,inputs,clock,expected_q,observed_q,status,q_checked"
    )
    timing = _csv(
        root / "timing.csv",
        "vector,start_tick,sample_tick,elapsed_gt,quiet_gt,pending_ticks,changes,status",
    )
    points = [indices[c.xyz] for c in plan.contacts]
    chains = []
    for key in sorted(e.cells):
        cell = e.cells[key]
        chain = sorted(indices[p] for p in cell.loop if e.eq[p][0] == "compare")
        require(
            chain and all(p < comparator_count for p in chain), "ring has no comparator history"
        )
        chains.append(chain)
    prior = None
    controls = None
    counts = Counter()
    observed = [set() for _ in points]
    res = hashlib.sha256()

    def emit(line, out):
        raw = (line + "\n").encode("ascii")
        if replay:
            require(out.readline() == raw, "changed independently projected phase trace")
        else:
            out.write(raw)
        res.update(raw)

    with path.open("rb" if replay else "xb") as out:
        emit("vector,start_gt,sample_gt,physical_levels,observed_q", out)
        for i, (phase, t, s, q) in enumerate(zip(expected, timing, samples, states, strict=True)):
            tick = int(t["sample_tick"])
            _verify_clock(s["tick"], t["sample_tick"], s["status"])
            require(
                t["status"] == q["status"] == "PASS"
                and str(i) == t["vector"] == q["vector"]
                and t["start_tick"] == str(last + 1)
                and tick == last + 1 + int(t["elapsed_gt"])
                and tick > last
                and t["pending_ticks"] == "0"
                and q["tick"] == s["tick"]
                and q["inputs"] == s["inputs"] == phase.drive
                and q["q_checked"] == "false"
                and q["observed_q"] == q["expected_q"] == ""
                and s["observed"] == s["expected"] == phase.held,
                "phase or lamp mismatch",
            )
            raw = s["cell_power_hex"]
            require(
                len(raw) == len(indices) and re.fullmatch("[0-9a-f]+", raw),
                "missing comparator or receiver evidence",
            )
            values = tuple(int(raw[j], 16) for j in points)
            for channel, chain in enumerate(chains):
                require(
                    all(raw[j] == mon.HEX[values[channel]] for j in chain),
                    "physical retention loop not settled",
                )
            decoded = _projection(plan, values, _q(e, phase))
            if i == 0 and stage:
                require(
                    list(values[: plan.analog]) == saves[stage - 1]["samples"],
                    "initial sample changed across cold restart",
                )
            if controls is None and any(0 < x < 15 for x in values):
                controls = _signed_faults(e, plan, values, decoded, stage, i, tick)
            for j, v in enumerate(values):
                observed[j].add(v)
                if prior and prior[j] != v:
                    counts[plan.contacts[j].kind] += 1
                    if prior[j] and v:
                        counts["nonzero_to_nonzero"] += 1
            emit(f"{i},{last + 1},{tick},{''.join(mon.HEX[x] for x in values)},{decoded}", out)
            prior = values
            last = tick
        if replay:
            require(not out.read(1), "trailing derived phase records")
    take = rows[stage]
    require(
        take["phases"] == len(expected)
        and take["comparator_checks"] == comparator_count * len(expected)
        and last == io.read(root / "status.json")["tick"]
        and controls is not None
        and list(prior[: plan.analog]) == saves[stage]["samples"],
        "incomplete phase or final save",
    )
    return dict(
        stage=stage,
        source_samples_sha256=digest(root / "samples.csv"),
        derived_sha256=res.hexdigest(),
        sampled_phases=len(expected),
        elapsed_gt=last - first,
        intervening_gt_without_levels=last - first - len(expected),
        physical_q_observations=plan.analog * len(expected),
        logical_q_bits=plan.width * len(expected),
        per_site_coverage=["".join(mon.HEX[x] for x in sorted(levels)) for levels in observed],
        changes_between_samples=dict(counts),
    ), controls


def run(folder, *, source=None, replay=False):
    folder = Path(folder)
    root = folder / "inputs"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        if not replay:
            _snapshot(Path(source), root)
        io.freeze(
            folder / "header.json", dict(format=FORMAT, files=evidence._inventory(root)), replay
        )
        rows = _verified(root)
        board, e = evidence._recover(root)
        sites = vq.extract(e)
        plan = mon.Plan.array(e)
        plan_path = folder / "contacts.txt"
        if not replay:
            with plan_path.open("xb") as f:
                f.write(plan.text.encode("ascii"))
        require(
            mon.Plan.parse(plan_path.read_bytes().decode("ascii")).bind(e) == plan,
            "unsigned voltage monitor contact mapping",
        )
        header = io.read(root / "cold/header.json")
        group = header["board"]["group"]
        stages = workload.cold(e.width, e.reads, joint=group == workload.JOINT_GROUP)
        require(
            header["vectors_sha256"]
            == io.sha([[p.pins for p in stage] for stage in stages])
            == io.read(root / "selection.json")["cold_sha256"],
            "different signed phase sequence",
        )
        indices, count = _probe_indices(board, header, root / "cold")
        saves = evidence._cold(root / "cold", board, e, sites)
        io.freeze(folder / "anvil.json", saves, replay)
        stages_report = []
        faults = []
        union = [set() for _ in plan.contacts]
        for n, expected in enumerate(stages):
            result, cases = _phases(
                root / "cold",
                n,
                rows,
                expected,
                plan,
                e,
                indices,
                count,
                saves,
                folder / f"stage{n}.csv",
                replay,
            )
            stages_report.append(result)
            faults.append(cases)
            for values, observed in zip(union, result["per_site_coverage"], strict=True):
                values.update(observed)
        io.freeze(folder / "negative.json", faults, replay)
        coverage = Counter(len(s) for s in union[: plan.analog])
        result = dict(
            format=FORMAT,
            status="PASS",
            admission="DEFER",
            scored=False,
            scope="signed settled phases and four save images only",
            every_gt=False,
            contact_sha256=plan.sha256,
            geometry_sha256=e.digest,
            rows=e.depth,
            width=e.width,
            reads=e.reads,
            analog=plan.analog,
            binary=plan.binary,
            logical_width=plan.width,
            stage_reports=stages_report,
            negative_cases=sum(len(r["rejected"]) for r in faults),
            across_stages_level_count=dict(coverage),
            totals={
                k: sum(row[k] for row in stages_report)
                for k in (
                    "sampled_phases",
                    "elapsed_gt",
                    "intervening_gt_without_levels",
                    "physical_q_observations",
                    "logical_q_bits",
                )
            },
            hashes={k: digest(folder / k) for k in ("header.json", "anvil.json", "negative.json")},
        )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(
                    error=type(exc).__name__,
                    message=io.public(exc),
                    files=evidence._inventory(folder),
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    if (args.action == "run") != (args.source is not None):
        parser.error("only a new snapshot takes --source")
    result = run(args.folder, source=args.source, replay=args.action == "replay")
    print(result["status"], result["scope"], result["totals"])


if __name__ == "__main__":
    main()
