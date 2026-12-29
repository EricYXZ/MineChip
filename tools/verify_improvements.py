"""Rebuild or audit the event, clock, hard-macro and Hex comparison set."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

from minechip import cli
from minechip.compare import compare
from minechip.verify import verify
from rededa.verify.device_lab import read, require

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "benchmarks" / "improvements" / "java26.csv"
PAIRS = (
    ("clock-external-pads", "clock-external-rail"),
    ("clock-ring-pads", "clock-ring-rail"),
    ("link-pads", "link-rail"),
    ("event-feedback", "event-gated"),
)
PROOF_FIELDS = (
    "case",
    "top",
    "rtl_sha256",
    "physical_graph_sha256",
    "placement_sha256",
    "test_plan_sha256",
    "blocks",
    "width",
    "height",
    "depth",
    "volume",
    "delay_rt",
    "manual_wait_gt",
    "board_period_gt",
    "sample_count",
)
MEASUREMENTS = ("status", "reloads", "java_changes", "neighbor_calls", "peak_per_gt")
FIELDS = (*PROOF_FIELDS, *MEASUREMENTS)


def recipes(root):
    """Port names, RTL, routing budget and input timing are fixed across each pair."""
    examples = ROOT / "examples"
    jobs = {}
    for clock in ("external", "ring"):
        for line in ("pads", "rail"):
            args = [
                examples / "clocked/bcd_counter.sv",
                "--effort",
                "fast",
                "--return-path",
                "wall",
                "--clock-source",
                clock,
                "--clock-span",
                "69",
                "--clock-line",
                line,
            ]
            if clock == "ring":
                args += ["--cycle", "capture", "--objective", "throughput"]
            jobs[f"clock-{clock}-{line}"] = args
    for tech in ("pads", "rail"):
        jobs[f"link-{tech}"] = [
            "link",
            root / "request",
            root / "polarity",
            "--connect",
            "req:req",
            "--io",
            tech,
            "--link-span",
            "69",
        ]
    for name in ("bank", "counter", "latch", "preset", "feedback", "gated"):
        source = "gated" if name == "feedback" else name
        args = ["events", examples / "clocked" / f"event_{source}.sv"]
        if name == "feedback":
            args.append("--no-clock-gating")
        jobs["event-" + name] = args
    for name in ("add", "sub", "compare", "ge", "hold", "decode", "mux", "display"):
        jobs["hex-" + name] = ["hex", examples / "hex" / f"hex_{name}.json"]
    return jobs


def call(args):
    require(not cli.main(list(map(str, args))), "command failed: " + " ".join(map(str, args)))


def build(root, lab):
    require(
        not root.exists() or root.is_dir() and not any(root.iterdir()),
        "choose an empty build directory",
    )
    root.mkdir(exist_ok=True, parents=True)
    for master in ("request", "polarity"):
        call(
            [
                ROOT / "examples/links" / f"{master}.sv",
                "--mapper",
                "compound",
                "--effort",
                "fast",
                "--out",
                root / master,
            ]
        )
    for name, args in recipes(root).items():
        call([*args, "--out", root / name])
        if lab:
            call(["release", root / name, "--no-install", "--runs", "2"])


def text_digest(file):
    # Preserve every command and probe while normalizing platform line endings.
    return hashlib.sha256(file.read_text(encoding="utf8").encode("utf8")).hexdigest()


def row(case, folder):
    report = read(folder, "report.json")
    receipt = read(folder, "closure.json")
    published = receipt["status"] == "CLOSED"
    if published:
        proof = verify(folder, rtl=True, reprove=True)
        require(
            proof["status"] == "PASS" and len(proof["runs"]) == 2,
            f"{case}: expected two accepted loads",
        )
    else:
        require(
            receipt["status"] == "LAYOUT_PROVED" and report["game"]["status"] == "NOT_RUN",
            f"{case}: unqualified or incomplete result",
        )
        call(["signoff", folder, "--reprove"])
    activity = report["activity"] if published else {}
    clock = report.get("cts", {}).get("source") or {}
    samples = sum(
        line.startswith("test ")
        for line in (folder / "test.txt").read_text(encoding="utf8").splitlines()
    )
    if published:
        require(
            samples == proof["samples"] == activity["tests"], f"{case}: inconsistent sample count"
        )
    formal = report["formal"]
    require(formal["status"] == "PROVED", f"{case}: missing proof")
    return dict(
        zip(
            FIELDS,
            (
                case,
                report["top"],
                formal["rtl_sha256"],
                formal["physical_graph_sha256"],
                text_digest(folder / "place.mcfunction"),
                text_digest(folder / "test.txt"),
                report["blocks"],
                *report["size"],
                report["volume"],
                report["delay_rt"],
                report["period_gt"],
                clock.get("period_gt"),
                samples,
                receipt["status"],
                2 if published else 0,
                activity.get("changes"),
                activity.get("neighbor_calls"),
                activity.get("peak"),
            ),
            strict=True,
        )
    )


def table(rows):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def check_baseline(rows):
    """Compare deterministic geometry and proof inputs. Java activity is measured separately."""
    with BASELINE.open(encoding="utf8", newline="") as stream:
        saved = list(csv.DictReader(stream))
    fresh = list(csv.DictReader(io.StringIO(table(rows))))
    require(len(fresh) == len(saved), "benchmark count differs")
    for a, b in zip(saved, fresh, strict=True):
        changes = [key for key in PROOF_FIELDS if a[key] != b[key]]
        require(not changes, f"{a['case']}: changed {', '.join(changes)}")


def audit(root):
    rows = [row(name, root / name) for name in recipes(root)]
    for before, after in PAIRS:
        compare(root / before, root / after, matched=True)
    require(len({item["status"] for item in rows}) == 1, "do not mix game and offline trials")
    return rows


def render(root, rows):
    """Create one offline comparison, linking to the audited project folders."""
    from rededa.skin import device

    require([r["case"] for r in rows] == list(recipes(root)), "unexpected comparison order")
    template = (BASELINE.parent / "compare.html").read_text(encoding="utf8")
    page = device(template)
    payload = json.dumps(dict(rows=rows, pairs=PAIRS), ensure_ascii=True, allow_nan=False)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    contents = page.replace("__COMPARISON__", payload).encode("utf8")
    report = root / "index.html"
    if report.exists():
        require(
            not report.is_symlink() and report.read_bytes() == contents,
            "another index.html already exists, choose a new directory",
        )
    else:
        with report.open("xb") as stream:
            stream.write(contents)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--verify", action="store_true", help="read and reprove an existing set")
    parser.add_argument(
        "--lab", action="store_true", help="qualify in isolated Java 26.4 worlds, no installation"
    )
    parser.add_argument(
        "--baseline",
        action="store_true",
        help="compare deterministic results against the checked-in Java run",
    )
    parser.add_argument("--csv", type=Path, help="new CSV path")
    parser.add_argument(
        "--index",
        action="store_true",
        help="write a local index.html with links to the audited projects",
    )
    opt = parser.parse_args(argv)
    root = opt.folder.resolve()
    if opt.verify and opt.lab:
        parser.error("--verify never launches Java")
    if not opt.verify:
        build(root, opt.lab)
    rows = audit(root)
    if opt.baseline:
        check_baseline(rows)
    if opt.index:
        render(root, rows)
    if opt.csv:
        with opt.csv.open("x", encoding="utf8", newline="") as stream:
            stream.write(table(rows))
    print(
        f"PASS | {len(rows)} {rows[0]['status']} | {len(PAIRS)} matched pairs | "
        f"{sum(item['reloads'] * item['sample_count'] for item in rows)} Java samples"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
