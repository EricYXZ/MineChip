"""Create a self-contained Chinese SERV lamp player and programming worksheet.

Default output contains genuine RTL traces. With --project --game, run the
additional audit first and annotate only edges actually observed in Java.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
from pathlib import Path
import re
import struct
import sys
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from examples.falling import audit, generate as cpu

WEB = ROOT / "src" / "minechip" / "web"
require = cpu.board.require


def _manifest(path):
    """A duplicate name in a capture manifest cannot select a second file."""

    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), f"duplicate key in {path.name}")
        return obj

    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def _png(path, receipt, digest):
    """Validate the original PNG bytes without re-encoding the framebuffer."""
    require(path.is_file() and not path.is_symlink(), f"missing or indirect PNG {path.name}")
    require(0 < path.stat().st_size <= 12 * 1024 * 1024, f"unexpected PNG size {path.name}")
    raw = path.read_bytes()
    require(
        type(receipt.get("bytes")) is int and receipt["bytes"] == len(raw),
        f"image byte count differs for {path.name}",
    )
    require(hashlib.sha256(raw).hexdigest() == digest, f"image SHA-256 differs for {path.name}")
    require(raw.startswith(b"\x89PNG\r\n\x1a\n"), f"invalid PNG {path.name}")
    view = memoryview(raw)
    start = 8
    pixels = False
    while start + 12 <= len(view):
        length, kind = struct.unpack_from(">I4s", view, start)
        end = start + 8 + length
        require(end + 4 <= len(view), "truncated photo PNG")
        require(
            zlib.crc32(view[start + 4 : end]) == struct.unpack_from(">I", view, end)[0],
            "invalid photo PNG checksum",
        )
        if start == 8:
            require(
                kind == b"IHDR"
                and length == 13
                and struct.unpack_from(">II", view, start + 8)
                == (receipt["width"], receipt["height"]),
                f"wrong PNG dimensions for {path.name}",
            )
        else:
            require(
                kind != b"IHDR" and kind not in (b"acTL", b"fcTL", b"fdAT"),
                "expected one still framebuffer per PNG",
            )
        if kind == b"IDAT" and length:
            pixels = True
        if kind == b"IEND":
            require(not length and end + 4 == len(view) and pixels, "incomplete photo PNG")
            return base64.b64encode(raw).decode("ascii")
        start = end + 4
    raise ValueError(f"missing PNG trailer for {path.name}")


def _camera_samples(project, closure, spec, run, pins):
    """Check one-based camera numbering against the zero-based clock audit.

    The game qualification pauses its ring halfway through the trial. The
    camera runs continuously in a separate copy with its own world-time origin.
    Match the delay within each edge, not the absolute counters of those copies.
    """
    clock = closure["clock"]
    period, delay = spec["period_gt"], spec["sampleDelay"]
    rows = audit.records(project / "run-trace.csv")
    require(
        closure["status"] == "CLOSED"
        and closure["game"] == "PASS"
        and clock["status"] == "PASS"
        and clock["physical_replay"] is True,
        "frames require a closed, physically replayed clock trial",
    )
    require(
        type(period) is int
        and type(delay) is int
        and 0 < delay < period
        and clock["period_gt"] == period
        and clock["sample_delay_gt"] == delay
        and len(rows) == len(spec["expected"]) == clock["edges"]
        and len(rows) == len(run["observed"]),
        "clock period, sample delay or game coverage differs",
    )
    require(not spec.get("reset") and spec["inputs"] == "0" * 9, "shots require power-on mode")
    require(len(pins) in (24, 128), "unexpected camera display width")
    outputs = [f"led[{i}]" for i in range(len(pins))]
    words = {}
    prior_rise = None
    for index, (row, ref) in enumerate(zip(rows, spec["expected"], strict=True)):
        rise, sample = int(row["rise_gt"]), int(row["sample_gt"])
        segment = "run" if index < spec["pauseAfter"] else "resume"
        require(
            row["edge"] == str(index)
            and row["segment"] == segment
            and row["status"] == "PASS"
            and row["inputs"] == spec["inputs"]
            and row["expected"] == row["observed"] == ref["out"]
            and row["expected_q"] == row["observed_q"] == ref["q"]
            and sample - rise == delay,
            f"invalid game sample at edge {index + 1}",
        )
        if prior_rise is not None:
            if index == spec["pauseAfter"]:
                require(rise > prior_rise + delay, "overlap at clock restart")
            else:
                require(rise == prior_rise + period, "unexpected clock period")
        actual = run["observed"].get(index)
        require(
            actual
            and actual[1] == sample
            and actual[0] == int(audit.ordered(ref["out"], pins, outputs)[::-1], 2),
            f"photo/game pin order differs at edge {index + 1}",
        )
        words[index + 1] = ref["out"]
        prior_rise = rise
    return words


def _capture(project, folder, closure, spec, run, pins):
    """Verify and embed the original clocked camera album from rededa.photo."""
    from rededa.camera_plan import clocked_plan

    folder = Path(folder).resolve()
    if folder.name == "photo-capture.json" and folder.is_file():
        folder = folder.parent
    capture = _manifest(folder / "photo-capture.json")
    views = _manifest(folder / "photo-views.json")
    require(
        capture.get("replay") is None and views.get("clocked") is True,
        "only clock-triggered, unmodified boot captures are supported",
    )
    require(re.fullmatch(r"photo_[0-9a-f]{10}", capture.get("take", "")), "invalid camera take")
    status = capture["status"]
    require(
        status.get("status") == "PASS"
        and status.get("detail") == "saved and decoded all PNG files",
        "camera did not finish all images",
    )
    require(closure["top"] in (cpu.TOP, cpu.COMPACT, "serv_well8", "vex_well8", "vex_rom8", "vex_flash8"), "unexpected game archive name")
    with (project / (closure["top"] + ".zip")).open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    require(
        digest == closure["archive_sha256"] == capture["archive_sha256"],
        "camera and released world archive hashes differ",
    )
    words = _camera_samples(project, closure, spec, run, pins)
    full = any(v["name"] == "live-console" for v in views["views"])
    scene = _manifest(project / "showcase.json")
    expected = clocked_plan(scene, spec, full=full)
    # Archived albums predate explicit camera sizes in the showcase.
    if views != expected and "capture_size" not in scene:
        size = [960, 1080] if len(pins) == 128 else [1280, 800]
        expected = clocked_plan(dict(scene, capture_size=size), spec, full=full)
    require(views == expected, "unexpected camera viewpoints, edge numbers or settings")
    saved = status["saved"]
    require(len(saved) == len(expected["views"]) == status["total_views"], "incomplete capture")
    names = {view["name"] + ".png" for view in expected["views"]}
    require(set(capture["images"]) == names, "missing or unexpected camera hash entry")
    require(
        {file.name for file in folder.glob("edge-*.png")}
        == {n for n in names if n.startswith("edge-")},
        "unexpected or missing camera edge files",
    )
    images, entries = [], []
    period, delay = spec["period_gt"], spec["sampleDelay"]
    anchor = None
    last_edge = elapsed = 0
    for info, receipt in zip(expected["views"], saved, strict=True):
        name, edge = info["name"], info["edge"]
        png = name + ".png"
        require(
            type(receipt.get("edge")) is int
            and receipt["edge"] == edge
            and receipt["file"].replace("\\", "/") == "screenshots/" + png,
            f"wrong camera image or edge for {png}",
        )
        require(
            all(
                type(receipt.get(k)) is int and receipt[k] == expected[k]
                for k in ("width", "height")
            ),
            f"wrong capture resolution for {png}",
        )
        duration = receipt["elapsed_gt"]
        require(
            type(duration) is int and duration >= info.get("settleTicks", expected["settleTicks"]),
            f"bad shutter interval for {png}",
        )
        elapsed += duration
        if edge:
            sample = receipt["sample_gt"]
            require(receipt["lamps"] == words[edge], f"camera lamp word differs at edge {edge}")
            require(
                type(sample) is int and sample >= (edge - 1) * period + delay,
                f"invalid camera time at edge {edge}",
            )
            origin = sample - (edge - 1) * period - delay
            if anchor is None:
                anchor = origin
            require(origin == anchor, f"camera clock drift at edge {edge}")
            minimum = (edge - last_edge) * period if last_edge else (edge - 1) * period + delay
            require(duration >= minimum, f"camera advanced too quickly at edge {edge}")
            last_edge = edge
        else:
            require(
                "sample_gt" not in receipt and "lamps" not in receipt,
                "an idle view cannot be a clock observation",
            )
        image_hash = capture["images"][png]
        entries.append(
            dict(
                name=name,
                edge=edge,
                index=len(images),
                sha256=image_hash,
                sampleGT=receipt.get("sample_gt"),
                led=run["observed"][edge - 1][0] if edge else None,
            )
        )
        images.append(_png(folder / png, receipt, image_hash))
    require(
        type(status["tick"]) is int and status["tick"] >= elapsed,
        "camera completion predates the captures",
    )
    return dict(
        take=capture["take"], firstRiseGT=anchor, delayGT=delay, periodGT=period, entries=entries
    ), images


def _extract(folder, summary):
    """Keep raw RF chunks and fetch-time x1 separate from each edge's rotating Q."""
    edges = audit.read(folder / "edges.json")
    names = summary["q_order"]
    x1_indices = [names.index(f"x1[{i}]") for i in range(32)]
    samples = []
    for row in edges:
        x1 = sum(int(row["q_after"][k]) << i for i, k in enumerate(x1_indices))
        flips = sum(a != b for a, b in zip(row["q_before"], row["q_after"], strict=True))
        samples.append(
            [int(row["expected_bits"][::-1], 2), flips, x1, int(row["input_bits"][::-1], 2)]
        )
    # These are passive RTL observations validated by generate.replay.
    # No RF values are reconstructed from predicted instructions.
    events = {"RF": [], "FETCH": [], "STORE": []}
    for line in (folder / "simulation.log").read_text(encoding="utf8").splitlines():
        parts = line.split()
        if parts and parts[0] in events:
            events[parts[0]].append([int(parts[1]), *[int(v, 16) for v in parts[2:]]])
    require(len(events["FETCH"]) == len(summary["fetches"]), "missing fetches")
    require(len(events["STORE"]) == len(summary["writes"]), "missing stores")
    fetches = []
    for row, actual in zip(summary["fetches"], events["FETCH"], strict=True):
        require(
            actual == [row["edge"], row["pc"], int(row["word"], 16), row["x1"]],
            "capture differs from observed instruction",
        )
        fetches.append([*actual, row["asm"]])
    writes = []
    for row, actual in zip(summary["writes"], events["STORE"], strict=True):
        require(
            actual == [row["edge"], row["address"], row["data"], 15]
            and samples[row["edge"]][0] == row["led"],
            "capture differs from observed write",
        )
        writes.append([*actual[:3], row["led"], row["cleared"]])
    return dict(
        tiles=summary["patches"] or cpu.DEFAULT,
        samples=samples,
        fetches=fetches,
        writes=writes,
        rf=events["RF"],
        observed={},
        digest=summary["log_sha256"],
    )


