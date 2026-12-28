"""Check the five upstream trials. Only --icarus launches an external simulator."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.vexriscv.evidence import BENCH, CASES, RECORDING_SHA256, compare, recordings
from examples.vexriscv.generate import switches
from examples.vexriscv.observe import Observer, require
from examples.vexriscv.prepare import BOARD, ORIGINAL, REVISION


def _command(argv, cwd):
    run = subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, timeout=90, errors="replace"
    )
    if run.returncode:
        raise RuntimeError(f"{argv[0]} failed: {(run.stderr + run.stdout)[-2000:]}")
    return run.stdout


def _external(graph, trials):
    """Use exactly the upstream source, original X constants and undriven wire."""
    with TemporaryDirectory(prefix="vex-four-state-") as tmp:
        folder = Path(tmp)
        # Put all storage, including bits only used by probes, into the
        # board's zero power-on state before applying the first switch vector.
        names = [*graph.state_bits, *graph.dead_state]
        (folder / "initial_q.svh").write_text(
            "".join(f"dut.{name} = 1'b0;\n" for name in names), encoding="ascii", newline="\n"
        )
        (folder / "stimulus.txt").write_text(
            f"{len(trials)}\n"
            + "".join(f"{len(trial)}\n" + "".join(f"{v:02x}\n" for v in trial) for trial in trials),
            encoding="ascii",
            newline="\n",
        )
        _command(
            [
                "iverilog",
                "-g2012",
                "-DSYNTHESIS",
                "-s",
                "bench_original",
                "-o",
                "upstream.vvp",
                str(ORIGINAL),
                str(BOARD),
                str(BENCH),
            ],
            folder,
        )
        output = _command(["vvp", "-n", "upstream.vvp"], folder)
    # vvp can print a tool-version-dependent line with the absolute path.
    lines = output.splitlines()
    if lines and "$finish called" in lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n"


def check(*, icarus=False, observer=None):
    observer = observer or Observer()
    saved = recordings()
    trials = []
    combined = []
    reports = []
    for i, ((patches, steer), expected) in enumerate(zip(CASES, saved, strict=True)):
        count = 94 if patches is None else 98
        trial = switches(patches, steer, count)[:count]
        trials.append(trial)
        edges, raw = observer.run(trial)
        compare(raw, expected)
        combined.append(f"BEGIN {i}\n" + raw)
        reports.append(
            dict(
                patches=patches,
                steer=steer,
                edges=len(edges),
                fetches=raw.count("FETCH "),
                retired=raw.count("RETIRE "),
                rf=raw.count("RF "),
                stores=raw.count("STORE "),
                sha256=hashlib.sha256(raw.encode("ascii")).hexdigest(),
            )
        )
    transcript = "".join(combined)
    require(
        hashlib.sha256(transcript.encode("ascii")).hexdigest() == RECORDING_SHA256,
        "combined native transcript differs",
    )
    if icarus:
        compare(_external(observer.graph, trials), transcript)
    return dict(
        status="PASS",
        pinned_revision=REVISION,
        upstream_sha256=RECORDING_SHA256,
        fresh_icarus=icarus,
        state_bits=len(observer.graph.state_bits),
        reference_state_bits=len(observer.ref.state),
        cases=reports,
        scope="Observed fetches, retiring instructions, RF writes, Wishbone stores and LEDs. "
        "The recording does not establish equivalence for arbitrary programs or physical layouts.",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--icarus", action="store_true", help="rerun the unchanged four-state source"
    )
    parser.add_argument("--out", type=Path, help="optional new JSON evidence file")
    args = parser.parse_args()
    result = check(icarus=args.icarus)
    body = json.dumps(result, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf8") as stream:
            stream.write(body + "\n")
    print(body)
