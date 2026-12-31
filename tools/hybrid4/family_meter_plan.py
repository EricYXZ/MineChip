"""Build matched manual or autonomous workloads from two fully qualified releases."""

from __future__ import annotations

from dataclasses import dataclass
import csv
import json
from math import ceil
from pathlib import Path
from types import SimpleNamespace

from minechip import verify as verification
from rededa import patterns
from rededa.verify import evidence_audit
from tools.weave3_micro.meter import digest, require

from . import chip_lab_board as boards, lab_io as io

DEFAULT_TARGET = 65_536
DEFAULT_WARMUP = 8_192
VECTOR_LIMIT = 10_000_000


def _save_deck(path, value):
    """Generated deck bytes are hashed on both Windows and offline replay hosts."""
    with path.open("xb") as stream:
        stream.write(
            (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf8")
        )


@dataclass
class Plan:
    board: Path
    deck: Path
    identity: dict
    settings: dict
    initial: tuple
    cases: tuple = ()
    prediction: object = None
    oscillator: dict | None = None

    def receipt(self):
        return dict(
            logical=self.identity, settings=self.settings, deck_sha256=boards.inventory(self.deck)
        )


def budgets(target, warmup):
    require(
        type(target) is int
        and 16_384 <= target <= 500_000
        and type(warmup) is int
        and 2_048 <= warmup <= target,
        "insufficient or excessive family exposure",
    )


def _startup(board, layout):
    idle = io.read(board / "audit.json")["idle"]
    return tuple(
        "".join(str(idle[role][name]) for name in layout[role])
        for role in ("inputs", "outputs", "registers")
    )


def _oracle(board, report, layout):
    interface = SimpleNamespace(
        clock=layout["clock"],
        inputs=[k for k in layout["inputs"] if k != layout["clock"]],
        outputs=layout["outputs"],
        state=layout["registers"],
    )
    return patterns.Oracle(board, report["top"], interface)


def _program(oracle, words):
    generated = oracle.drive(words)
    return tuple((a, b, q) for (a, b), q in zip(generated.vectors, generated.states, strict=True))


def _clock_edges(cases, previous):
    total = 0
    for drive, _, _ in cases:
        total += int(previous[-1] == "0" and drive[-1] == "1")
        previous = drive
    return total


def calibration(boards_by_key):
    """Use only pre-declared release measurements, never a timed crossover."""
    if any((p / "osc.json").is_file() for p in boards_by_key.values()):
        return None
    measured = {}
    for key, board in boards_by_key.items():
        for take in boards.MANUAL:
            source = board / f"{take}_timing.csv"
            with source.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream, strict=True))
            require(
                len(rows) == io.read(board / "closure.json")["samples_per_load"]
                and all(
                    int(r["vector"]) == i and r["status"] == "PASS" and int(r["elapsed_gt"]) >= 0
                    for i, r in enumerate(rows)
                ),
                "incomplete predeclared vector exposure",
            )
            measured[key + "-" + take] = sum(int(r["elapsed_gt"]) + 1 for r in rows)
    return dict(release_gt=measured, planned_gt=min(measured.values()) * 3 // 4)


def vector_stream(oracle, signed, initial, *, minimum, target, warmup, calibration_gt=None):
    """Replay the signed prefix, then execute every transition from the same oracle.

    No Q value is restored by a test command. A terminal idle command changes
    only external contacts and never creates a positive clock edge. A program
    closing on the starting state may repeat. Otherwise its input controls
    drive one continuous oracle execution, including the warm-up boundary.
    """
    require(
        signed
        and minimum > 0
        and initial[2] == oracle.initial
        and (not oracle.clock or initial[0][-1] == "0"),
        "non-idle manual launch",
    )
    controls = [a for a, _, _ in signed]
    if controls[-1] != initial[0]:
        controls.append(initial[0])
    first_cycle = _program(oracle, controls)
    require(first_cycle[: len(signed)] == tuple(signed), "changed signed vector prefix")
    require(len(set(controls)) > 1, "no physical drive transitions in the signed workload")
    floor = max(len(controls) * (minimum + 1), calibration_gt or 0)
    cold = max(1, ceil(warmup / floor))
    repeats = max(2, ceil(target / floor))
    start = cold * len(controls)
    stop = start + repeats * len(controls)
    require(
        (stop + 1) * (minimum + 1) < VECTOR_LIMIT, "minimum vector work exceeds complete CSV budget"
    )
    # There is one unscored sentinel. It provides the end timestamp of the last
    # full scored GT; its own changes are still audited as part of the trial.
    full = _program(oracle, controls * (cold + repeats) + [initial[0]])
    require(len(full) == stop + 1 and full[-1] == full[-2], "sentinel changed state")
    closed = first_cycle[-1] == initial
    if closed:
        require(
            all(row == first_cycle[i % len(controls)] for i, row in enumerate(full[:-1])),
            "closed workload failed to repeat from idle",
        )
    edges = _clock_edges(full[start:stop], full[start - 1][0]) if oracle.clock else 0
    require(not oracle.clock or edges > 0, "sequential workload did not issue any positive edges")
    score = full[start:stop]
    return full, dict(
        mode="vectors",
        contract="closed-cycles" if closed else "continuous-oracle",
        interval="first-drive-to-sentinel-drive",
        signed_vectors=len(signed),
        signed_sha256=io.sha(signed),
        boundary_sha256=io.sha(first_cycle[-1]),
        controls_per_pass=len(controls),
        warm_passes=cold,
        scored_passes=repeats,
        start=start,
        stop=stop,
        vectors=len(score),
        edges=edges,
        total_vectors=len(full),
        workload_sha256=io.sha(full),
        scored_sha256=io.sha(score),
        target_gt=target,
        warmup_gt=warmup,
        unit="clock-step" if oracle.clock else "vector",
        units=edges if oracle.clock else len(score),
    )


def _manual(board, dest, oracle, initial, layout, report, target, warmup, calibration_gt):
    signed = verification._program(board, report, layout)
    config = io.read(board / "lab.json")
    quiet = config.get("quietTicks", 14)
    minimum = config.get("minTicks", max(quiet, 16))
    require(
        config["dynamic"]
        and all(k not in config for k in ("romProbe", "levelTrace", "clockIndex")),
        "manual benchmark requires the normal physical probes and no editor",
    )
    cases, identity = vector_stream(
        oracle,
        signed,
        initial,
        minimum=minimum,
        target=target,
        warmup=warmup,
        calibration_gt=calibration_gt,
    )
    origin = (board / "test.txt").read_text(encoding="utf-8-sig").splitlines()
    n = next(i for i, s in enumerate(origin) if s.startswith("test "))
    require(n + len(signed) == len(origin), "unexpected manual commands")
    program = origin[:n] + [
        f"test {drive or '-'} {observed}" + (f" {q}" if oracle.clock else "")
        for drive, observed, q in cases
    ]
    require(program[: len(origin)] == origin, "changed startup, probes or signed prefix")
    (dest / "test.txt").write_bytes(("\n".join(program) + "\n").encode("ascii"))
    _save_deck(dest / "lab.json", dict(config, vectorSprintLimit=VECTOR_LIMIT))
    circuit = evidence_audit.Circuit(layout)
    forecast = circuit.predict(cases, initial)
    if identity["contract"] == "closed-cycles":
        step = identity["controls_per_pass"]
        require(
            len(set(forecast.samples[step - 1 : -1 : step])) == 1,
            "physical capture state did not close between repeated traces",
        )
    settings = dict(
        probes=len(circuit.probes),
        probe_count=len(layout["cells"]),
        minimum_gt=minimum,
        quiet_gt=quiet,
        trace_limit=VECTOR_LIMIT,
    )
    return Plan(board, dest, identity, settings, initial, cases, forecast)


def oscillator_stream(oracle, original, *, target, warmup):
    """Extend only the requested exposure, holding the signed control word."""
    period = original["period_gt"]
    require(
        type(period) is int
        and period > 0
        and original.get("mode", "locks") in ("mixed", "locks", "aperture")
        and len(original["expected"]) >= 4,
        "invalid qualified oscillator plan",
    )
    front = original["inputs"][:-1]
    require(
        len(front) == oracle.n and not set(front) - set("01") and original["inputs"][-1] == "0",
        "unexpected oscillator controls",
    )
    state = oracle.initial
    if "reset" in original:
        vector = list(front)
        address = list(oracle.c.inputs).index(original["reset_input"])
        require(vector[address] == "0", "reset already asserted in normal controls")
        vector[address] = "1"
        state = oracle.step("".join(vector), state)[1]
        require(state == original["resetQ"], "reset differs from independent RTL")
    split = max(2, 1 + ceil(warmup / period))
    edges = max(len(original["expected"]), split + 1 + max(2, ceil(target / period)))
    require(edges <= 65_536 and (edges + 4) * period < 1_000_000, "oscillator trace would truncate")
    expected = []
    for _ in range(edges):
        _, state = oracle.step(front, state)
        out, _ = oracle.step(front, state)
        expected.append(dict(q=state, out=out))
    require(
        expected[: len(original["expected"])] == original["expected"],
        "different signed oscillator prefix",
    )
    spec = dict(original, expected=expected, pauseAfter=split)
    if (edges + 4) * period >= 250_000:
        spec["sprintLimit"] = 1_000_000
    cycles = edges - 1 - split
    return spec, dict(
        mode="oscillator",
        contract=original.get("mode", "locks"),
        interval="first-to-last-resumed-rise",
        target_gt=target,
        warmup_gt=warmup,
        controls=original["inputs"],
        reset_input=original.get("reset_input"),
        reset_state=original.get("resetQ"),
        period_gt=period,
        warm_edges=split,
        signed_edges=len(original["expected"]),
        total_edges=edges,
        edges=cycles,
        unit="ring-cycle",
        units=cycles,
        workload_sha256=io.sha(expected),
        scored_sha256=io.sha(expected[split:]),
    )


def build(board, dest, *, target=DEFAULT_TARGET, warmup=DEFAULT_WARMUP, calibration_gt=None):
    budgets(target, warmup)
    board, dest = Path(board), Path(dest)
    dest.mkdir()
    layout = io.read(board / "layout.json")
    report = io.read(board / "report.json")
    initial = _startup(board, layout)
    oracle = _oracle(board, report, layout)
    require(oracle.initial == initial[2], "initial state differs from signed physical image")
    for name in (boards.PLACEMENT, "layout.json", "program-rom.json"):
        if (board / name).is_file():
            boards.copy(board, dest, name)
    if not (board / "osc.json").is_file():
        plan = _manual(board, dest, oracle, initial, layout, report, target, warmup, calibration_gt)
    else:
        for name in ("lab.json", "test.txt"):
            boards.copy(board, dest, name)
        spec, identity = oscillator_stream(
            oracle, io.read(board / "osc.json"), target=target, warmup=warmup
        )
        _save_deck(dest / "osc.json", spec)
        plan = Plan(
            board,
            dest,
            identity,
            dict(probes=len(layout["cells"]), osc_sha256=digest(dest / "osc.json")),
            initial,
            oscillator=spec,
        )
    plan.identity.update(
        inputs=list(layout["inputs"]),
        outputs=list(layout["outputs"]),
        states=list(layout["registers"]),
        clock=layout["clock"],
        initial=initial,
    )
    return plan