def _observations(project, data, summary, *, manual, pins, q_names, source):
    """Use the last manual reload or a physical oscillator run, never a prediction."""
    if manual:
        samples = audit.records(project / f"{source}.csv")
        states = audit.records(project / f"{source}_states.csv")
        require(len(samples) == len(states) and len(samples) % 3 == 0, "bad manual sample count")
        # Each change of inputs, rising edge, and falling edge is a separate
        # settled measurement. Show only the settled rising-edge poststates.
        rows = (
            (i, lamp["observed"], state["observed_q"], int(lamp["tick"]))
            for i, (lamp, state) in enumerate(zip(samples[1::3], states[1::3], strict=True))
        )
    else:
        offset = int("resetQ" in audit.read(project / "osc.json"))
        rows = (
            (int(row["edge"]) + offset, row["observed"], row["observed_q"], int(row["sample_gt"]))
            for row in audit.records(project / "run-trace.csv")
        )
    idx = [q_names.index(f"x1[{i}]") for i in range(32)]
    require(len(pins) in (24, 128), "unexpected lamp count")
    lamps = [f"led[{i}]" for i in range(len(pins))]
    last_q = None
    for edge, bits, q, tick in rows:
        if edge >= len(data["samples"]):
            break
        led = int(audit.ordered(bits, pins, lamps)[::-1], 2)
        x1 = sum(int(q[k]) << i for i, k in enumerate(idx))
        flips = sum(a != b for a, b in zip(last_q, q, strict=True)) if last_q else None
        require(len(q) == len(summary["q_order"]) and set(q) <= {"0", "1"}, "incomplete game state")
        want = data["samples"][edge]
        require(
            (led, x1) == (want[0], want[2]) and (flips is None or want[1] == flips),
            "game and CPU trace differ",
        )
        data["observed"][edge] = [led, tick, x1, flips]
        last_q = q
    require(data["observed"], "no measured edges")


