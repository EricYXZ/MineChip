"""Build a portable offline 8×16 SERV replay, optionally with verified camera PNGs."""

from __future__ import annotations

import argparse
import csv
import hashlib
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling import audit8, replay, well8

require = well8.require


def _hex(value):
    """Preserve all 128 bits across the Python/JavaScript boundary."""
    require(type(value) is int and 0 <= value < 1 << 128, "invalid LED word")
    return f"{value:032X}"


def encode_pixels(data):
    for trace in data["runs"]:
        for row in trace["samples"]:
            row[0] = _hex(row[0])
        for row in trace["writes"]:
            row[3] = _hex(row[3])
        for row in trace["observed"].values():
            row[0] = _hex(row[0])
    for shot in data.get("camera", {}).get("entries", ()):
        if shot["edge"]:
            shot["led"] = _hex(shot["led"])
    return data


def console_observations(project, directory, run, closure):
    """Append only independently observed lamps beyond the manual Q trial."""
    from minechip.play import validate_loop

    folder = Path(directory)
    status = audit8.read(folder / "play-status.json")
    require(
        status["status"] == "PASS" and not status["running"] and not status["clock"],
        "programmed console did not return to its parked state",
    )
    require(
        tuple(run["tiles"]) == well8.PATCHED and len(run["samples"]) == 671,
        "console trace covers FC F3 on a W4 board",
    )
    require(closure["archive_sha256"] == status["world_sha256"], "different console world")
    with (project / (well8.TOP + ".zip")).open("rb") as archive:
        require(
            hashlib.file_digest(archive, "sha256").hexdigest() == closure["archive_sha256"],
            "world archive differs from the programmed console copy",
        )
    changes = validate_loop(project, folder, status)
    with (folder / "player-lamps.csv").open("r", encoding="ascii", newline="") as f:
        measured = list(csv.DictReader(f))
    checked = 0
    for edge, row in enumerate(measured, 5):
        lamps = int(row["led_hex"], 16)
        require(run["samples"][edge][0] == lamps, f"programmed CPU differs at edge {edge + 1}")
        if edge in run["observed"]:
            require(run["observed"][edge][0] == lamps, "manual and console traces differ")
            continue
        run["observed"][edge] = [lamps, int(row["sample_gt"]), None, None, "lamps"]
        checked += 1
    run["console"] = dict(
        samples=len(measured),
        newLamps=checked,
        changes=changes,
        traceSHA256=hashlib.sha256((folder / "player-lamps.csv").read_bytes()).hexdigest(),
    )


def dataset(
    *,
    project=None,
    game=False,
    width=4,
    patches=well8.PATCHED,
    partial=False,
    frames=None,
    console=None,
    engine="native",
):
    require(console is None or game, "--console requires --project and --game")
    require(frames is None or game, "--frames requires --project and --game")
    require(not game or project is not None, "--game requires --project")
    board = {}
    if project is not None:
        project = Path(project)
        checked = audit8.audit(
            project, game=game, patches=patches, complete=not partial, engine=engine
        )
        width = checked["width"]
        report, closure, osc = [
            audit8.read(project / name) for name in ("report.json", "closure.json", "osc.json")
        ]
        _, pins, positions = audit8.panel(
            audit8.read(project / "pin-map.json"),
            (project / "test.txt").read_text(encoding="ascii"),
        )
        names = [q["name"] for q in osc["registers"]]
        board = dict(
            positions=positions,
            blocks=report["blocks"],
            size=report["size"],
            sampleGT=closure["timing"]["sample_gt"],
            periodGT=checked["period_gt"],
            delayGT=osc["sampleDelay"],
            projectStatus=closure["status"] if game else "LAYOUT_PROVED",
            archive=closure.get("archive_sha256") if game else None,
        )
        if game:
            board["loads"] = checked["manual"]["runs"]
    runs = []
    with tempfile.TemporaryDirectory(prefix="well8-replay-") as temp:
        for i, patch in enumerate((None, patches)):
            folder = Path(temp) / str(i)
            summary = well8.generate(folder, width=width, patches=patch, engine=engine)
            run = replay._extract(folder, summary)
            run["tiles"] = patch or well8.DEFAULT
            if summary["icarus_crosscheck"]:
                run["icarusDigest"] = summary["icarus_log_sha256"]
            if game:
                source = checked["manual"]["runs"][-1] if i else "run-trace"
                replay._observations(
                    project, run, summary, manual=bool(i), pins=pins, q_names=names, source=source
                )
            if patch and console is not None:
                console_observations(project, console, run, closure)
            runs.append(run)
    data = dict(
        version=1,
        top=well8.TOP,
        engine=engine,
        icarusCrosscheck=all("icarusDigest" in run for run in runs),
        width=width,
        revision=summary["revision"],
        stateBits=len(summary["q_order"]),
        board=board,
        runs=runs,
    )
    if frames is not None:
        data["camera"], data["embeddedPNG"] = replay._capture(
            project, frames, closure, osc, runs[0], pins
        )
    return encode_pixels(data)


def extension():
    return (HERE / "replay8.html").read_text(encoding="utf8")


def render(data):
    return "".join(replay._parts(data, extension=extension()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    well8.engine_argument(parser)
    parser.add_argument("--project", type=Path)
    parser.add_argument(
        "--game", action="store_true", help="require CLOSED and all Java observations"
    )
    parser.add_argument(
        "--console", type=Path, help="validated folder from minechip play --check-loop"
    )
    parser.add_argument("--frames", type=Path, help="verified clocked screenshots, requires --game")
    parser.add_argument("--partial", action="store_true", help="allow shorter measured prefixes")
    parser.add_argument(
        "--width", type=int, choices=(1, 4), default=4, help="only for RTL-only output"
    )
    parser.add_argument("--patch", nargs=2, type=lambda v: int(v, 0), default=well8.PATCHED)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.suffix.lower() != ".html" or args.out.resolve() in {
        (HERE / name).resolve() for name in ("replay.html", "replay8.html")
    }:
        parser.error("choose a separate HTML output")
    if args.project and args.out.resolve().is_relative_to(args.project.resolve()):
        parser.error("write the player outside the signed project")
    data = dataset(
        project=args.project,
        game=args.game,
        width=args.width,
        patches=args.patch,
        partial=args.partial,
        frames=args.frames,
        console=args.console,
        engine=args.engine,
    )
    replay.write_page(args.out, data, extension=extension())
    print(
        well8.TOP,
        "| engine",
        args.engine,
        "| RTL edges",
        [len(t["samples"]) for t in data["runs"]],
        "| observed Java edges",
        [len(t["observed"]) for t in data["runs"]],
        "| camera PNGs",
        len(data.get("embeddedPNG", ())),
        "|",
        args.out,
    )


if __name__ == "__main__":
    main()
