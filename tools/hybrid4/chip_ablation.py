"""Disentangle native binary and Hex storage on matched routed cores.

This experiment is diagnostic only. Neither board replaces the signed
historical denominator. Its manifests are deliberately incompatible with a
production crossover and never carry an admission verdict.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from minechip import direct_socket, verify as verification
from rededa import anvil, program_readback, program_rom
from rededa.export import runtime
from tools.weave3_micro.meter import digest, require

from . import chip_lab as lab, chip_lab_board as boards, chip_lab_raw as raw, lab_io as io

FORMAT = "minechip/hybrid-native-rom-ablation-1"
HEADER = "ablation-header.json"
RESULT = "ablation-result.json"


def _relative(p, origin):
    return [a - b for a, b in zip(p, origin, strict=True)]


def _kind(state):
    return state.removeprefix("minecraft:").partition("[")[0]


def _clock(layout, report, recipe, spec):
    """Recover the Q transfer class for every sink from the extracted CTS."""
    cts = report["cts"]
    period = spec["period_gt"]
    require(
        spec["minPeriod"] == period == spec["maxPeriod"] == spec["pauseTicks"]
        and spec["sampleDelay"] == period - 8
        and spec["half_rt"] == cts["min_half_rt"]
        and period == 4 * spec["half_rt"] == layout["oscillator"]["period_gt"]
        and spec["maxSkew"] == cts["skew_rt"] == 0
        and not recipe["physical"]["half_rt"],
        "non-native clock period, aperture or programmed padding",
    )
    controls = {k: spec[k] for k in ("mode", "capture_gt", "width_gt", "pauseAfter", "inputs")}
    controls["insertion_rt"] = cts["insertion_rt"]
    controls["banks"] = [[p["open_rt"], p["width_rt"]] for p in cts["bank_pulses"]]
    controls["guard_rt"] = cts["guard_rt"]
    paths = report["clock_paths"]
    names = [r["name"] for r in spec["registers"]]
    require(
        len(names) == len(paths) and set(names) == paths.keys() == layout["registers"].keys(),
        "missing or duplicate Q",
    )
    wall = defaultdict(list)
    for x, y, z, state, *_ in layout["blocks"]:
        if _kind(state) == "deepslate_brick_wall":
            wall[x, z].append(y)
    speed = {}
    for name in names:
        path = paths[name]
        height = path.get("wall_height", 0)
        if height:
            x, y, z = path["observer"]
            ys = sorted(wall.pop((x, z), []))
            require(ys == list(range(y + 1, y + height + 1)), "incomplete or aliased Q return wall")
        speed[name] = [
            path.get(k)
            for k in (
                "storage",
                "wall_height",
                "column_height",
                "master_rt",
                "slave_rt",
                "open_rt",
                "close_rt",
            )
        ]
    require(not wall, "unaccounted physical return wall")
    address = layout["program_rom"]["address_q"]
    require(any(paths[q].get("wall_height") for q in address), "no wall-fed address")
    return controls, speed


def _ports(pin_map):
    pins = pin_map["pins"]
    require(
        pin_map["status"] == "PASS"
        and pin_map["contacts"] == len(pins) == len({tuple(p["contact"]) for p in pins})
        and len({(p["name"], p["kind"]) for p in pins}) == len(pins),
        "incomplete or duplicated external contacts",
    )
    return [
        {k: p.get(k) for k in ("name", "kind", "material", "facing", "reaches", "connection")}
        for p in pins
    ]


def _rom(root, pins, blocks, strength, origin):
    """Check real programmable contacts, native extent, image and exit grid."""
    raw_pins = (root / "program-rom.json").read_bytes()
    geo, low, high = program_readback._pins(raw_pins)
    shape = program_rom.Shape.pins(pins)
    require(
        pins == io.read(root / "program-rom.json")
        and shape.strength is strength
        and pins["socket"]
        and pins["direct"]
        and pins["size"] == [shape.span + 1, 7, pins["data_z"][-1] - pins["address_z"][0] + 1]
        and pins["mask_bits"] == shape.contacts
        and len(pins["outputs"]) == len(pins["data_probes"]) == len(pins["rails"]) == shape.width
        and len(pins["address_q"]) == len(pins["address_probes"]) == shape.address_bits,
        "wrong native ROM type, extent or signal count",
    )
    words = program_readback._decode(blocks, geo)
    require(
        shape.hex(words) == (root / "firmware/program.hex").read_bytes(),
        "physical ROM differs from firmware",
    )
    interface = {
        k: pins[k]
        for k in (
            "address_q",
            "address_signals",
            "data_signals",
            "visible_outputs",
            "mask_bits",
        )
    }
    interface["array"] = [shape.depth, shape.width]
    interface["row_pitch"] = [
        z - pins["address_z"][0] for z in (*pins["address_z"], *pins["data_z"])
    ]
    interface["address_pads"] = [
        _relative(p, (pins["x"], pins["y"], pins["address_z"][0])) for p in pins["address_probes"]
    ]
    for k in ("outputs", "data_probes", "rails"):
        interface[k] = [_relative(p, origin) for p in pins[k]]
    return interface, low, high


def _address_routes(layout, blocks):
    """Admit the actual two-bend Q feeders, never a padded matrix or a detour."""
    rom = layout["program_rom"]
    x, y = rom["x"], rom["y"]
    routes = set()
    n = len(rom["address_q"])
    for i, name in enumerate(rom["address_q"]):
        z = rom["address_z"][i]
        reg = layout["registers"][name]
        tx, ty, tz = reg.get("branch", reg.get("feedback", reg["q"]))
        turn = x + 2 * (n - i)
        if ty == y - 4 and _kind(blocks.get((turn + 1, y, tz - 2), "air")) == "repeater":
            tz -= 2
        require(ty in (y, y - 4) and tx > turn > x and tz > z, "non-native address elbow")
        points = [
            *((u, y, z) for u in range(x + 1, turn + 1)),
            *((turn, y, v) for v in range(z + 1, tz + 1)),
            *((u, y, tz) for u in range(turn + 1, tx)),
        ]
        for p in points:
            kind, attrs = anvil._parse(blocks.get(p, "air"))
            require(kind != "air" and p not in routes, "disconnected or shared control bend")
            routes.add(p)
            if kind == "repeater":
                require(
                    attrs.get("delay") == "1"
                    and attrs.get("facing") == ("south" if p[0] == turn else "east"),
                    "retimed address bend",
                )
                support = (p[0], p[1] - 1, p[2])
                require(support in blocks, "unsupported address device")
                routes.add(support)
    return routes


def _materials(layout, blocks, low, high, origin):
    """Compare physical sites in core coordinates, independently locating Q bends."""
    result = {}
    routes = _address_routes(layout, blocks)
    for x, y, z, state, *tags in layout["blocks"]:
        p = (x, y, z)
        if all(a <= v <= b for a, v, b in zip(low, p, high, strict=True)):
            continue
        role = tags[1] if len(tags) > 1 else ""
        if p in routes:
            require(role == "input", "unclassified ROM elbow")
            role = "address"
        require(
            role and role not in ("padding", "filler", "dummy", "decoration"),
            "unclassified or filler site outside ROM",
        )
        result[tuple(_relative(p, origin))] = (_kind(state), role, state)
    return result


def _delta(a, b):
    keys = a.keys() | b.keys()
    changed = sorted(p for p in keys if a.get(p) != b.get(p))
    require(
        all(
            side[p][1] in ("address", "oscillator") for p in changed for side in (a, b) if p in side
        ),
        "non-ROM implementation changed outside Q bends or native oscillator",
    )

    def census(items):
        return dict(sorted(Counter(items).items()))

    def side(blocks):
        return dict(
            materials=census(v[0] for v in blocks.values()),
            differing_materials=census(blocks[p][0] for p in changed if p in blocks),
            differing_roles=census(blocks[p][1] for p in changed if p in blocks),
        )

    return dict(
        shared_sites=len(keys) - len(changed),
        changed_sites=len(changed),
        only_a=len(a.keys() - b.keys()),
        only_b=len(b.keys() - a.keys()),
        differences_sha256=io.sha([[p, a.get(p), b.get(p)] for p in changed]),
        A=side(a),
        B=side(b),
    )


def _view(root, *, strength):
    sign = io.read(root / "signoff.json")
    require(
        all(digest(boards.safe(root, k)) == v for k, v in sign["bindings"].items()),
        "altered signed input",
    )
    layout, report, recipe, spec, pin_map, socket = (
        io.read(root / file)
        for file in (
            "layout.json",
            "report.json",
            "recipe.json",
            "osc.json",
            "pin-map.json",
            "firmware/socket/binding.json",
        )
    )
    direct_socket.check_socket(root, sign)
    proof = report["formal"]
    controls, speed = _clock(layout, report, recipe, spec)
    registers = [v["name"] for v in spec["registers"]]
    ports = _ports(pin_map)
    nout = sum(p["kind"] == "output" for p in ports)
    pins = layout["program_rom"]
    require(
        proof["status"] == socket["status"] == "PROVED"
        and proof["proof_engine"] == "redproof-native"
        and proof["rtl_sha256"] == socket["rtl_sha256"]
        and proof["checked_bits"] == len(registers) + nout
        and proof["state_bits"] == len(registers)
        and proof["output_bits"] == nout
        and socket["checked_bits"] == proof["checked_bits"] + len(pins["address_q"])
        and socket["free_instruction_bits"] == len(pins["data_z"])
        and set(pins["address_q"]) <= set(registers)
        and bool(report.get("strength")) is strength,
        "incomplete closed or open proof endpoints",
    )
    cells = layout["cells"]
    require(cells, "no signed logic cells")
    origin = cells[0]["pos"]
    mobile = {tuple(p): i for i, p in enumerate(pins["address_probes"])}
    sites = []
    for cell in cells:
        pos = tuple(cell["pos"])
        if cell["kind"] == "ROM_ADDRESS":
            require(pos in mobile and cell["bypass"], "displaced address probe")
            # The unextended matrix necessarily shifts this probe by ADC_SPAN.
            relative = ["address", mobile.pop(pos)]
        else:
            relative = _relative(pos, origin)
        sites.append(dict(cell, pos=relative))
    require(not mobile, "missing address cut")
    blocks = {tuple(row[:3]): row[3] for row in layout["blocks"]}
    require(len(blocks) == len(layout["blocks"]) == sign["blocks"], "aliased board location")
    interface, low, high = _rom(root, pins, blocks, strength, origin)
    if report["game"]["status"] == "NOT_RUN":
        n = report["vectors"] + int(report.get("return_to_initial", report["return_to_zero"]))
        report = dict(report, game=dict(report["game"], vectors_per_run=n))
    cases = verification._program(root, report, layout)
    contract = dict(
        top=layout["top"],
        rtl_sha256=proof["rtl_sha256"],
        cpu_sha256=socket["cpu_sha256"],
        program_sha256=socket["program_sha256"],
        cut=socket["projected_address"],
        checked_bits=proof["checked_bits"],
        open_bits=socket["checked_bits"],
        data_bits=socket["free_instruction_bits"],
        registers=registers,
        ports=ports,
        timing=controls,
        speed=speed,
        grid=layout["routing_frame"]["grid"],
        topology=layout["local_routes"]["topology"],
        policy={
            k: recipe["physical"][k]
            for k in (
                "mapper",
                "objective",
                "seed",
                "schedule",
                "clock_source",
                "cts",
                "cycle",
            )
        },
        socket=interface,
        cells=sites,
        expected=spec["expected"],
        manual=cases,
    )
    summary = dict(
        layout_sha256=sign["bindings"]["layout.json"],
        signoff_sha256=digest(root / "signoff.json"),
        blocks=len(blocks),
        period_gt=spec["period_gt"],
        rom_size=pins["size"],
        control_gaps=[
            a[0] - b[0]
            for a, b in zip(
                (layout["registers"][q]["q"] for q in pins["address_q"]),
                pins["address_probes"],
                strict=True,
            )
        ],
        min_half_rt=report["cts"]["min_half_rt"],
        feedback_rt=report["cts"]["feedback_rt"],
        readout_rt=report["cts"]["readout_rt"],
        hold_rt=report["cts"]["min_bank_hold_rt"],
        ring_devices=report["cts"]["source"]["ring_devices"],
        walls={k: v[1] for k, v in speed.items() if v[1]},
    )
    return contract, summary, _materials(layout, blocks, low, high, origin)


def compare(a, b):
    """Read-only preflight. This accepts offline layouts but makes no CLOSED claim."""
    launch = lab._launch_match(Path(a), Path(b))
    left, a_summary, a_blocks = _view(Path(a), strength=False)
    right, b_summary, b_blocks = _view(Path(b), strength=True)
    for key, value in left.items():
        require(value == right[key], f"unmatched ablation {key}")
    width = b_summary["rom_size"][0] - a_summary["rom_size"][0]
    require(
        width > 0
        and all(
            x - y == width
            for x, y in zip(a_summary["control_gaps"], b_summary["control_gaps"], strict=True)
        ),
        "inconsistent ROM control bend",
    )
    return dict(
        format=FORMAT,
        status="MATCHED",
        promotion=False,
        launch_policy=launch,
        top=left["top"],
        rtl_sha256=left["rtl_sha256"],
        cpu_sha256=left["cpu_sha256"],
        program_sha256=left["program_sha256"],
        checked_bits=left["checked_bits"],
        socket_bits=left["open_bits"],
        data_bits=left["data_bits"],
        q=len(left["registers"]),
        ports=len(left["ports"]),
        cells=len(left["cells"]),
        fixed_sites=len(left["cells"]) - len(left["cut"]),
        shifted_address_probes=len(left["cut"]),
        address_shift=width,
        manual=len(left["manual"]),
        signed_edges=len(left["expected"]),
        contracts_sha256={k: io.sha(v) for k, v in left.items()},
        A=a_summary,
        B=b_summary,
        outside_rom=_delta(a_blocks, b_blocks),
    )


def _prepare(stack, folder, a, b, attempts, replay):
    projects, meta, files, worlds, stamps, plans, programs = {}, {}, {}, {}, {}, {}, {}
    path = folder / HEADER
    saved = io.read(path) if replay else None
    tmp = Path(stack.enter_context(TemporaryDirectory(prefix="rom-ablation-")))
    for key, source in (("A", a), ("B", b)):
        receipt = folder / key
        if not replay:
            boards.copy_board(Path(source), receipt)
        projects[key] = stack.enter_context(boards.materialize(receipt))
        files[key] = io.sha(boards.inventory(receipt))
        meta[key] = boards.certificate(projects[key])
    checks = compare(*projects.values())
    # This binds the public workload length and source, never the identity or
    # event count of the binary control, which is a newly fabricated board.
    ref = boards.safe(boards.PUBLISHED / "cold", checks["top"])
    edges, _ = boards.verify_anchor(ref)
    require(
        io.read(ref / "formal/equivalence.json")["rtl_sha256"] == checks["rtl_sha256"],
        "wrong historical workload",
    )
    for key, source in (("A", a), ("B", b)):
        programs[key] = tmp / ("program-" + key)
        plans[key] = raw.sustained_plan(projects[key], programs[key], edges)
        worlds[key] = tmp / ("world-" + key)
        if replay:
            stamps[key] = saved["world_sha256"][key]
            require(re.fullmatch("[0-9a-f]{64}", stamps[key]), "invalid source image digest")
        else:
            stamps[key] = boards.world(Path(source), worlds[key], meta[key])
        io.freeze(folder / f"ablation-plan-{key}.json", plans[key], replay)
    lab._pair(*meta.values(), *plans.values())
    header = dict(
        format=FORMAT,
        mode="diagnostic",
        promotion=False,
        game="Java 26.4",
        selected_utc=saved["selected_utc"] if replay else datetime.now(timezone.utc).isoformat(),
        max_attempts=attempts,
        orders=list(lab.ORDERS),
        max_jitter="1/10",
        edges=edges,
        split=edges // 2,
        files_sha256=files,
        world_sha256=stamps,
        boards=meta,
        comparison=checks,
        plans_sha256={k: digest(folder / f"ablation-plan-{k}.json") for k in "AB"},
    )
    return io.freeze(path, header, replay), projects, programs, worlds, plans


def summarize(header, groups):
    """Return paired measured deltas, never a baseline result or promotion gate."""
    require(
        header["format"] == FORMAT
        and header["mode"] == "diagnostic"
        and header["promotion"] is False
        and header["comparison"]["status"] == "MATCHED",
        "wrong ablation record",
    )
    selected = [g for g in groups if g["valid"]]
    rows = [r for g in groups for r in g["runs"]]
    require(
        [g["order"] for g in selected] == list(lab.ORDERS)
        and len({r["take"] for r in rows}) == len(rows),
        "incomplete crossover or duplicate process",
    )
    previous = raw.utc(header["selected_utc"])
    for row in rows:
        board = header["boards"][row["board"]]
        require(
            previous < raw.utc(row["start_utc"]) < raw.utc(row["end_utc"])
            and row["edges"] == header["edges"]
            and row["period_gt"] == board["period_gt"]
            and row["chunks"] == board["chunks"]
            and board["skew_gt"] == 0,
            "overlapping, altered or truncated ablation take",
        )
        previous = raw.utc(row["end_utc"])
    metrics = {k: lab._metrics(header["boards"][k], selected, k) for k in "AB"}
    a, b = metrics.values()
    return dict(
        format=FORMAT,
        mode="diagnostic",
        promotion=False,
        status="MEASURED" if a["repeatable"] and b["repeatable"] else "NONREPEATABLE",
        metrics=metrics,
        groups=groups,
        first_utc=rows[0]["start_utc"],
        last_utc=rows[-1]["end_utc"],
        adjacent_hz_gains=[gain for group in selected for gain in group["adjacent_hz_gains"]],
        hz_gain=b["hz"] / a["hz"] - 1,
        gt_per_s_gain=b["gt_per_s"] / a["gt_per_s"] - 1,
        calls_gain=b["calls_per_cycle"] / a["calls_per_cycle"] - 1,
        period_delta_gt=b["period_gt"] - a["period_gt"],
        blocks_delta=b["blocks"] - a["blocks"],
    )


def run(folder, *, a=None, b=None, attempts=12, replay=False):
    """Run a distinct matched-control witness or replay it without starting Java."""
    folder = Path(folder)
    if replay:
        require(
            not any((folder / k).exists() for k in ("header.json", "result.json", "failed.json")),
            "foreign or failed crossover",
        )
        saved = io.read(folder / HEADER)
        require(saved["format"] == FORMAT, "not a ROM ablation")
        attempts = saved["max_attempts"]
    else:
        require(
            a is not None and b is not None and runtime.load()["version"] == "26.4",
            "two qualified native chips and Java 26.4 required",
        )
        folder.mkdir(parents=True, exist_ok=False)
    require(type(attempts) is int and 1 <= attempts <= 999, "invalid ablation attempt limit")
    try:
        with ExitStack() as stack:
            head, projects, programs, worlds, plans = _prepare(
                stack, folder, a, b, attempts, replay
            )
            groups = lab._measure(
                head, folder, projects, programs, worlds, plans, replay, tag_prefix="ablation_"
            )
            result = summarize(head, groups)
            result["header_sha256"] = digest(folder / HEADER)
            return io.freeze(folder / RESULT, result, replay)
    except Exception as exc:
        if not replay:
            lab.failed(folder, exc)
        raise


def main(argv=None):
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("compare", "run", "replay"))
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--a", type=Path)
    parser.add_argument("--b", type=Path)
    parser.add_argument("--attempts", type=int, default=12)
    args = parser.parse_args(argv)
    if args.action != "replay" and (args.a is None or args.b is None):
        parser.error("--a native-binary and --b hybrid are required")
    if args.action == "compare":
        print(json.dumps(compare(args.a, args.b), indent=2))
        return
    if not args.folder:
        parser.error("a separate diagnostic directory is required")
    if args.action == "replay" and (args.folder / "failed.json").exists():
        require(not (args.folder / RESULT).exists(), "ambiguous ablation outcome")
        result = lab.verify_failure(args.folder)
    else:
        result = run(
            args.folder, a=args.a, b=args.b, attempts=args.attempts, replay=args.action == "replay"
        )
    print(result["status"], result.get("hz_gain", ""), flush=True)
    if result["status"] != "MEASURED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