def dataset(
    *,
    project=None,
    game=False,
    compact=False,
    width=4,
    patches=cpu.PATCHED,
    partial=False,
    frames=None,
):
    require(frames is None or game, "--frames requires --project and --game")
    require(not game or project is not None, "--game requires --project")
    require(width in (1, 4), "width must be 1 or 4")
    board = {}
    if project is not None:
        project = Path(project)
        checked = audit.audit(project, game=game, patches=patches, complete=not partial)
        width = checked["width"]
        compact = checked["top"] == cpu.COMPACT
        report = audit.read(project / "report.json")
        closure = audit.read(project / "closure.json")
        osc = audit.read(project / "osc.json")
        _, pins, positions = audit.panel(
            audit.read(project / "pin-map.json"), (project / "test.txt").read_text(encoding="ascii")
        )
        q_names = [s["name"] for s in osc["registers"]]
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
    with tempfile.TemporaryDirectory(prefix="ember-traces-") as temp:
        for index, patch in enumerate((None, patches)):
            folder = Path(temp) / str(index)
            summary = cpu.generate(folder, width=width, compact=compact, patches=patch)
            run = _extract(folder, summary)
            if game:
                source = checked["manual"]["runs"][-1] if index else "run-trace"
                _observations(
                    project,
                    run,
                    summary,
                    manual=bool(index),
                    pins=pins,
                    q_names=q_names,
                    source=source,
                )
            runs.append(run)
    data = dict(
        version=1,
        top=summary["program"],
        width=width,
        revision=summary["revision"],
        stateBits=len(summary["q_order"]),
        board=board,
        runs=runs,
    )
    if frames is not None:
        data["camera"], data["embeddedPNG"] = _capture(project, frames, closure, osc, runs[0], pins)
    return data


