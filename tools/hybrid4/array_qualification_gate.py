"""Immutable release gate for the matched direct arrays.

Prepare only with a paired independent proof and valid new blind
observations. Each cold command is one four-process attempt on one side.
Only a host-invalid but electrically clean chain can be attempted again.
Measure once after both closures. Replay uses no world or Java process.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import array_qualification as review, array_qualification_cold as cold
from . import array_qualification_file as native, array_qualification_meter as timing
from . import array_qualification_observe as central, byte_lab_vectors as byte
from . import byte_rf_observe as storage, lab_io as io

FORMAT = "minechip/array-qualification-gate-1"
COLD_LIMIT = 4


def verify_proof(folder, pair, *, deep=False):
    proof = io.read(folder / "result.json")
    inventory = storage._files(folder)
    inventory.pop("result.json")
    require(
        proof["status"] == "PROVED"
        and proof["lvs"] == "PASS"
        and not proof["scored"]
        and proof["files_sha256"] == io.sha(inventory)
        and proof["width"] == pair[0].width
        and proof["depth"] == pair[0].depth,
        "incomplete or altered independent endpoint certificate",
    )
    for board in pair:
        side = proof["sides"][board.side]
        require(
            side["status"] == "PROVED"
            and side["lvs"] == "PASS"
            and side["free_state_bits"] == proof["free_state_bits"] == board.depth * board.width
            and side["layout_sha256"] == io.sha(sorted(board.blocks.items()))
            and side["fixture_sha256"] == io.sha(io.identity(board.fixture))
            and side["negative"]["status"] == "COUNTEREXAMPLE"
            and side["contact_sha256"] == digest(folder / board.side / "bindings.json"),
            "proof omits a free Q, an internal mask, or the real installation",
        )
    if deep:
        from . import array_obligations

        require(
            array_obligations.replay(folder, expected_sha256=proof["files_sha256"]) == proof,
            "independent proof replay mismatch",
        )
    return proof


def _accepted(path, board, params):
    signed = io.read(path / "result.json")
    trial = signed["take"]
    _, phases, current, _, air, cfg = params
    raw = path / "raw"
    placement, script = io.source(current, board.comparators + board.locks, air, observe=True)
    require(
        signed["status"] == trial["status"] == "PASS"
        and trial["clean"]
        and signed["scored"] is False
        and trial["hashes"] == io.hashes(raw)
        and trial["physical"]["status"] == "OBSERVED"
        and not trial["all_extra_edge_pairs"]
        and not trial["all_outside_capture_edges"]
        and trial["physical"]["phases"] == len(phases)
        and trial["physical"]["frames"] == trial["ticks"] + 1
        and trial["physical"]["width"] == board.width * board.depth
        and current.late == board.fixture.late
        and current.blocks == board.fixture.blocks
        and io.read(raw / "lab.json") == cfg
        and (raw / "placement.txt").read_text(encoding="ascii") == placement
        and (raw / "test.txt").read_text(encoding="ascii") == script,
        "physical test diverges from the original blind hardware observation",
    )
    if board.side == "A":
        cone = trial["physical"]["read_cone"]
        require(
            not cone["extra"] and not cone["off_time"] and not cone["first"],
            "unresolved binary address hazard",
        )
    else:
        require(
            trial["physical"]["voltage_endpoints"] == len(board.electrodes)
            and signed["startup_sha256"] == digest(path / "startup.json"),
            "unobserved retained amplitude or reference",
        )
    return dict(
        take=trial["take"],
        end_utc=trial["end_utc"],
        receipt_sha256=digest(path / "result.json"),
        fixture_sha256=io.sha(io.identity(board.fixture)),
        observations=len(phases),
    )


def _load(folder, *, preparing=False, deep=False):
    frozen = folder / "source"
    screen = frozen / "review"
    receipt = io.read(screen / "result.json")
    kind = receipt["kind"]
    require(
        receipt["format"] == review.FORMAT
        and kind in ("byte", "file")
        and receipt["inputs_sha256"] == digest(screen / "inputs.json")
        and io.read(screen / "inputs.json")["files"] == storage._files(screen / "inputs"),
        "changed historical controls or qualification screen",
    )
    if deep:
        review.run(screen, replay=True)
    (a, b), _, view = review.setup(screen / "inputs", kind)
    observed_a = screen / "inputs/retimed/observation"
    if kind == "byte":
        center = frozen / "center"
        require(
            receipt["status"] == "REDESIGN"
            and receipt["verdict"]["electrical_veto"]
            and digest(center / "previous.json") == digest(screen / "result.json"),
            "cannot retry the rejected pre-folded array",
        )
        b, _, header = central.setup(center)
        observed_b = center / "observation"
        io.freeze(observed_b / "header.json", header, True)
        if deep:
            from . import array_qualification_candidate as candidate

            candidate.run(center, replay=True)
            central.run(center, replay=True)
        stages, phases = byte.cold(), byte.timed()
        byte.inventory(stages, phases)
    else:
        require(
            receipt["verdict"]["allow_later_qualification"]
            and receipt["status"] == "DEFER"
            and receipt["complete_hardware_workload"]
            and not (frozen / "center").exists(),
            "native pairing is vetoed or has only a partial exposure",
        )
        observed_b = screen / "inputs/voltage/B"
        stages, phases = native.programs(a[0].spec)
    pair = a[0], b[0]
    require([p.pins for p in a[1]] == [p.pins for p in b[1]], "unequal blind observations")
    prior = {"A": _accepted(observed_a, pair[0], a), "B": _accepted(observed_b, pair[1], b)}
    require(prior["A"]["take"] != prior["B"]["take"], "reused comparison launch")
    proof = verify_proof(frozen / "proof", pair, deep=deep)
    timed, _ = timing.prepare(pair, phases)
    header = dict(
        format=FORMAT,
        kind=kind,
        base=io.BASE,
        game="Java 26.4",
        scored=False,
        selected_utc=(
            datetime.now(timezone.utc).isoformat()
            if preparing
            else io.read(folder / "selection.json")["selected_utc"]
        ),
        exposure=prior,
        screen_sha256=digest(screen / "result.json"),
        proof_sha256=digest(frozen / "proof/result.json"),
        proof_files_sha256=proof["files_sha256"],
        free_state_bits=proof["free_state_bits"],
        checked_bits=proof["checked_bits"],
        cold_attempts=COLD_LIMIT,
        trial_groups_per_order=timing.MAX_GROUPS_PER_ORDER,
        cold_stages=[len(s) for s in stages],
        timing_sha256=io.sha(timed),
        timed_phases=len(phases),
        warmup=timed["warmup"],
        sentinel=1,
        measured_transactions=timed["cycles"] // 2,
        half_gt=pair[0].fixture.period_gt,
        timed_probes=[len(b.probes) for b in pair],
        cold_probes=[len(b.comparators) + len(b.locks) for b in pair],
        physical_q=[len(b.q) for b in pair],
        cold_vectors_sha256=io.sha([[p.pins for p in s] for s in stages]),
    )
    selected = datetime.fromisoformat(header["selected_utc"])
    require(
        selected.tzinfo is not None
        and all(datetime.fromisoformat(row["end_utc"]) < selected for row in prior.values()),
        "qualification predates the blind observations",
    )
    io.freeze(folder / "selection.json", header, not preparing)
    return pair, view, stages, phases, header


def prepare(folder, review_folder, proof, center=None, *, deep=False):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    try:
        for label, source in (("review", review_folder), ("proof", proof), ("center", center)):
            if source is not None:
                storage._copy(Path(source), folder / "source" / label)
        return _load(folder, preparing=True, deep=deep)[-1]
    except Exception as exc:
        io.freeze(
            folder / "preparation-failed.json",
            dict(kind=type(exc).__name__, reason=io.public(exc), scored=False),
            False,
        )
        raise


def _history(folder, plan, *, replay):
    pair, view, stages, _, header = plan
    seal = digest(folder / "selection.json")
    history = {"A": [], "B": []}
    chronology = []
    takes = {row["take"] for row in header["exposure"].values()}
    recognized = set()
    for board in pair:
        entries = history[board.side]
        for i, path in enumerate(sorted(folder.glob(f"cold-{board.side}-*")), 1):
            require(
                i <= COLD_LIMIT
                and not path.is_symlink()
                and path.is_dir()
                and path.name == f"cold-{board.side}-{i:03d}"
                and (not entries or entries[-1]["status"] == "INVALID"),
                "missing cold attempt or new exposure after an electrical outcome",
            )
            recognized.add(path.name)
            io.freeze(path / "header.json", cold.header(board, stages, seal), True)
            failed, result = path / "failed.json", path / "result.json"
            require(failed.exists() != result.exists(), "ambiguous or unclosed cold attempt")
            if failed.exists():
                report = io.read(failed)
                runs = report["completed"]
                broken = path / f"stage{report['stage']}"
                require(
                    report["status"] == "FAILED"
                    and len(runs) == report["stage"] < 4
                    and report["captured"] == (io.hashes(broken) if broken.is_dir() else {}),
                    "changed partial cold chain",
                )
                receipt = digest(failed)
            else:
                report = (
                    cold.run(path, board, view, stages, seal, replay=True)
                    if replay
                    else io.read(result)
                )
                runs = report["rounds"]
                status = report["status"]
                require(
                    status in {"CLOSED", "REJECT", "INVALID"}
                    and report["header_sha256"] == digest(path / "header.json")
                    and report["side"] == board.side
                    and 1 <= len(runs) <= 4
                    and report["loads"] == len(runs) - 1
                    and all(r["status"] == "PASS" for r in runs[:-1])
                    and (
                        (status == "CLOSED" and len(runs) == 4 and runs[-1]["status"] == "PASS")
                        or status == runs[-1]["status"] != "PASS"
                    ),
                    "partial release or changed electrical verdict",
                )
                receipt = digest(result)
            require(report["selection_sha256"] == seal, "different physical selection")
            for n, row in enumerate(runs):
                require(
                    row["take"] not in takes
                    and row["stage"] == n
                    and row["reload"] is bool(n)
                    and row["hashes"] == io.hashes(path / f"stage{n}")
                    and row["commands_placed"] == (0 if n else len(board.blocks))
                    and (not n or row["initial_image_sha256"] == runs[n - 1]["final_image_sha256"]),
                    "changed save, repeated JVM or nonzero installation on reload",
                )
                if row["status"] != "REJECT":
                    require(
                        row["physical"]["status"] == "OBSERVED"
                        and row["zero_extra_lamp_edges"]
                        and row["clean"] == (row["status"] == "PASS"),
                        "electrical failure cannot be classified as host noise",
                    )
                takes.add(row["take"])
                chronology.append(
                    (
                        datetime.fromisoformat(row["start_utc"]),
                        datetime.fromisoformat(row["end_utc"]),
                    )
                )
            entries.append(
                dict(
                    id=path.name,
                    status=report["status"],
                    receipt=receipt,
                    launches=len(runs),
                    closed_loads=max(0, len(runs) - 1),
                )
            )
    require({p.name for p in folder.glob("cold-*")} == recognized, "unreported cold attempt")
    last = datetime.fromisoformat(header["selected_utc"])
    for start, end in sorted(chronology):
        require(last < start < end, "overlapping or reordered launch receipts")
        last = end
    return history, last


def verdict(history):
    require(set(history) == {"A", "B"}, "missing control or proposal")
    last = [rows[-1]["status"] if rows else "PENDING" for rows in history.values()]
    if "REJECT" in last:
        return "REJECT"
    if "FAILED" in last:
        return "FAILED"
    return "READY" if last == ["CLOSED", "CLOSED"] else "DEFER"


def attempt(folder, side):
    folder = Path(folder)
    require(
        side in ("A", "B")
        and not (folder / "timing").exists()
        and not (folder / "result.json").exists(),
        "cannot alter completed measurements",
    )
    plan = _load(folder)
    history, _ = _history(folder, plan, replay=False)
    pair, view, stages, _, _ = plan
    prior = history[side]
    require(
        verdict(history) == "DEFER"
        and len(prior) < COLD_LIMIT
        and (not prior or prior[-1]["status"] == "INVALID"),
        "ranked, rejected, failed or exhausted cold chain",
    )
    return cold.run(
        folder / f"cold-{side}-{len(prior) + 1:03d}",
        pair["AB".index(side)],
        view,
        stages,
        digest(folder / "selection.json"),
    )


def audit(folder, *, measure=False, deep=False):
    folder = Path(folder)
    plan = _load(folder, deep=deep)
    # Recompute every successful release from raw probes, including retained
    # state, before permitting the first timed JVM. A receipt alone is not a cut.
    history, latest = _history(folder, plan, replay=True)
    state = verdict(history)
    digest_selection = digest(folder / "selection.json")
    result = dict(
        format=FORMAT,
        selection_sha256=digest_selection,
        status=state,
        game="Java 26.4",
        base=io.BASE,
        scored=False,
        admission="DEFER",
        releases=history,
    )
    if measure or (folder / "timing").exists():
        require(state == "READY", "two independent three-reload closures are mandatory")
        if measure:
            require(not (folder / "result.json").exists(), "already sealed qualification")
        pair, _, _, phases, _ = plan
        comparison = timing.run(
            folder / "timing", pair, phases, digest_selection, history, latest, replay=not measure
        )
        result.update(
            status=comparison["status"],
            scored=comparison["scored"],
            timing=comparison,
            timing_sha256=digest(folder / "timing/result.json"),
        )
        return io.freeze(folder / "result.json", result, not measure)
    require(not (folder / "result.json").exists(), "missing crossover from a sealed qualification")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="action", required=True)
    prep = cmds.add_parser("prepare")
    prep.add_argument("folder", type=Path)
    prep.add_argument("review", type=Path)
    prep.add_argument("proof", type=Path)
    prep.add_argument("--center", type=Path)
    prep.add_argument("--deep", action="store_true")
    one = cmds.add_parser("cold")
    one.add_argument("folder", type=Path)
    one.add_argument("side", choices=["A", "B"])
    cmds.add_parser("measure").add_argument("folder", type=Path)
    replay = cmds.add_parser("replay")
    replay.add_argument("folder", type=Path)
    replay.add_argument("--deep", action="store_true")
    args = parser.parse_args()
    if args.action == "prepare":
        data = prepare(args.folder, args.review, args.proof, args.center, deep=args.deep)
        print(
            data["kind"], data["cold_stages"], data["measured_transactions"], data["timed_probes"]
        )
    elif args.action == "cold":
        print(attempt(args.folder, args.side)["status"], flush=True)
    else:
        result = audit(
            args.folder, measure=args.action == "measure", deep=getattr(args, "deep", False)
        )
        print(result["status"], result.get("timing", {}).get("metrics"), flush=True)


if __name__ == "__main__":
    main()
