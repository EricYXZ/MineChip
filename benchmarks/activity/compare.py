"""Audit same-RTL activity traces without launching Minecraft.

The bundled capture is self-contained. No archive member is extracted or
executed. --capture reads a local lab only, --v2 replaces the V2 data in
memory. All comparisons fail closed on a source, placement or port mismatch.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = {
    "full_adder": ("benchOldFA2", 9),
    "add4": ("benchOld_add4", 513),
    "alu": ("benchOld_alu", 65),
    "counter": ("benchOld_counter", 114),
}
BASE = (
    "input.sv",
    "report.json",
    "layout.json",
    "place.mcfunction",
    "test.txt",
    "readback.txt",
    "vectors.json",
    "reloaded.csv",
)
V2 = (
    *BASE,
    "placed.csv",
    "placed_activity.csv",
    "reloaded_activity.csv",
    "reloaded_timing.csv",
    "reloaded_states.csv",
    "reloaded_status.json",
    "audit.json",
)
COUNTERS = ("changes", "dust_changes", "neighbor_calls", "dust_neighbor_calls")
WINDOW = ("max_changes_per_gt", "until_last_change_gt")
HOOKS = ("meter/CountChanges.class", "meter/CountNeighbors.class")
SNAPSHOT = HERE / "evidence.zip"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def text(data):
    return data.decode("utf-8-sig")


def rows(data):
    return list(csv.DictReader(io.StringIO(text(data), newline="")))


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def csv_bytes(records):
    f = io.StringIO(newline="")
    writer = csv.DictWriter(f, fieldnames=records[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return f.getvalue().encode("utf8")


def build_files(folder, generation):
    names = BASE if generation == "v1" else V2
    data = {f: (folder / f).read_bytes() for f in names}
    # Do not publish the absolute path of a local game instance.
    report = json.loads(data["report.json"])
    report["game"].pop("save", None)
    data["report.json"] = encoded(report)
    return data


def collect(root=ROOT):
    """Compare actual historical files before de-duplicating byte-identical data."""
    records = {}
    index = {}
    shared = {}
    for top, (old_name, _) in CASES.items():
        for gen in ("v1", "v2"):
            folder = root / "build" / (top if gen == "v1" else "v2/" + top)
            data = build_files(folder, gen)
            report = json.loads(data["report.json"])
            label = old_name if gen == "v1" else "reloaded_" + report["game"]["lab"]
            lab = root / "build/lab" / label
            # Both tests reload a save. The placement file is intentionally blank.
            blank = (lab / "place.mcfunction").read_bytes()
            require(not blank.strip(), f"{label}: placement during reload")
            data["lab.place.mcfunction"] = blank
            links = {
                "inspect.mcfunction": "place.mcfunction",
                "test.txt": "test.txt",
                "readback.txt": "readback.txt",
                "samples.csv": "reloaded.csv",
            }
            if gen == "v1":
                data["reloaded_activity.csv"] = (lab / "activity.csv").read_bytes()
            else:
                links.update(
                    {
                        "activity.csv": "reloaded_activity.csv",
                        "timing.csv": "reloaded_timing.csv",
                        "states.csv": "reloaded_states.csv",
                        "status.json": "reloaded_status.json",
                    }
                )
            for original, kept in links.items():
                require(
                    (lab / original).read_bytes() == data[kept],
                    f"{top}/{gen}: {label}/{original} does not match {folder / kept}",
                )
            aliases = {
                src: {"member": member, "sha256": sha(data[member])}
                for src, member in links.items()
            }
            classes = {}
            for name in (*HOOKS, "Meter.class", "Probe.class"):
                digest = sha((lab / "classes/eda" / name).read_bytes())
                classes[name] = digest
                if name in HOOKS:
                    require(
                        shared.setdefault(name, digest) == digest,
                        f"measurement hook differs at {label}/{name}",
                    )
            prefix = f"{top}/{gen}"
            index[prefix] = {
                "build": folder.relative_to(root).as_posix(),
                "reload_lab": label,
                "raw_report_sha256": sha((folder / "report.json").read_bytes()),
                "classes_sha256": classes,
                "lab_aliases": aliases,
                "lab_activity_sha256": sha((lab / "activity.csv").read_bytes()),
                "members": {name: sha(content) for name, content in data.items()},
            }
            records[prefix] = data
    return records, index


def snapshot(path, records, index):
    """Write a reproducible ZIP with fixed timestamps and a detached digest."""
    with zipfile.ZipFile(
        path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for prefix, files in records.items():
            for name, content in files.items():
                info = zipfile.ZipInfo(
                    prefix + "/" + name, date_time=(1980, 1, 1, 0, 0, 0)
                )
                archive.writestr(
                    info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
                )
    receipt = {
        "format": "redstoneeda.activity.1",
        "zip_sha256": sha(path.read_bytes()),
        "cases": index,
    }
    path.with_suffix(".json").write_bytes(encoded(receipt))


def load(path):
    receipt = json.loads(path.with_suffix(".json").read_bytes())
    require(receipt["format"] == "redstoneeda.activity.1", "unknown evidence format")
    require(receipt["zip_sha256"] == sha(path.read_bytes()), "ZIP digest mismatch")
    records = {}
    shared = {}
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        require(sum(m.file_size for m in infos) < 32 * 1024 * 1024, "oversized archive")
        require(len(infos) == len(set(archive.namelist())), "duplicate evidence name")
        expected = {
            key + "/" + name
            for key, entry in receipt["cases"].items()
            for name in entry["members"]
        }
        require(set(archive.namelist()) == expected, "archive inventory mismatch")
        for key, entry in receipt["cases"].items():
            data = {name: archive.read(key + "/" + name) for name in entry["members"]}
            require(
                {f: sha(b) for f, b in data.items()} == entry["members"],
                f"{key}: member digest",
            )
            require(
                not data["lab.place.mcfunction"].strip(), f"{key}: reload placement"
            )
            for a in entry["lab_aliases"].values():
                require(sha(data[a["member"]]) == a["sha256"], f"{key}: source alias")
            require(
                sha(data["reloaded_activity.csv"]) == entry["lab_activity_sha256"],
                f"{key}: activity digest",
            )
            for hook in HOOKS:
                digest = entry["classes_sha256"][hook]
                require(
                    shared.setdefault(hook, digest) == digest, f"{key}: different hooks"
                )
            records[key] = data
    return records


STATE = re.compile(r"(?:minecraft:)?([a-z0-9_]+)(?:\[([^\]]*)\])?")
READBACK = re.compile(r"(-?\d+), (-?\d+), (-?\d+) Block\{minecraft:([a-z0-9_]+)\}(.*)")


def block_state(raw):
    m = STATE.match(raw)
    require(m is not None, f"malformed block state {raw[:80]!r}")
    return m[1], dict(item.split("=", 1) for item in (m[2] or "").split(",") if item)


def geometry(data, layout, report):
    """Check every core coordinate and every setblock readback, including signage."""
    commands = {}
    for line in text(data["place.mcfunction"]).splitlines():
        parts = line.split()
        if not parts or parts[0] in ("fill", "#"):
            continue
        require(parts[0] == "setblock", f"unsupported command {parts[0]}")
        loc = tuple(map(int, parts[1:4]))
        require(loc not in commands, f"duplicate placement {loc}")
        commands[loc] = block_state(parts[4])
    observed = {}
    for line in text(data["readback.txt"]).splitlines():
        match = READBACK.fullmatch(line)
        require(match is not None, "invalid readback")
        loc = tuple(map(int, match.groups()[:3]))
        require(loc not in observed, f"duplicate readback {loc}")
        observed[loc] = block_state(match[4] + match[5])
    require(commands.keys() == observed.keys(), "setblock/readback coordinate mismatch")
    for loc, (name, _) in commands.items():
        require(name == observed[loc][0], f"readback material at {loc}")
    blocks = layout["blocks"]
    core = {tuple(row[:3]): block_state(row[3]) for row in blocks}
    require(
        len(core)
        == len(blocks)
        == report["blocks"]
        == report["game"]["blocks_checked"],
        "core block count",
    )
    counts = Counter()
    for loc, (name, props) in core.items():
        require(
            loc in commands and name == commands[loc][0], f"wrong placement at {loc}"
        )
        placed = commands[loc][1]
        if name == "redstone_wire":
            # V1 writes a cross. Minecraft then recomputes the four connections.
            placed = {
                k: v
                for k, v in placed.items()
                if k not in ("north", "east", "south", "west")
            }
        require(placed == props, f"configured properties at {loc}")
        require(
            all(observed[loc][1].get(k) == v for k, v in props.items()),
            f"configured state missing in readback at {loc}",
        )
        counts[name] += 1
    require(counts == report["materials"], "material count mismatch")
    extent = [max(axis) - min(axis) + 1 for axis in zip(*core, strict=True)]
    require(extent == report["size"] == layout["size"], "axis extent mismatch")
    for key, material in (("inputs", "lever"), ("outputs", "redstone_lamp")):
        require(
            all(core[tuple(p)][0] == material for p in layout[key].values()),
            f"bad {key}",
        )
    x, y, z = extent
    return {
        "size": extent,
        "area": x * z,
        "volume": x * y * z,
        "blocks": len(blocks),
        "dust": counts["redstone_wire"],
        "delay_rt": report["delay_rt"],
        "inspected": len(observed),
    }


def ports_and_program(data, layout, report):
    orders = {}
    for line in text(data["test.txt"]).splitlines():
        fields = line.split()
        if fields:
            orders.setdefault(fields[0], []).append(fields[1:])
    for key, tag in (("inputs", "in"), ("outputs", "out")):
        points = [list(map(int, row)) for row in orders[tag]]
        require(points == list(layout[key].values()), f"{key} do not match test.txt")
    require(
        orders["wait"] == [[str(report["period_gt"])]],
        "test period differs from report",
    )
    tests = orders["test"]
    vectors = json.loads(data["vectors.json"])
    require(len(vectors) == report["vectors"], "invalid vector count")
    require(
        [t[:2] for t in tests] == [*vectors, vectors[0]],
        "missing or incorrect zero return",
    )
    require(set(tests[0][0]) == {"0"}, "nonzero initial inputs")
    require(len(orders.get("probe", [])) == len(layout["cells"]), "probe count")
    return tests


def audit(top, gen, data):
    name = f"{top}/{gen}"
    layout = json.loads(data["layout.json"])
    report = json.loads(data["report.json"])
    game = report["game"]
    require(top == report["top"] == layout["top"], "different tops")
    require(
        game.get("status") == "PASS" and game.get("game") == "Java 26.4",
        "world not verified",
    )
    stats = geometry(data, layout, report)
    tests = ports_and_program(data, layout, report)
    sample = rows(data["reloaded.csv"])
    events = rows(data["reloaded_activity.csv"])
    n = CASES[top][1]
    require(len(tests) == len(sample) == len(events) == n, "incomplete vector sequence")
    require(game["vectors_per_run"] == n - (gen == "v1"), "reported sample count")
    if gen == "v2":
        require(
            report["formal"]["status"] == "PROVED" and game["world_graph_match"],
            "V2 proof",
        )
        receipt = json.loads(data["audit.json"])
        require(
            receipt["status"] == "PASS"
            and not receipt["differences"]
            and receipt["blocks_checked"] == stats["blocks"]
            and receipt["physical_graph_sha256"]
            == report["formal"]["physical_graph_sha256"],
            "V2 saved-world evidence",
        )
        status = json.loads(data["reloaded_status.json"])
        require(
            status["status"] == "PASS"
            and status["reload"]
            and status["dynamic"]
            and status["total_vectors"] == n
            and status["commands_placed"] == 0
            and status["inspected_positions"] == stats["inspected"],
            "V2 reloaded status",
        )
        original = rows(data["placed.csv"])
        repeat = rows(data["placed_activity.csv"])
        timing = rows(data["reloaded_timing.csv"])
        states = rows(data["reloaded_states.csv"])
        require(
            len(original) == len(repeat) == len(timing) == len(states) == n,
            "missing V2 records",
        )
    metrics = []
    for j, (test, s, e) in enumerate(zip(tests, sample, events, strict=True)):
        ident = f"{name} vector {j}"
        a, y = test[:2]
        require(
            len(a) == len(layout["inputs"])
            and len(y) == len(layout["outputs"])
            and set(a + y) <= {"0", "1"},
            f"{ident}: invalid bits",
        )
        require(
            (s["inputs"], s["expected"], s["observed"], s["status"])
            == (a, y, y, "PASS"),
            f"{ident}: sample differs from RTL or test.txt",
        )
        require(
            len(s["cell_power_hex"]) == len(layout["cells"])
            and re.fullmatch("[0-9a-fA-F]*", s["cell_power_hex"]),
            f"{ident}: missing probes",
        )
        tick = int(s["tick"])
        require(
            j == 0 or tick > int(sample[j - 1]["tick"]), f"{ident}: non-monotone time"
        )
        require(int(e["vector"]) == j, f"{ident}: activity row out of order")
        m = {key: int(e[key]) for key in (*COUNTERS, *WINDOW)}
        require(
            0 <= m["dust_changes"] <= m["changes"]
            and 0 <= m["dust_neighbor_calls"] <= m["neighbor_calls"]
            and 0 <= m["max_changes_per_gt"] <= m["changes"]
            and (
                m["until_last_change_gt"] >= 0
                if m["changes"]
                else m["until_last_change_gt"] == -1
            ),
            f"{ident}: invalid event counts",
        )
        if gen == "v1":
            require(
                j == 0 or tick - int(sample[j - 1]["tick"]) == report["period_gt"],
                f"{ident}: V1 period",
            )
            require(
                m["until_last_change_gt"] < report["period_gt"], f"{ident}: V1 overrun"
            )
        else:
            require(
                all(
                    s[k] == original[j][k]
                    for k in ("inputs", "expected", "observed", "status")
                ),
                f"{ident}: V2 repeated sample",
            )
            require(
                all(v == repeat[j][k] for k, v in e.items() if k != "server_cpu_ns"),
                f"{ident}: V2 activity differs on second load",
            )
            t = timing[j]
            elapsed = int(t["elapsed_gt"])
            require(
                t["status"] == "PASS"
                and int(t["vector"]) == j
                and int(t["pending_ticks"]) == 0
                and int(t["sample_tick"]) == tick
                and int(t["start_tick"]) + elapsed == tick
                and int(t["changes"]) == m["changes"]
                and int(t["quiet_gt"]) >= status["quiet_ticks"]
                and elapsed >= status["min_ticks"]
                and m["until_last_change_gt"] <= elapsed,
                f"{ident}: incomplete stabilization",
            )
            if len(test) > 2:
                q = states[j]
                require(
                    q["status"] == "PASS"
                    and int(q["vector"]) == j
                    and int(q["tick"]) == tick
                    and q["expected_q"] == q["observed_q"] == test[2],
                    f"{ident}: register state",
                )
        metrics.append(m)
    stats.update({k: sum(m[k] for m in metrics) for k in COUNTERS})
    stats.update({k: max(m[k] for m in metrics) for k in WINDOW})
    if gen == "v2":
        summary = report["activity"]
        require(
            summary["tests"] == n
            and all(summary[k] == stats[k] for k in COUNTERS)
            and summary["peak"] == stats["max_changes_per_gt"]
            and summary["last_change_gt"] == stats["until_last_change_gt"],
            "V2 summary mismatch",
        )
    return stats, sample, metrics, layout


def percent(before, after):
    return f"{(after - before) * 100 / before:.3f}" if before else ""


def compare(records):
    comparisons = []
    traces = []
    for top, (_, count) in CASES.items():
        a, b = (records[f"{top}/{gen}"] for gen in ("v1", "v2"))
        require(a["input.sv"] == b["input.sv"], f"{top}: RTL mismatch")
        first, samples_a, stats_a, old = audit(top, "v1", a)
        second, samples_b, stats_b, new = audit(top, "v2", b)
        require(
            all(list(old[k]) == list(new[k]) for k in ("inputs", "outputs")),
            f"{top}: ordered ports differ",
        )
        for j, (left, right, x, y) in enumerate(
            zip(samples_a, samples_b, stats_a, stats_b, strict=True)
        ):
            require(
                all(
                    left[k] == right[k]
                    for k in ("inputs", "expected", "observed", "status")
                ),
                f"{top}: different test sequence at vector {j}",
            )
            trace = {
                "top": top,
                "vector": j,
                "return_to_zero": int(j == count - 1),
                "inputs": left["inputs"],
                "expected": left["expected"],
                "observed_v1": left["observed"],
                "observed_v2": right["observed"],
            }
            for k in (*COUNTERS, *WINDOW):
                trace[k + "_v1"] = x[k]
                trace[k + "_v2"] = y[k]
            traces.append(trace)
        for k in (*COUNTERS, *WINDOW, "dust", "blocks", "area", "volume", "delay_rt"):
            old_value, new_value = first[k], second[k]
            aggregate = (
                "sum"
                if k in COUNTERS
                else "max"
                if k in WINDOW
                else "estimate"
                if k == "delay_rt"
                else "static"
            )
            diagnostic = k == "delay_rt"
            per_sample = k in (*COUNTERS, *WINDOW)
            comparisons.append(
                {
                    "top": top,
                    "samples": count,
                    "metric": k,
                    "aggregation": aggregate,
                    "v1": old_value,
                    "v2": new_value,
                    "change_pct": "" if diagnostic else percent(old_value, new_value),
                    "v2_higher_rows": sum(
                        v[k] > u[k] for u, v in zip(stats_a, stats_b, strict=True)
                    )
                    if per_sample
                    else "",
                    "v2_lower_rows": sum(
                        v[k] < u[k] for u, v in zip(stats_a, stats_b, strict=True)
                    )
                    if per_sample
                    else "",
                }
            )
    return {"comparison.csv": csv_bytes(comparisons), "trace.csv": csv_bytes(traces)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bundle",
        type=Path,
        default=SNAPSHOT,
        help="ZIP with a same-stem JSON digest file",
    )
    parser.add_argument(
        "--capture",
        type=Path,
        metavar="NEW_ZIP",
        help="capture historical build + lab data to a new ZIP",
    )
    parser.add_argument(
        "--v2", type=Path, help="compare archived V1 to current V2 build directories"
    )
    parser.add_argument("--out", type=Path, help="write comparison.csv and trace.csv")
    parser.add_argument(
        "--check",
        action="store_true",
        help="match the published CSV reports byte for byte",
    )
    args = parser.parse_args()
    if args.capture:
        if args.v2 or args.capture.suffix != ".zip":
            parser.error(
                "--capture requires a .zip destination and the original V2 lab"
            )
        if args.capture.exists() or args.capture.with_suffix(".json").exists():
            parser.error("use a new capture path, existing evidence is preserved")
        records, index = collect()
        compare(records)
        args.capture.parent.mkdir(parents=True, exist_ok=True)
        snapshot(args.capture, records, index)
        args.bundle = args.capture
    records = load(args.bundle)
    if args.v2:
        for top in CASES:
            records[f"{top}/v2"] = build_files(args.v2 / top, "v2")
    results = compare(records)
    if args.check:
        for name, output in results.items():
            require(
                (HERE / name).read_bytes() == output,
                f"derived {name} differs from published results",
            )
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        for name, output in results.items():
            (args.out / name).write_bytes(output)
    for r in rows(results["comparison.csv"]):
        if r["metric"] == "neighbor_calls":
            print(
                f"{r['top']:12s}  n={r['samples']:>3}  neighbor_calls  {r['v1']:>9} -> {r['v2']:>9}  {r['change_pct']}%"
            )
    print("PASS | 4 pairs, 701 aligned samples including zero returns")
    if args.check:
        print("MATCH | comparison.csv and trace.csv")


if __name__ == "__main__":
    main()
