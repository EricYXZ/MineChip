"""One unscored blind commissioning exposure on the new eight-row physical board."""

from __future__ import annotations

import argparse
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import array_qualification_candidate as screen, array_qualification_tile as tile
from . import byte_lab_arm as arm, byte_lab_cold as chain, byte_lab_observe as direct
from . import byte_lab_trace as trace, byte_lab_vectors as v, cold, lab_io as io


def setup(folder):
    folder = Path(folder)
    result = io.read(folder / "result.json")
    require(
        result["format"] == screen.FORMAT
        and result["status"] == "SCREENED"
        and result["operations"] == len(v.operations())
        and result["scored"] is False
        and result["java"] is False
        and result["previous_sha256"] == digest(folder / "previous.json")
        and result["geometry_sha256"] == digest(folder / "geometry.json")
        and result["proof_sha256"] == digest(folder / "proof/summary.json")
        and result["exposure_sha256"] == digest(folder / "inputs/aligned/exposure/result.json")
        and result["checked_bits"] == 3520
        and len(result["wave_audits"]) == 2,
        "unqualified collector or missing native proof",
    )
    for i, (row, audit) in enumerate(zip(result["exposures"], result["wave_audits"], strict=True)):
        require(
            row["reverse"] is bool(i)
            and row["status"] == audit["status"] == "SCREENED"
            and audit["endpoints"] == audit["physical_sites"] == 784
            and row["trace"]
            == audit["trace"]
            == digest(folder / f"inputs/aligned/exposure/events-{i}.bin.gz"),
            "missing complete physical order or changed event archive",
        )
    board = tile.Board()
    geometry = screen.describe(board)
    io.freeze(folder / "geometry.json", geometry, True)
    phases = direct.workload()
    current, bounds, air = cold._stage(board.fixture, [p.pins for p in phases])
    cfg = trace.settings(board)
    script = io.source(current, board.comparators + board.locks, air, observe=True)[1]
    require(
        geometry["script_sha256"] == io.sha(script)
        and [line for line in script.splitlines() if line.startswith("observe ")]
        == ["observe " + p.drive for p in phases]
        and not any(line.startswith(("test ", "program ")) for line in script.splitlines()),
        "changed observation or injected answer",
    )
    header = dict(
        format="minechip/central-collector-observation-1",
        base=io.BASE,
        game="Java 26.4",
        scored=False,
        admission="DEFER",
        phases=len(phases),
        config=cfg,
        workload_sha256=io.sha([p.pins for p in phases]),
        fixture_sha256=geometry["fixture_sha256"],
        recipe=geometry["recipe"],
        screen_sha256=digest(folder / "result.json"),
    )
    return (board, phases, current, bounds, air, cfg), script, header


def run(folder, *, replay=False):
    folder = Path(folder)
    out = folder / "observation"
    if not replay:
        out.mkdir(exist_ok=False)
    raw, failed, result = out / "raw", out / "failed.json", out / "result.json"
    prior = tracker = None
    if replay:
        require(failed.is_file() != result.is_file(), "missing or ambiguous hardware trial")
        if failed.is_file():
            prior = io.read(failed)
            require(
                prior["original"] == (io.hashes(raw) if raw.is_dir() else {}),
                "failed hardware input changed",
            )
    try:
        params, script, header = setup(folder)
        board, phases, current, box, air, cfg = params
        io.freeze(out / "header.json", header, replay)
        if not replay:
            io.capture(raw, current, "byte_B_0", script, cfg, bounds=box)
        elif prior and (
            not (raw / "launch.json").is_file()
            or io.read(raw / "launch.json").get("launch_error") is not None
        ):
            return prior
        init = arm.startup(raw, board, phases[0], header["recipe"])
        io.freeze(out / "startup.json", init, replay)
        tracker = trace.Tracker(raw, board, phases)
        row = chain._verify(raw, board, current, phases, 0, box, air, cfg, None, tracker)
        require(
            not prior
            and not init["nonzero_q"]
            and not init["comparator_mismatches"]
            and {p.name for p in out.iterdir() if p.is_dir()} == {"raw"},
            "new startup failure or hidden extra attempt",
        )
        return io.freeze(
            result,
            dict(
                format=header["format"],
                side="B",
                status=row["status"],
                scored=False,
                admission="DEFER",
                header_sha256=digest(out / "header.json"),
                startup_sha256=digest(out / "startup.json"),
                take=row,
            ),
            replay,
        )
    except Exception as exc:
        failure = dict(
            status="FAILED",
            kind=type(exc).__name__,
            reason=io.public(exc),
            original=io.hashes(raw) if raw.is_dir() else {},
            progress=tracker.summary() if tracker else None,
        )
        if not replay:
            io.freeze(failed, failure, False)
        elif prior is not None:
            return io.freeze(failed, failure, True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["observe", "replay"])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    result = run(args.folder, replay=args.action == "replay")
    print(
        result["status"], result.get("take", {}).get("physical", result.get("reason")), flush=True
    )


if __name__ == "__main__":
    main()
