"""Assemble an accelerated, silent film from original in-game screenshots.

Use a local FFmpeg executable. No generated game frames, image interpolation,
clock manipulation, audio track, or network access is involved.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def check(ok, why):
    if not ok:
        raise ValueError(why)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def clips(project, folder):
    def read(path):
        return json.loads(path.read_bytes())

    closure = read(project / "closure.json")
    record = read(folder / "photo-capture.json")
    camera = read(folder / "photo-views.json")
    clock = closure["clock"]
    capture = record["status"]
    check(
        closure["status"] == "CLOSED"
        and clock["status"] == capture["status"] == "PASS"
        and camera["clocked"] is True
        and closure["top"] in ("serv_well8", "serv_falling_compact", "vex_well8", "vex_rom8", "vex_flash8"),
        "need a closed board with a successful clocked camera run",
    )
    check(
        closure["archive_sha256"]
        == record["archive_sha256"]
        == digest(project / (closure["top"] + ".zip")),
        "camera and board archive differ",
    )
    with (project / "run-trace.csv").open(encoding="utf-8-sig", newline="") as file:
        trace = list(csv.DictReader(file))
    check(len(trace) == clock["edges"], "trace length differs from clock audit")
    last = "0" * clock["output_bits"]
    changed = {}
    for index, line in enumerate(trace, 1):
        value = line["observed"]
        check(
            int(line["edge"]) + 1 == index
            and line["status"] == "PASS"
            and line["expected"] == value
            and len(value) == len(last)
            and not set(value) - set("01"),
            "bad output sample",
        )
        if value != last:
            changed[index] = value
            last = value
    names = ["panel", "programmer", *(f"edge-{k:05d}" for k in changed)]
    if camera["views"][-1]["name"] == "live-console":
        names.append("live-console")
    check(names == [v["name"] for v in camera["views"]], "unexpected or missing photographs")
    result = []
    origin = None
    for view, shot in zip(camera["views"], capture["saved"], strict=True):
        name = view["name"]
        edge = int(view["edge"])
        file = folder / (name + ".png")
        check(file.is_file() and not file.is_symlink(), "missing camera file")
        check(
            file.stat().st_size == shot["bytes"]
            and digest(file) == record["images"][file.name]
            and edge == shot["edge"]
            and shot["file"].replace("\\", "/") == "screenshots/" + file.name,
            "bad photograph or mislabeled edge",
        )
        check(
            (shot["width"], shot["height"]) == (camera["width"], camera["height"]),
            "inconsistent frame size",
        )
        if edge:
            check(shot["lamps"] == changed[edge], "photographed lamps disagree with clock trace")
            check(
                name == f"edge-{edge:05d}" or (name == "live-console" and edge == max(changed)),
                "edge number differs from filename",
            )
            start = shot["sample_gt"] - (edge - 1) * clock["period_gt"] - clock["sample_delay_gt"]
            if origin is None:
                origin = start
            check(start == origin, "inconsistent continuous tick timeline")
        else:
            check(name in ("panel", "programmer"), "missing lamp readback")
        # 25 fps, with longer holds at each landing, clear and restart.
        hold = 10 if clock["output_bits"] == 128 else 17
        if not edge or name == "live-console":
            hold = 35
        elif edge in (22, 170, 347, 366, 413) and clock["output_bits"] == 24:
            hold = 29
        elif clock["output_bits"] == 128 and edge in (
            (12, 40, 54, 82, 84, 94)
            if closure["top"] in ("vex_well8", "vex_rom8", "vex_flash8")
            else (22, 288, 335, 601, 620, 667)
        ):
            hold = 29
        result.append(
            dict(name=file.name, edge=edge, frames=hold, sha256=record["images"][file.name])
        )
    return result, closure


def check_pixels(movie, folder, program, ffmpeg):
    """Read back the encoded frames. A correct game record is insufficient
    if a delayed chunk rebuild left a stale image in the client framebuffer.
    This check is specific to the straight-on 70° spectator camera.
    """
    config = json.loads((folder / "photo-views.json").read_bytes())
    shots = json.loads((folder / "photo-capture.json").read_bytes())["status"]["saved"]
    w, h = config["width"], config["height"]
    mark, offset = [], 0
    for part, shot in zip(program, shots, strict=True):
        if part["name"].startswith("edge-"):
            mark.append((offset + part["frames"] // 2, shot))
        offset += part["frames"]
    selected = "+".join(f"eq(n\\,{i})" for i, _ in mark)
    cmd = [
        ffmpeg,
        "-nostdin",
        "-loglevel",
        "error",
        "-xerror",
        "-threads",
        "1",
        "-i",
        str(movie),
        "-filter_threads",
        "1",
        "-vf",
        "select=" + selected,
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "rgb24",
        "-threads",
        "1",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    dark, lit = [], []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        try:
            for frame, shot in mark:
                rgb = proc.stdout.read(w * h * 3)
                check(len(rgb) == w * h * 3, "incomplete video readback")
                word = shot["lamps"]
                cols, rows, distance = (8, 16, 28) if len(word) == 128 else (4, 6, 14.5)
                # The settled spectator FOV is 1.1 x the nominal FOV.
                pitch = h / (distance * math.tan(math.radians(38.5)))
                for index, bit in enumerate(word):
                    row, col = divmod(index, cols)
                    x = round(w / 2 + (col - (cols - 1) / 2) * pitch)
                    y = round(h / 2 + (row - (rows - 1) / 2) * pitch)
                    green = (
                        sum(
                            rgb[(v * w + u) * 3 + 1]
                            for u in range(x - 4, x + 5)
                            for v in range(y - 4, y + 5)
                        )
                        // 81
                    )
                    check(
                        (green > 105) == (bit == "1"),
                        f"stale lamp in frame {frame}, row {row}, col {col}: {green}",
                    )
                    (lit if bit == "1" else dark).append(green)
            check(not proc.stdout.read(1) and proc.wait() == 0, "bad presentation frame selection")
        finally:
            if proc.poll() is None:
                proc.kill()
    check(lit and dark and min(lit) - max(dark) >= 25, "insufficient lamp contrast")
    return dict(
        frames=len(mark), samples=len(lit) + len(dark), max_dark=max(dark), min_lit=min(lit)
    )


def encode(project, folder, output, ffmpeg):
    check(output.suffix.lower() == ".mp4" and not output.exists(), "choose a new .mp4 file")
    program, closure = clips(project.resolve(), folder.resolve())
    output.parent.mkdir(parents=True, exist_ok=True)
    base = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-threads", "1"]
    length = sum(v["frames"] for v in program)
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary)
        lines = ["ffconcat version 1.0"]
        for part in program:
            name = part["name"]
            check(re.fullmatch(r"[a-z0-9-]+\.png", name), "unsafe frame name")
            shutil.copyfile(folder / name, staging / name)
            check(digest(staging / name) == part["sha256"], "photograph changed while reading")
            lines.extend((f"file {name}", f"duration {part['frames'] / 25:.2f}"))
        lines.append(f"file {program[-1]['name']}")
        (staging / "input.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
        subprocess.run(
            [
                *base,
                "-safe",
                "1",
                "-f",
                "concat",
                "-i",
                "input.txt",
                "-an",
                "-filter_threads",
                "1",
                "-vf",
                "fps=25",
                "-frames:v",
                str(length),
                "-c:v",
                "libx264",
                "-threads",
                "1",
                "-preset",
                "veryfast",
                "-crf",
                "15",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                "-metadata",
                "title=MineChip | Ember Well | accelerated in-game lamp changes",
                "film.mp4",
            ],
            check=True,
            cwd=staging,
        )
        # Decode the entire bitstream and count presentation frames before publishing.
        proc = subprocess.run(
            [*base, "-i", "film.mp4", "-an", "-progress", "pipe:1", "-f", "null", "-"],
            capture_output=True,
            text=True,
            check=True,
            cwd=staging,
        )
        found = re.findall(r"^frame=\s*(\d+)\s*$", proc.stdout, re.MULTILINE)
        check(found and int(found[-1]) == length, "decoded movie frame count differs")
        pixels = check_pixels(staging / "film.mp4", folder, program, ffmpeg)
        (staging / "film.mp4").rename(output)
    return dict(
        mode="accelerated original Minecraft screenshots",
        status="PASS",
        world_sha256=closure["archive_sha256"],
        mp4_sha256=digest(output),
        fps=25,
        frames=length,
        seconds=length / 25,
        photos=program,
        verified_lamp_pixels=pixels,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    report = encode(args.project, args.folder, args.out, args.ffmpeg)
    args.out.with_suffix(".film.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )
    print(f"PASS | {len(report['photos'])} real images | {report['seconds']} s | {args.out}")
