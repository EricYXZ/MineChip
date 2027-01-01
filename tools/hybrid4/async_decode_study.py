"""Freeze both direct binary controls and test their physical equal-delay variants."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil

from rededa.pnr import near_bank
from tools.weave3_micro.meter import digest, require

from . import async_decode as logic, async_decode_wave as wave
from . import byte_lab_board as paired, byte_lab_observe as direct, byte_lab_vectors as byte
from . import byte_rf_observe as files, byte_rf_observe_board as native
from . import lab_io as io

FORMAT = "minechip/async-retiming-screen-1"


def sources(kind):
    if kind == "byte":
        return [
            "selection.json",
            "board-A.json",
            "inputs/aligned/control/result.json",
            *(f"inputs/aligned/control/events-{i}.bin.gz" for i in range(2)),
        ]
    require(kind == "file", "unknown signed measurement contract")
    return [
        "plan.json",
        "binding-A.json",
        "inputs/pair/result.json",
        "inputs/candidate/result.json",
        *(f"inputs/pair/control-{i}.bin.gz" for i in range(2)),
    ]


def _copy(source, folder, kind):
    source = Path(source)
    for name in sources(kind):
        src, dst = source / name, folder / name
        require(src.is_file() and not src.is_symlink() and not dst.exists(), "invalid source")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        require(digest(src) == digest(dst), "changed source during receipt copy")


def _old(folder, kind):
    """Recover the exact public roles and the original two-order electrical failures."""
    if kind == "byte":
        selection = io.read(folder / "selection.json")
        board = paired.Board("A")
        master = board.master
        require(
            selection["protocol"] == "asynchronous_direct"
            and selection["base"] == io.BASE
            and selection["boards"]["A"] == digest(folder / "board-A.json")
            and selection["roles"]["operations_sha256"] == io.sha(byte.operations())
            and selection["screen"]["rejected"]["receipt"]["status"] == "REJECT",
            "unbound direct 8-row master or rejected converter",
        )
        io.freeze(
            folder / "board-A.json",
            dict(
                contacts=paired.identity(board),
                voxels=[[*p, raw] for p, raw in sorted(board.blocks.items())],
            ),
            True,
        )
        control = folder / "inputs/aligned/control"
        original = io.read(control / "result.json")
        require(original["operations"] == io.sha(byte.operations()), "changed byte workload")
        previous = original["exposures"]
        traces = [control / f"events-{i}.bin.gz" for i in range(2)]
        require(
            [r["excess_edges"] for r in previous]
            == selection["screen"]["aligned"]["binary_excess"],
            "missing W3 driver hazard",
        )
        phases = byte.apply(byte.operations())
        rows = (byte.park((0,) * byte.DEPTH), *phases, byte.park(phases[-1].words))
        observed = tuple(direct.workload())
        span = byte.HALF_GT
    else:
        require(kind == "file", "invalid native source")
        plan = io.read(folder / "plan.json")
        require(
            plan["base"] == io.BASE
            and plan["bindings"]["A"] == digest(folder / "binding-A.json")
            and all(
                plan["inputs"][k.removeprefix("inputs/")] == digest(folder / k)
                for k in sources(kind)
                if k.startswith("inputs/")
            ),
            "missing signed comparison input",
        )
        spec, receipt, observed = files._binding(folder)
        board = native.Board("A", spec, receipt)
        master = near_bank.make(
            spec.write_codes, spec.width, spec.groups, south_read=True, south_data=True
        )
        previous = [entry["binary"] for entry in receipt["profiles"]]
        traces = [folder / "inputs/pair" / f"control-{i}.bin.gz" for i in range(2)]
        rows = tuple(observed[:-1])
        span = native.HALF_GT
    require(
        len(traces) == len(previous) == 2
        and all(
            p["reverse"] is bool(i) and p.get("trace_sha256", p.get("trace")) == digest(traces[i])
            for i, p in enumerate(previous)
        ),
        "wrong order or prior raw counterexample",
    )
    return board, master, tuple(rows), span, observed, previous, traces


def _frozen(path, view, replay):
    image = dict(
        blocks=sorted(view.e.b.items()),
        ordered_inputs=view.inputs,
        drivers=view.outputs,
        outputs=list(view.master.outputs.values()),
        q=view.q,
        locks=sorted(view.e.locks.items()),
    )
    io.freeze(path, image, replay)
    return digest(path)


def _prior(snapshot, original, kind):
    """Only a byte-identical replay of an existing electrical failure can be its control."""
    require(
        snapshot["trace_sha256"] == original.get("trace_sha256", original.get("trace"))
        and snapshot["windows"] == original["windows"]
        and snapshot["status"] == "REJECT",
        "the old electrical counterexample was not reproduced",
    )
    if kind == "byte":
        require(
            snapshot["hazards"].get("repeat_outlet") == original["excess_edges"]["output"]
            and snapshot["drives_sha256"] == original["stimuli"],
            "changed original byte addresses, clocks, or extra edges",
        )
    else:
        require(
            snapshot["extra_outlet_edges"] == original["extra_driver_edges"],
            "changed original 31-row transitions",
        )


def run(folder, source=None, kind=None, *, replay=False):
    folder = Path(folder)
    inputs = folder / "source"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    else:
        kind = io.read(folder / "contract.json")["kind"]
    done = []
    try:
        if not replay:
            _copy(source, inputs, kind)
        require(
            {p.relative_to(inputs).as_posix() for p in inputs.rglob("*") if p.is_file()}
            == set(sources(kind)),
            "extra input or missing signed component",
        )
        board, master, rows, span, observed, previous, traces = _old(inputs, kind)
        original, new, timing = logic.balance(master)
        require(
            original.e.b == board.extractor.b
            and tuple(board.inputs) == original.inputs
            and tuple(board.drivers) == original.outputs
            and tuple(board.probes) == original.q,
            "electrical entrance or storage distribution differs from signed baseline",
        )
        contract = dict(
            format=FORMAT,
            base=io.BASE,
            kind=kind,
            span_gt=span,
            inputs={k: digest(inputs / k) for k in sources(kind)},
            measurement_pins_sha256=io.sha([p.pins for p in observed]),
            payload_sha256=io.sha([p.pins for p in rows]),
            operations=(len(rows) - 2) // 2,
            scored=False,
            admission="DEFER",
        )
        io.freeze(folder / "contract.json", contract, replay)
        io.freeze(folder / "delay.json", timing, replay)
        geometry = _frozen(folder / "candidate.json", new, replay)
        proof = logic.certify(folder / "proof", new, replay=replay)
        io.freeze(folder / "certificate.json", proof, replay)
        for i in range(2):
            inverse = bool(i)
            for label, circuit in (("original", original), ("candidate", new)):
                for mode in ("payload", "all_pairs", "staggered"):
                    if mode == "staggered" and label == "original":
                        continue
                    runs = (
                        rows
                        if mode == "payload"
                        else (
                            wave.sweep(circuit) if mode == "all_pairs" else wave.staggered(circuit)
                        )
                    )
                    prior = label == "original" and mode == "payload"
                    stem = f"{label}-{mode}-{i}"
                    out = traces[i] if prior else folder / (stem + ".bin.gz")
                    row = wave.expose(
                        circuit,
                        runs,
                        out,
                        reverse=inverse,
                        span=span,
                        mode=mode,
                        replay=prior or replay,
                    )
                    if prior:
                        _prior(row, previous[i], kind)
                    io.freeze(folder / (stem + ".json"), row, replay)
                    done.append(
                        dict(
                            variant=label,
                            mode=mode,
                            reverse=inverse,
                            report=digest(folder / (stem + ".json")),
                            status=row["status"],
                        )
                    )
                    print(
                        stem, row["status"], row["extra_outlet_edges"], row["hazards"], flush=True
                    )
        clean = all(
            r["status"]
            == (
                "SCREENED" if r["variant"] == "candidate" and r["mode"] != "staggered" else "REJECT"
            )
            for r in done
        )
        require(len(done) == 10, "incomplete ordered exposure")
        result = dict(
            format=FORMAT,
            kind=kind,
            status="SCREENED" if clean else "REJECT",
            admission="DEFER",
            java=False,
            scored=False,
            runs=done,
            contract_sha256=digest(folder / "contract.json"),
            timing_sha256=digest(folder / "delay.json"),
            candidate_sha256=geometry,
            certificate_sha256=digest(folder / "certificate.json"),
        )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failed.json",
                dict(
                    status="FAILED",
                    admission="DEFER",
                    kind=type(exc).__name__,
                    reason=io.public(exc),
                    completed=done,
                    files=files._files(folder)
                    if any(p.is_file() for p in folder.rglob("*"))
                    else {},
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
    start.add_argument("kind", choices=["byte", "file"])
    actions.add_parser("replay").add_argument("folder", type=Path)
    args = parser.parse_args()
    record = run(
        args.folder,
        getattr(args, "source", None),
        getattr(args, "kind", None),
        replay=args.action == "replay",
    )
    print(record["kind"], record["status"], "DEFER", flush=True)


if __name__ == "__main__":
    main()
