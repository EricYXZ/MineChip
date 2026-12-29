"""Compare existing builds, keeping manual test waits separate from board periods."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from rededa import redproof


WALLCLOCK_METRICS = (
    "profile_period_gt",
    "nominal_hz",
    "updates_per_cycle",
    "relative_cost",
    "peak_per_gt",
    "baseline_mspt",
    "work_ms",
    "cycle_ms",
    "estimated_hz",
    "estimated_tps",
    "measured_hz",
    "measured_tps",
)


def _read(folder):
    def read(name):
        return redproof._read(folder / name)

    def digest(name):
        with (folder / name).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    from rededa.synth import wallclock

    report = read("report.json")
    layout = read("layout.json")
    recipe = (
        dict(top=report["top"], physical={})
        if report.get("format") in {"minechip/hex-board-1", "minechip/link-overlay-1"}
        else read("recipe.json")
    )
    physical = recipe["physical"]
    if not (report["top"] == recipe["top"] == layout["top"]):
        raise ValueError(f"project top differs in {folder}")
    closure = read("closure.json") if (folder / "closure.json").is_file() else {}
    blocks = layout.pop("blocks")
    chunks = {(x // 16, z // 16) for x, _, z, *_ in blocks}
    materials = Counter(b[3].partition("[")[0].removeprefix("minecraft:") for b in blocks)
    size = [max(b[i] for b in blocks) - min(b[i] for b in blocks) + 1 for i in range(3)]
    if size != report["size"] or len(blocks) != report["blocks"]:
        raise ValueError(f"reported dimensions or block count disagree with {folder}")
    clock = report.get("cts", {}).get("source") or report.get("autonomous") or {}
    game = report.get("game", {})
    published = closure.get("status") == "CLOSED" and game.get("status") == "PASS"
    metrics = dict(
        blocks=len(blocks),
        area=size[0] * size[2],
        volume=size[0] * size[1] * size[2],
        chunks=len(chunks),
        delay_rt=report.get("delay_rt"),
        manual_wait_gt=report.get("period_gt"),
        board_period_gt=clock.get("period_gt"),
        active_devices=report.get("core", {}).get("active"),
    )
    del blocks, layout
    frequency = wallclock.summary(folder, report)
    period = clock.get("period_gt")
    if frequency is None and period:
        frequency = dict(period_gt=period, nominal_hz=20 / period)
    if frequency:
        frequency = dict(frequency, period_basis="board_clock" if period else "test_interval")
        if not published or not frequency.get("measurement"):
            frequency.update(measured_hz=None, measured_tps=None)
    for key in WALLCLOCK_METRICS:
        metrics[key] = (frequency or {}).get("period_gt" if key == "profile_period_gt" else key)
    activity = report.get("activity", {}) if published else {}
    for field in ("changes", "neighbor_calls", "peak", "tests"):
        metrics["measured_" + field] = activity.get(field)
    bindings = {
        name: digest(name)
        for name in ("input.sv", "process.json", "vectors.json", "states.json")
        if (folder / name).is_file()
    }
    if report.get("format") == "minechip/event-board-1":
        # The write windows and contacts are deliberately different after
        # gating. Compare the actual lever sequence and expected state words.
        bindings["source/design.sv"] = digest("source/design.sv")
        bindings["vectors.json"] = redproof._digest(
            [[row["drive"], row["observed"], row["state"]] for row in read("vectors.json")]
        )
    bindings["rtl_sha256"] = report["formal"].get("rtl_sha256")
    bindings["budget"] = {
        k: physical.get(k)
        for k in (
            "effort",
            "iters",
            "seed",
            "radius",
            "input_span",
            "clock_span",
            "max_area",
            "max_volume",
            "max_blocks",
            "max_delay",
            "max_period_gt",
            "max_peak_per_gt",
        )
    }
    return dict(
        top=report["top"],
        size=size,
        metrics=metrics,
        wallclock=frequency,
        materials=dict(sorted(materials.items())),
        status=closure.get("status"),
        proof=report["formal"]["status"],
        constraints=report.get("constraints", {}).get("status"),
        mapper=report.get("core", {}).get("mapper", report.get("format")),
        bindings=bindings,
    )


def _edge_samples(vectors):
    """Use the last settled low sample, never a neighbouring high-phase update."""
    previous = None
    samples = []
    for drive, output in vectors:
        if not drive or drive[-1] not in "01":
            raise ValueError("invalid clock sample")
        if drive[-1] == "1" and (previous is None or previous[0][-1] == "0"):
            if previous is None or previous[0][:-1] != drive[:-1]:
                raise ValueError("rising edge needs a stable setup sample")
            samples.append((drive[:-1], previous[1], output))
        previous = drive, output
    return samples


def _align_streams(captures, delays):
    offsets = {v["source_cycles"] for v in delays if v}
    if len(offsets) != 1 or [v[0] for v in captures[0]] != [v[0] for v in captures[1]]:
        raise ValueError("stream comparison needs a latency proof and identical captures")
    source = next(iter(offsets))
    first, second = [v["physical_cycles"] if v else source for v in delays]
    inductive = [v for v in delays if v and v.get("scope") == "inductive_register_correspondence"]
    for v in inductive:
        n = v["extra_cycles"]
        phase = "before_rising_edge" if n else "same_cycle"
        if (
            type(n) is not int
            or not 0 <= n <= 16
            or v.get("sample_phase", phase) != phase
            or v.get("first_valid_edge", n) != n
        ):
            raise ValueError("inconsistent retiming sample phase or first valid edge")
    detail = {}
    if any(v["extra_cycles"] for v in inductive):
        # Inductive retiming stores the value observable just BEFORE edge i.
        # A depth-N response exposes that value just AFTER edge i + N - 1.
        # An unmodified or zero-delay side supplies the pre-edge reference.
        for v in delays:
            if v and v.get("scope") != "inductive_register_correspondence":
                raise ValueError("cannot mix pre-edge and post-edge latency contracts")
        depths = [v["extra_cycles"] if v else 0 for v in delays]
        positions = [(max(0, n - 1), 2 if n else 1) for n in depths]
        detail = dict(
            sample_phase="before_rising_edge",
            before_first_valid_edge=depths[0],
            after_first_valid_edge=depths[1],
        )
    else:
        if min(first, second) < 1:
            raise ValueError("too few complete words for pipeline comparison")
        positions = [(first - 1, 2), (second - 1, 2)]
        if inductive and len(inductive) == sum(bool(v) for v in delays):
            detail = dict(
                sample_phase="same_cycle", before_first_valid_edge=0, after_first_valid_edge=0
            )
    count = len(captures[0]) - max(index for index, _ in positions)
    if count < 1:
        raise ValueError("too few complete words for pipeline comparison")
    for i in range(count):
        left, right = (
            rows[i + index][column]
            for rows, (index, column) in zip(captures, positions, strict=True)
        )
        if left != right:
            raise ValueError(f"stream differs after fill for input {i}")
    return dict(
        source_cycles=source,
        before_cycles=first,
        after_cycles=second,
        input_words=len(captures[0]),
        compared_outputs=count,
        **detail,
    )


def _compare_streams(paths, data):
    """Match the original source and the same sampled words across a register move."""
    from rededa import closure

    captures = []
    delays = []
    original = None
    for path, row in zip(paths, data, strict=True):
        folder = Path(path)

        def load(name):
            return redproof._read(folder / name)

        contract = closure.preflight(folder)
        if contract != load("signoff.json"):
            raise ValueError("changed stream comparison source")
        layout = load("layout.json")
        latency = contract.get("pipeline")
        recipe = load("pipeline/source.json") if latency else load("recipe.json")
        signature = (
            row["top"],
            (latency or contract["formal"])["rtl_sha256"],
            row["bindings"]["process.json"],
            row["bindings"]["budget"],
            recipe["parameters"],
            recipe["defines"],
            layout.get("clock"),
            list(layout["inputs"]),
            list(layout["outputs"]),
        )
        if not layout.get("clock") or original is not None and signature != original:
            raise ValueError(
                "stream comparison needs identical original RTL, clocks, interfaces and budgets"
            )
        original = signature
        delays.append(latency)
        captures.append(_edge_samples(load("vectors.json")))
    return _align_streams(captures, delays)


def compare(before, after, *, matched=False, matched_stream=False):
    left, right = (_read(Path(path)) for path in (before, after))
    a, b = left["bindings"], right["bindings"]
    differences = [k for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]
    if left["top"] != right["top"]:
        differences.append("top")
    if matched and (
        differences
        or not a.get("rtl_sha256")
        or not {"input.sv", "process.json", "vectors.json"} <= a.keys()
    ):
        raise ValueError(
            "comparison requires matching RTL, process, stimulus, state and search budget: "
            + ", ".join(differences)
        )
    stream = _compare_streams((before, after), (left, right)) if matched_stream else None
    delta = {
        k: right["metrics"][k] - v if v is not None and right["metrics"][k] is not None else None
        for k, v in left["metrics"].items()
    }
    # Cost scales from different calibrations are not interchangeable.
    if (left["wallclock"] or {}).get("model") != (right["wallclock"] or {}).get("model"):
        for key in ("relative_cost", "work_ms", "cycle_ms", "estimated_hz", "estimated_tps"):
            delta[key] = None
    if (left["wallclock"] or {}).get("period_basis") != (right["wallclock"] or {}).get(
        "period_basis"
    ):
        for key in WALLCLOCK_METRICS:
            delta[key] = None
    changes = {
        key: right["materials"].get(key, 0) - left["materials"].get(key, 0)
        for key in sorted(left["materials"].keys() | right["materials"].keys())
    }
    return dict(
        format="minechip/run-comparison-1",
        before=left,
        after=right,
        delta=delta,
        material_delta={k: v for k, v in changes.items() if v},
        different_inputs=differences,
        **({"stream": stream} if stream is not None else {}),
    )


def render_html(result, destination):
    """Write a standalone, local comparison without embedding paths or source files."""
    from minechip.paths import WEB
    from rededa.export.skin import device

    page = device((WEB / "compare.html").read_text(encoding="utf8"))
    raw = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    raw = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    path = Path(destination)
    if path.suffix.lower() not in {".html", ".htm"}:
        raise ValueError("choose an HTML file for the comparison")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page.replace("__COMPARISON__", raw), encoding="utf8")
    return path


def _number(value, signed=False):
    if value is None:
        return "-"
    if isinstance(value, int):
        return f"{value:+d}" if signed else str(value)
    return format(value, "+.6g" if signed else ".6g")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="minechip compare", description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument(
        "--matched", action="store_true", help="require equal source, process, stimulus and budget"
    )
    parser.add_argument(
        "--matched-stream",
        action="store_true",
        help="replay pipeline proofs and compare rising-edge samples aligned by capture latency",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--html", type=Path, metavar="FILE", help="write a standalone pixel-themed comparison"
    )
    args = parser.parse_args(argv)
    result = compare(
        args.before, args.after, matched=args.matched, matched_stream=args.matched_stream
    )
    if args.html:
        render_html(result, args.html)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    a, b = result["before"], result["after"]

    def row(label, left, right, change=""):
        print(
            f"{label:<26}{str(left if left is not None else '-'):>20}{str(right if right is not None else '-'):>20}{change:>12}"
        )

    row("Metric", "Before", "After", "Delta")
    for key in ("top", "mapper", "size", "status", "proof", "constraints"):
        row(key, a[key], b[key])
    for key, d in result["delta"].items():
        if key in WALLCLOCK_METRICS and not (a["wallclock"] or b["wallclock"]):
            continue
        row(key, _number(a["metrics"][key]), _number(b["metrics"][key]), _number(d, True))
    if a["wallclock"] or b["wallclock"]:
        for key in ("period_basis", "model", "source", "bottleneck"):
            row(key, (a["wallclock"] or {}).get(key), (b["wallclock"] or {}).get(key))
        print("Nominal uses 20 GT/s. A test interval measures sample throughput only.")
        print("Relative cost counts weighted updates per cycle.")
        print(
            "Estimated Hz uses the reference model. Measured Hz requires a full-load run on the test machine."
        )
    for key, d in result["material_delta"].items():
        row(key, a["materials"].get(key, 0), b["materials"].get(key, 0), f"{d:+d}")
    if result.get("stream"):
        s = result["stream"]
        print(
            f"Matched stream | {s['input_words']} captures | {s['compared_outputs']} aligned words | "
            f"{s['before_cycles']} -> {s['after_cycles']} cycles"
        )
        if s.get("sample_phase") == "before_rising_edge":
            print(
                "Sample before the rising edge. First valid edge (0 = unchanged) | "
                f"{s['before_first_valid_edge']} -> {s['after_first_valid_edge']}"
            )
        elif s.get("sample_phase") == "same_cycle":
            print("No added captures. Original output timing is preserved.")
    if result["different_inputs"]:
        label = "Different implementation files" if result.get("stream") else "Different inputs"
        print(label + ": " + ", ".join(result["different_inputs"]))
    return 0
