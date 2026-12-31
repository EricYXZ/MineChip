"""Non-scoring reference-last commissioning of the frozen direct-read array.

A cold install has two phases. Fit every sensing comparator before inserting
its physical reference and the existing write gates. This is the only change
to the signed material. The original blind workload and measurement protocol
remain independently replayable through byte_lab_observe.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from rededa.export import anvil
from tools.weave3_micro.meter import _csv, digest, require

from . import byte_lab_cold as chain, byte_lab_observe as direct, byte_lab_trace as trace
from . import lab_io as io

FORMAT = "minechip/byte-observation-2"
INSTALL = "minechip/reference-last-1"


def _references(board):
    """Find the real containers and bind the unique comparator behind each scale."""
    refs = {}
    for p, raw in board.blocks.items():
        kind, props = anvil._parse(raw)
        if kind in ("composter", "redstone_block"):
            refs[p] = int(props["level"]) if kind == "composter" else 15
    expected = Counter({1: 1, 2: 3, 4: 3, 8: 3, 15: 1})
    lanes = board.width // 4
    require(
        board.side == "B"
        and lanes
        and board.width == 4 * lanes
        and Counter(refs.values()) == Counter({k: n * lanes for k, n in expected.items()}),
        "missing or changed physical DAC/ADC references",
    )
    extracted = {p: arg for p, (k, _, arg, _) in board.union.items() if k == "constant" and arg}
    require(extracted == refs, "source level differs from electrical extraction")
    readers = {}
    for p, (k, parents, _, _) in board.union.items():
        if k in ("compare", "subtract") and parents and parents[0] in refs:
            q = parents[0]
            require(q not in readers and p in board.comparators, "ambiguous reference reader")
            readers[q] = p
    require(readers.keys() == refs.keys(), "physical reference has no direct comparator")
    return [(p, refs[p], readers[p]) for p in sorted(refs)]


def _commands(placement):
    """Accept exactly one assembly barrier and one write per coordinate."""
    parts = placement.splitlines()
    require(parts.count("# @settle") == 1, "missing or repeated assembly barrier")
    out = {}
    late = False
    for line in parts:
        if line == "# @settle":
            late = True
            continue
        op, x, y, z, raw = line.split()
        p = int(x), int(y), int(z)
        require(
            op == "setblock" and p not in out and raw.startswith("minecraft:"),
            "foreign action or repeated installation",
        )
        out[p] = (raw.removeprefix("minecraft:"), late)
    return out


def arm(board, base, air):
    """Move sources to the second batch without changing a single block or drive."""
    rows = _references(board)
    refs = {p for p, _, _ in rows}
    before = set(base.late)
    require(
        before == set(board.arm)
        and len(before) == len(board.q)
        and not before & refs
        and all(q not in before for _, _, q in rows),
        "changed startup isolation or already armed board",
    )
    staged = replace(base, late=sorted(before | refs))
    probes = board.comparators + board.locks
    p1, test1 = io.source(base, probes, air, observe=True)
    p2, test2 = io.source(staged, probes, air, observe=True)
    first, second = _commands(p1), _commands(p2)
    require(
        test1 == test2
        and first == {p: (raw, p in before) for p, raw in board.blocks.items()}
        and second == {p: (raw, p in before | refs) for p, raw in board.blocks.items()},
        "commissioning changed a drive, block, or unrelated installation phase",
    )
    spec = dict(
        format=INSTALL,
        former_late=sorted(before),
        references=rows,
        first_batch=len(board.blocks) - len(staged.late),
        second_batch=len(staged.late),
        original_install_sha256=sha256(p1.encode("ascii")).hexdigest(),
        revised_install_sha256=sha256(p2.encode("ascii")).hexdigest(),
        observed_script_sha256=sha256(test2.encode("ascii")).hexdigest(),
    )
    return staged, test2, spec


def startup(path, board, phase, protocol):
    """An extra diagnostic, never a replacement for the GT or full-image audit."""
    (initial,) = _csv(path / "initial.csv")
    first = next(_csv(path / "samples.csv"))
    raw = first["cell_power_hex"]
    require(
        not first["expected"]
        and first["inputs"] == initial["inputs"] == phase.drive
        and len(raw) == len(board.comparators) + len(board.locks),
        "missing blind full-array startup sample",
    )
    values = {p: int(x, 16) for p, x in zip(board.comparators + board.locks, raw, strict=True)}
    expected = board.values(phase)
    readers = [
        [p, magnitude, q, expected[q], values[q]] for p, magnitude, q in protocol["references"]
    ]
    wrong = [[p, expected[p], values[p]] for p in board.comparators if expected[p] != values[p]]
    q = [values[p] for _, p in sorted(board.q.items())]
    return dict(
        start_tick=int(initial["tick"]),
        initial_lamps=initial["observed"],
        first_lamps=first["observed"],
        desired_lamps=phase.lamps,
        first_tick=int(first["tick"]),
        pending=int(initial["pending_ticks"]),
        initial_quiet_gt=int(initial["quiet_gt"]),
        observed_reference_readers=readers,
        nonzero_q=sum(bool(x) for x in q),
        sampled_q=q,
        comparator_mismatches=wrong,
        full_sample_sha256=io.sha(raw),
    )


def _setup(folder, source, replay):
    contract = folder / "contract"
    if not replay:
        contract.mkdir()
    board, phases, base, bounds, air, config, old = direct._setup(contract, "B", source, replay)
    require(board.side == "B", "a binary board has no analog-reference commissioning")
    current, script, protocol = arm(board, base, air)
    require(old == script and config == trace.settings(board), "changed v1 blind contract")
    header = dict(
        format=FORMAT,
        installation=protocol,
        side="B",
        scored=False,
        admission="DEFER",
        original_contract_sha256=digest(contract / "header.json"),
        original_board_sha256=digest(contract / "board-B.json"),
        workload_sha256=io.sha([p.pins for p in phases]),
        phases=len(phases),
        probes_sha256=io.sha(board.comparators + board.locks),
        base=io.BASE,
        game="Java 26.4",
        config=config,
    )
    io.freeze(folder / "header.json", header, replay)
    return board, phases, current, bounds, air, config, script, protocol


def _phases(path, board, phases):
    """Locate a stable fault on either side of the retained Q and the ADC.

    This diagnostic uses only real comparator probes. A solid is reported
    only when every contributing diode is directly sampled. No missing
    diode is predicted from the same diagram being tested.
    """
    probes = board.comparators + board.locks
    measured = set(probes)
    channels = {}
    for key, p in board.electrodes.items():
        parents = trace._expanded(board.union, p)
        if set(parents) <= measured:
            channels[key] = (p, parents)
    for j in range(board.width // 4):
        p = board.raw.probes["packed", "d", j]
        require(p in measured, "unobserved packed source")
        channels[j, "packed"] = p, (p,)
    require(
        sum(k[1] == "bus" for k in channels) == board.width // 4,
        "unobserved bus at the ADC boundary",
    )
    counts, first, last = Counter(), {}, {}
    classification = Counter()
    rows = []
    for i, (sample, phase) in enumerate(zip(_csv(path / "samples.csv"), phases, strict=True)):
        require(
            not sample["expected"]
            and sample["inputs"] == phase.drive
            and len(sample["observed"]) == board.width,
            "sample is not the frozen blind drive",
        )
        observed = {p: int(c, 16) for p, c in zip(probes, sample["cell_power_hex"], strict=True)}
        expected = board.values(phase)
        faults = Counter()

        def mismatch(role, p, wanted, actual):
            if wanted != actual:
                faults[role] += 1
                counts[role] += 1
                first.setdefault(
                    role,
                    dict(
                        phase=i, tick=int(sample["tick"]), point=p, expected=wanted, observed=actual
                    ),
                )
                last[role] = i

        for (r, j), p in board.q.items():
            mismatch("sample_q", p, phase.words[r] >> (4 * j) & 15, observed[p])
        for key, (p, parents) in channels.items():
            mismatch(key[1], p, expected[p], max(observed[q] for q in parents))
        for p, bit, actual in zip(board.outputs, phase.lamps, sample["observed"], strict=True):
            mismatch("lamp", p, int(bit), int(actual))
        for p in board.comparators:
            mismatch("all_comparators", p, expected[p], observed[p])
        if faults["sample_q"]:
            classification["wrong_stored_state"] += 1
        elif faults["bus"]:
            classification["correct_q_wrong_adc_input"] += 1
        elif faults["lamp"]:
            classification["correct_q_and_bus_wrong_lamps"] += 1
        elif faults:
            classification["internal_only"] += 1
        else:
            classification["matched"] += 1
        rows.append(dict(phase=i, tick=int(sample["tick"]), faults=dict(faults)))
    return dict(
        phases=len(rows),
        counts=dict(counts),
        first=first,
        last=last,
        correct_from_phase=1 + max(last.values(), default=-1),
        distribution=dict(classification),
        per_phase_sha256=io.sha(rows),
    )


def diagnose(original):
    """Read the v1 startup from a separate immutable trial. No world is required."""
    path = Path(original)
    board, phases, *_ = direct._setup(path, "B", None, True)
    raw = path / "raw"
    launch = io.read(raw / "launch.json")
    require(
        all(
            digest(raw / name) == launch["raw_sha256"][name]
            for name in ("initial.csv", "samples.csv")
        ),
        "altered startup records",
    )
    report = startup(raw, board, phases[0], dict(references=_references(board)))
    report["diagnostic"] = _phases(raw, board, phases)
    return report


def run(folder, source=None, *, replay=False):
    """Use exactly one new capture. A rejected launch cannot be reused for scoring."""
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    raw = folder / "raw"
    result = folder / "result.json"
    failed = folder / "failed.json"
    failure = None
    if replay:
        require(failed.is_file() != result.is_file(), "missing or ambiguous outcome")
        if failed.exists():
            failure = io.read(failed)
            require(
                failure["original"] == (io.hashes(raw) if raw.is_dir() else {}),
                "changed failed capture",
            )
            if not (folder / "header.json").is_file():
                return dict(
                    status="FAILED", side="B", scored=False, admission="DEFER", failure=failure
                )
    tracker = None
    try:
        board, phases, current, bounds, air, config, script, protocol = _setup(
            folder, source, replay
        )
        if not replay:
            io.capture(raw, current, "byte_B_0", script, config, bounds=bounds)
        if failure and (
            not (raw / "launch.json").is_file()
            or io.read(raw / "launch.json").get("launch_error") is not None
        ):
            return dict(status="FAILED", side="B", scored=False, admission="DEFER", failure=failure)
        record = startup(raw, board, phases[0], protocol)
        io.freeze(folder / "startup.json", record, replay)
        tracker = trace.Tracker(raw, board, phases)
        take = chain._verify(raw, board, current, phases, 0, bounds, air, config, None, tracker)
        require(
            not record["nonzero_q"]
            and not record["comparator_mismatches"]
            and record["initial_lamps"] == record["first_lamps"] == record["desired_lamps"],
            "invalid first sample after reference insertion",
        )
        require(
            not failure and {p.name for p in folder.iterdir() if p.is_dir()} == {"raw", "contract"},
            "undeclared retry or changed failure",
        )
        return io.freeze(
            result,
            dict(
                format=FORMAT,
                side="B",
                status=take["status"],
                scored=False,
                admission="DEFER",
                header_sha256=digest(folder / "header.json"),
                startup_sha256=digest(folder / "startup.json"),
                take=take,
            ),
            replay,
        )
    except Exception as exc:
        progress = tracker.summary() if tracker else None
        if failure is not None:
            require(
                failure["kind"] == type(exc).__name__
                and failure["reason"] == io.public(exc)
                and io.sha(failure["progress"]) == io.sha(progress),
                "failed observation no longer reproduces",
            )
            return dict(status="FAILED", side="B", scored=False, admission="DEFER", failure=failure)
        if not replay:
            io.freeze(
                failed,
                dict(
                    kind=type(exc).__name__,
                    reason=io.public(exc),
                    original=io.hashes(raw) if raw.is_dir() else {},
                    progress=progress,
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("run")
    start.add_argument("folder", type=Path)
    start.add_argument("source", type=Path)
    for name in ("replay", "diagnose-v1"):
        actions.add_parser(name).add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "diagnose-v1":
        r = diagnose(args.folder)
        print(
            "initial",
            r["initial_lamps"],
            "nonzero Q",
            r["nonzero_q"],
            "wrong comparators",
            len(r["comparator_mismatches"]),
            "first",
            r["comparator_mismatches"][:8],
            "reference mismatches",
            [row for row in r["observed_reference_readers"] if row[-1] != row[-2]][:8],
        )
        print("settled phases", r["diagnostic"])
        return
    r = run(args.folder, getattr(args, "source", None), replay=args.action == "replay")
    print(
        r["side"],
        r["status"],
        r.get("failure", {}).get("reason", ""),
        r.get("take", {}).get("physical", {}),
        flush=True,
    )


if __name__ == "__main__":
    main()