def _parts(data, *, extension=""):
    """Stream the large PNG strings outside the parsed JSON metadata."""
    template = (HERE / "replay.html").read_text(encoding="utf8")
    if extension and data.get("top") == "serv_well8":
        template = template.replace("余烬井 · 红石灯阵", "余烬双井 · 8×16 红石灯阵")
    metadata = {k: v for k, v in data.items() if k != "embeddedPNG"}
    payload = json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # Keep project-supplied values inside the inert JSON data element.
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    marks = {
        "@@EXTENSION@@": extension,
        "@@GEIST@@": base64.b64encode((WEB / "Geist.woff2").read_bytes()).decode("ascii"),
        "@@LICENSE@@": html.escape((WEB / "Geist-LICENSE.txt").read_text(encoding="utf8")),
        "@@MARK@@": (WEB / "minechip-mark.svg").read_text(encoding="utf8"),
        "@@WORDMARK@@": (WEB / "minechip-wordmark.svg").read_text(encoding="utf8"),
        "@@DATA@@": payload,
    }
    for token, replacement in marks.items():
        require(template.count(token) == 1, f"missing or duplicate {token}")
        template = template.replace(token, replacement)
    require(template.count("@@PHOTOS@@") == 1, "invalid capture placeholder")
    before, after = template.split("@@PHOTOS@@")
    yield before
    for i, encoded in enumerate(data.get("embeddedPNG", ())):
        require(re.fullmatch(r"[a-zA-Z0-9+/]+={0,2}", encoded), "bad inline image data")
        yield f'<script type="text/plain" id="photo-{i}">'
        yield encoded
        yield "</script>\n"
    yield after


def render(data):
    return "".join(_parts(data))


def write_page(out, data, *, extension=""):
    """Validate and stream a single portable player without copying the whole album."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(
        mode="w", dir=out.parent, encoding="utf8", newline="\n", delete=False
    )
    tmp = Path(temp.name)
    try:
        with temp:
            temp.writelines(_parts(data, extension=extension))
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--frames", type=Path, help="directory of verified clocked camera PNGs")
    parser.add_argument(
        "--game", action="store_true", help="require CLOSED and observed Java traces"
    )
    parser.add_argument("--partial", action="store_true", help="use a shorter audited game prefix")
    parser.add_argument(
        "--compact", action="store_true", help="choose compact when no project is supplied"
    )
    parser.add_argument(
        "--width", choices=[1, 4], type=int, default=4, help="when no project is supplied"
    )
    parser.add_argument("--patch", nargs=2, type=lambda s: int(s, 0), default=cpu.PATCHED)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.suffix.lower() != ".html" or args.out.resolve() == (HERE / "replay.html").resolve():
        parser.error("choose a separate .html output file")
    if args.project and args.out.resolve().is_relative_to(args.project.resolve()):
        parser.error("write the viewer outside the signed project")
    data = dataset(
        project=args.project,
        game=args.game,
        compact=args.compact,
        width=args.width,
        patches=args.patch,
        partial=args.partial,
        frames=args.frames,
    )
    write_page(args.out, data)
    print(
        data["top"],
        "| RTL edges",
        [len(r["samples"]) for r in data["runs"]],
        "| observed Java edges",
        [len(r["observed"]) for r in data["runs"]],
        "| verified camera frames",
        len(data.get("embeddedPNG", ())),
        "|",
        args.out,
    )


if __name__ == "__main__":
    main()
