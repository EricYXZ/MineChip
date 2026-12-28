"""Audit the projected Vex board and build a portable, offline lamp/CPU viewer."""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
from pathlib import Path
import re
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling import audit as traces, audit8 as panel, replay as media
from examples.frontend.serv_trace.generate import simulate
from examples.vexriscv import generate, prepare
from examples.vexriscv.observe import INPUTS, LEDS, Observer, require
from examples.vexrom import replay as romboard
from examples.vexrom import socket as flash
from minechip.play import validate_loop
from rededa.rtl import read_design

read = media._manifest
TOP = prepare.TOP


def _sha(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _hex(led):
    require(type(led) is int and 0 <= led < 1 << 128, "invalid lamp word")
    return f"{led:032X}"


def _mapping(project, game, phase, names, top=TOP):
    # An external state map is useful for pre-release layout evaluation only.
    require(phase is None or not game, "--game requires the project's own phase directory")
    folder = Path(phase) if phase else project / "phase"
    pins = folder / "state-map.json"
    require(
        pins.is_file() and not pins.is_symlink() and not folder.is_symlink(),
        "missing or redirected phase/state-map.json",
    )
    mapping = read(pins)
    require(
        isinstance(mapping, dict)
        and len(mapping) == len(names) == len(set(names))
        and set(mapping.values()) == set(names),
        "incomplete phase state bijection",
    )
    details = dict(stateMapSHA256=_sha(pins), bound=False)
    source = folder / "projected.sv"
    socket = top == flash.TOP
    if source.exists() and not socket:
        require(_sha(source) == _sha(project / "input.sv"), "the projected RTL differs")
    if (folder / "binding.json").is_file():
        bound = read(folder / "binding.json")
        files = (
            flash.open_sources()
            if socket
            else romboard.source.sources()
            if top == romboard.TOP
            else prepare.sources()
        )
        require(
            bound["format"] == "minechip/phase-binding-1"
            and bound["status"] == "PROVED"
            and bound["start"] == "all-zero Q"
            and bound["top"] == top
            and bound["defines"] == list(prepare.DEFINES)
            and bound["projected_sha256"] == _sha(source if socket else project / "input.sv")
            and bound["state_map_sha256"] == details["stateMapSHA256"]
            and bound["cover_sha256"] == _sha(folder / "cover.json")
            and bound["sources"] == [{"name": f.name, "sha256": _sha(f)} for f in files]
            and bound["projected_q"] == len(names)
            and bound["inputs"] == (40 if socket else 8)
            and bound["outputs"] == 128
            and bound["original_proof"]["status"]
            == bound["projection_proof"]["status"]
            == "PROVED",
            "phase proof receipt does not match the current CPU, state or board",
        )
        if socket:
            from rededa import open_program, socket_proof

            require(
                bound.get("socket") == open_program.binding(flash.ADDRESS_Q, mapping)
                and "rom" not in bound,
                "wrong open firmware interface",
            )
            _, factory = socket_proof.factory(project, bound)
            require(factory["words"] == list(romboard.source.words()), "incorrect factory program")
            details.update(cpuSHA256=bound["projected_sha256"], freeBits=32)
        elif top == romboard.TOP:
            romboard.check_binding(folder, bound, mapping)
        else:
            require("rom" not in bound, "legacy board has an unexpected ROM binding")
        details.update(
            bound=True,
            phases=bound["phases"],
            loop=bound["loop"],
            fullQ=bound["full_q"],
            bindingSHA256=_sha(folder / "binding.json"),
        )
    return mapping, details


def _board(project, game, phase):
    closure, report, signoff, recipe, spec = [
        read(project / (name + ".json"))
        for name in ("closure", "report", "signoff", "recipe", "osc")
    ]
    top = closure["top"]
    socket = top == flash.TOP
    require(top in (TOP, romboard.TOP, flash.TOP), "expected a VexRiscv board")
    require(
        top == report["top"] == signoff["top"] == recipe["top"]
        and closure["status"] in ("CLOSED", "LAYOUT_PROVED")
        and recipe["power_on"] is True
        and recipe["files"] == (["factory.sv"] if socket else ["projected.sv"])
        and recipe["frontend"] == "native"
        and recipe["auto_edges"] == 94
        and recipe["physical"]["lamp_panel"] == "8x16"
        and closure["lamp_panel"]["size"] == [8, 16]
        and closure["drc"] == closure["lvs"] == closure["timing"]["status"] == "PASS"
        and closure["signoff_sha256"] == _sha(project / "signoff.json"),
        "expected a signed 8x16 VexRiscv layout with zero-Q startup",
    )
    for filename in (
        "input.sv",
        "recipe.json",
        "pin-map.json",
        "osc.json",
        "test.txt",
        "states.json",
        "vectors.json",
    ):
        require(
            signoff["bindings"][filename] == _sha(project / filename),
            f"unsigned or modified {filename}",
        )
    test = (project / "test.txt").read_text(encoding="ascii")
    inputs, pins, pos = panel.panel(read(project / "pin-map.json"), test)
    names = [r["name"] for r in spec["registers"]]
    require(
        len(names) == report["registers"] == report["clocked_bits"]
        and report["formal"]["status"] == closure["formal"]["status"] == "PROVED"
        and report["formal"]["checked_bits"]
        == closure["formal"]["checked_bits"]
        == len(names) + 128
        and report["formal"]["physical_graph_sha256"] == closure["physical_graph_sha256"]
        and report["vectors"] == 48
        and len(spec["expected"]) == 94
        and not spec.get("reset")
        and "resetQ" not in spec
        and spec["inputs"] == "0" * 9
        and spec["run"] == pos["RUN"]
        and spec["clock"] == pos["clk"]
        and spec["period_gt"] == closure["timing"]["oscillator_gt"]
        and report["period_gt"] == closure["timing"]["sample_gt"]
        and report["cts"]["sinks"] == len(names) * 2,
        "wrong clock, sample count or formal scope",
    )
    for key in ("blocks", "size", "timing", "lamp_panel", "physical_graph_sha256", "formal"):
        require(closure[key] == signoff[key], f"closure differs from signoff at {key}")
    mapping, projection = _mapping(project, game, phase, names, top)
    if top in (romboard.TOP, flash.TOP):
        require(projection["bound"] and "phase" in signoff, "missing ROM binding")
    if "phase" in signoff or "phase" in closure:
        # Check every source and both proof transcripts against the receipts.
        # Re-running the full proof search belongs to minechip verify --rtl.
        from rededa.phase_proof import audit_project

        require(phase is None and projection["bound"], "use the published phase proof")
        binding = audit_project(project, recipe, replay=False)
        require(
            binding and binding == closure.get("phase") == signoff.get("phase"),
            "phase receipt differs from signoff",
        )
    if socket:
        from rededa import open_program

        physical = open_program.read_core(project / "phase", top)
        socket_proof = signoff["program_rom"]["socket"]
        require(
            socket_proof["status"] == "PROVED"
            and socket_proof["free_instruction_bits"] == 32
            and socket_proof["cpu_sha256"] == projection["cpuSHA256"]
            and socket_proof["checked_bits"] == len(names) + 128,
            "wrong free-input CPU proof",
        )
    else:
        physical = read_design([project / "input.sv"], top, frontend="native")
    require(
        set(physical.state_bits) == set(names)
        and list(physical.inputs) == ([*INPUTS, *open_program.DATA] if socket else INPUTS)
        and list(physical.outputs) == LEDS
        and physical.clock == "clk"
        and set(LEDS) <= mapping.keys()
        and all(physical.outputs[k] == physical.state_bits[mapping[k]] for k in LEDS),
        "wrong projected RTL or lamp mapping",
    )
    loads = []
    if game:
        require(
            closure["status"] == "CLOSED"
            and report["game"]["status"] == closure["game"] == "PASS"
            and closure["clock"]["register_bits"] == len(names)
            and closure["clock"]["output_bits"] == 128
            and closure["archive_sha256"] == _sha(project / (top + ".zip")),
            "game evidence needs the verified world and all state observations",
        )
        loads = report["game"]["runs"]
        require(
            loads
            and len(set(loads)) == len(loads) == closure["loads"]
            and closure["sampled_vectors"] == 48 * len(loads),
            "game load or sample totals differ",
        )
    board = dict(
        positions=pos,
        blocks=closure["blocks"],
        size=closure["size"],
        sampleGT=closure["timing"]["sample_gt"],
        periodGT=spec["period_gt"],
        delayGT=spec["sampleDelay"],
        cts=recipe["physical"]["cts"],
        skewRT=report["cts"]["skew_rt"],
        clockSinks=report["cts"]["sinks"],
        registers=len(names),
        projected=projection,
        status="CLOSED" if game else "LAYOUT_PROVED",
        loads=loads,
        archive=closure.get("archive_sha256") if game else None,
    )
    if top in (romboard.TOP, flash.TOP):
        board["rom"] = romboard.physical(project, signoff, mapping)
        require(
            signoff.get("program_rom") == closure.get("program_rom"),
            "program ROM receipt differs from signoff",
        )
    return dict(
        board=board,
        test=test,
        pinNames=pins,
        inputs=inputs,
        names=names,
        map=mapping,
        graph=physical,
        spec=spec,
        closure=closure,
    )


def _project(rows, summary, ctx):
    """Bind full named Q to the projected RTL and re-evaluate its D for every edge."""
    physical = ctx["graph"]
    by_name = {name: i for i, name in enumerate(summary["q_order"])}
    mapped = ctx["map"]
    require(set(mapped) <= by_name.keys(), "unknown full-core Q in state map")
    if ctx["board"]["projected"]["bound"]:
        require(ctx["board"]["projected"]["fullQ"] == len(by_name), "full Q count differs")
    index = {new: by_name[old] for old, new in mapped.items()}
    ids = [index[k] for k in physical.state_bits]
    projected = []
    for row in rows:
        before, after = ["".join(row[key][i] for i in ids) for key in ("q_before", "q_after")]
        require(
            simulate(physical, row["input_bits"] + row.get("rom_bits", ""), before)
            == (row["before_bits"], after),
            f"projected RTL does not match the original CPU at edge {row['edge'] + 1}",
        )
        projected.append(dict(row, q_before=before, q_after=after))
    return projected, dict(summary, q_order=list(physical.state_bits))


def _trace(summary, rows):
    # Every 128-bit value is text before it crosses the JSON boundary.
    samples = [
        [
            _hex(int(row["expected_bits"][::-1], 2)),
            sum(a != b for a, b in zip(row["q_before"], row["q_after"], strict=True)),
            int(row["input_bits"][::-1], 2),
        ]
        for row in rows
    ]
    return dict(
        tiles=summary["patches"] or generate.DEFAULT,
        samples=samples,
        observed={},
        fetches=summary["fetches"],
        retired=summary["retired"],
        rf=summary["rf"],
        writes=[
            {k: w[k] for k in ("edge", "address", "data", "byte_en", "led_hex", "cleared")}
            for w in summary["writes"]
        ],
        digest=summary["log_sha256"],
        fourState=summary["upstream_recording"],
    )


def _console(project, console, closure, run):
    folder = Path(console)
    status = read(folder / "play-status.json")
    require(
        status.get("status") == "PASS"
        and status.get("running") is False
        and status.get("clock") is False
        and status.get("samples") == 93
        and status["world_sha256"] == closure["archive_sha256"],
        "programmed console requires a complete parked 93-sample trial of this archive",
    )
    changes = validate_loop(project, folder, status)
    path = folder / "player-lamps.csv"
    count = 0
    for edge, row in enumerate(traces.records(path), 5):
        lamp = int(row["led_hex"], 16)
        require(
            _hex(lamp) == run["samples"][edge][0], f"console differs from CPU at edge {edge + 1}"
        )
        if edge in run["observed"]:
            require(run["observed"][edge][0] == lamp, "manual and console readings differ")
        else:
            run["observed"][edge] = [lamp, int(row["sample_gt"]), "console"]
            count += 1
    require(count == 82 and changes == 32, "incomplete programmed lamp coverage")
    return dict(samples=93, additional=count, changes=changes, sha256=_sha(path))


def _first_run(project, ctx, rows, summary, run, game):
    report = traces._automatic(project, ctx["spec"], summary, rows, ctx["pinNames"], game, False)
    frames = report["frames"]
    require(
        len(frames) == 32 and frames[30]["cleared"] and frames[0]["led"] == frames[-1]["led"],
        "incomplete VexRiscv restart",
    )
    for frame in frames:
        frame["led_hex"] = _hex(frame["led"])
    if game:
        for i, row in enumerate(traces.records(project / "run-trace.csv")):
            lamps = int(traces.ordered(row["observed"], ctx["pinNames"], LEDS)[::-1], 2)
            run["observed"][i] = [lamps, int(row["sample_gt"]), "clock"]
        media._camera_samples(project, ctx["closure"], ctx["spec"], run, ctx["pinNames"])
        if "rom" in run:
            report["rom"] = romboard.observed(project, ctx["names"], ctx["board"]["rom"], run)
            receipt = ctx["closure"]["clock"].get("program_rom")
            require(
                receipt
                and all(
                    receipt.get(k) == report["rom"][k]
                    for k in ("status", "samples", "addresses", "program_sha256")
                ),
                "clock report and physical ROM observations differ",
            )
    return report


def _second_run(project, ctx, rows, summary, run, console):
    loads = ctx["board"]["loads"]
    report = traces._manual(
        project,
        ctx["test"],
        summary,
        rows[:16],
        ctx["inputs"],
        ctx["pinNames"],
        ctx["names"],
        loads,
    )
    require(
        len(report["frames"]) == 1
        and report["frames"][0]["edge"] == 15
        and report["frames"][0]["led"] == 0xF0C,
        "missing the first reprogrammed image",
    )
    if loads:
        for i, sample in enumerate(traces.records(project / (loads[-1] + ".csv"))[1::3]):
            led = int(traces.ordered(sample["observed"], ctx["pinNames"], LEDS)[::-1], 2)
            run["observed"][i] = [led, int(sample["tick"]), "manual"]
    if console:
        report["console"] = _console(project, console, ctx["closure"], run)
    return report


def _burn_game(folder, ctx, summary, rows, run, installed):
    """Every programmed-world sample must agree with the unchanged routed CPU."""
    clock = traces.records(folder / "run-trace.csv")
    raw = traces.records(folder / "raw-trace.csv")
    boot = traces.records(folder / "initial-rom.csv")
    live = read(folder / "play-status.json")
    receipt = read(folder / "flash.json")["game"]
    period = ctx["spec"]["period_gt"]
    require(
        len(clock) == len(rows) == len(raw) == live["samples"] == receipt["edges"]
        and receipt["status"] == "PASS"
        and receipt["mode"] == "blind-run-only"
        and live["status"] == "PASS"
        and live["run_transitions"] == 2
        and live["archive_sha256"] == run["burn"]["archive"]
        and receipt["raw_samples_sha256"] == _sha(folder / "raw-trace.csv")
        and receipt["rom_reads_sha256"] == _sha(folder / "rom-reads.csv")
        and len(boot) == 1
        and boot[0]["address"] == "0"
        and boot[0]["word"] == installed["words"][0] == receipt["first_word"]
        and int(boot[0]["sample_gt"]) < int(clock[0]["rise_gt"]),
        "incomplete programmed world clock log or wrong original samples",
    )
    previous = None
    changes = []
    last = "0" * 128
    for i, (sample, edge) in enumerate(zip(clock, rows, strict=True)):
        at = int(sample["sample_gt"])
        rise = int(sample["rise_gt"])
        expected = traces._sample(edge, summary, ctx["names"], ctx["pinNames"])
        require(
            sample["edge"] == str(i)
            and sample["status"] == "PASS"
            and sample["segment"] == "run"
            and sample["period_gt"] == (str(period) if i else "")
            and sample["high_gt"] == str(period // 2)
            and sample["low_gt"] == (str(period // 2) if i else "")
            and sample["run"] == str(int(i + 1 < len(clock)))
            and sample["clock"] == sample["root"] == "0"
            and sample["observed_q"] == sample["expected_q"] == expected["q"]
            and sample["observed"] == sample["expected"] == expected["out"]
            and sample["inputs"] == "0" * 9
            and raw[i]
            == {
                k: sample[k]
                for k in (
                    "edge",
                    "rise_gt",
                    "fall_gt",
                    "sample_gt",
                    "inputs",
                    "observed_q",
                    "observed",
                )
            }
            and int(sample["fall_gt"]) - rise == period // 2
            and at - rise == ctx["spec"]["sampleDelay"]
            and (previous is None or rise == previous + period),
            f"burned CPU or clock differs at edge {i + 1}",
        )
        previous = rise
        run["observed"][i] = [int(edge["expected_bits"][::-1], 2), at, "clock"]
        if last != edge["expected_bits"]:
            changes.append(dict(edge=i + 1, led_hex=f"{run['observed'][i][0]:032x}"))
        last = edge["expected_bits"]
    result = romboard.observed(folder, ctx["names"], installed, run, count=len(clock))
    require(
        receipt["addresses"] == result["addresses"]
        and receipt["changes"] == changes
        and receipt["updates"] == len(changes)
        and receipt["register_bits"] == len(ctx["names"])
        and receipt["clock_gt"] == ctx["spec"]["period_gt"],
        "burned game evidence summary differs",
    )
    return result


def _burn(project, ctx, folder, observer, temp, game):
    from examples.vexrom import flash_trace

    firmware, info, receipt = romboard.replacement(project, folder, ctx)
    summary = flash_trace.generate(temp, observer=observer, image=firmware, count=receipt["edges"])
    raw = read(temp / "edges.json")
    projected, mapped = _project(raw, summary, ctx)
    run = _trace(mapped, projected)
    run["tiles"] = [(firmware.words[k] >> 20) & 255 for k in (0, 16)]
    run["firmware"] = info
    run["rom"] = romboard.bus(summary, raw, firmware.words)
    run["burn"] = receipt
    receipt.update(
        fetches=len(summary["fetches"]),
        retired=len(summary["retired"]),
        writes=len(summary["writes"]),
        logSHA256=summary["log_sha256"],
    )
    if game and receipt["verified"]:
        installed = dict(ctx["board"]["rom"], words=info["words"], torches=info["ones"])
        receipt["romReadback"] = _burn_game(folder, ctx, mapped, projected, run, installed)
    return run, receipt


def _data(*, project=None, game=False, console=None, frames=None, phase=None, rom=False, burn=None):
    require(project is not None or not (game or phase), "game and phase require --project")
    require(game or not (console or frames), "console and frames require --game")
    require(not (game and phase), "--game requires the project's own phase directory")
    require(not burn or project, "--burn requires a signed --project")
    project = Path(project) if project else None
    ctx = _board(project, game, phase) if project else None
    board = ctx["board"] if ctx else {}
    top = ctx["closure"]["top"] if ctx else romboard.TOP if rom else TOP
    require(not burn or top == flash.TOP, "--burn requires a vex_flash8 project")
    if top == flash.TOP:
        from examples.vexrom import flash_trace as engine

        BoardObserver = engine.Observer
    elif top == romboard.TOP:
        from examples.vexrom import generate as engine
        from examples.vexrom.observe import Observer as BoardObserver
    else:
        engine, BoardObserver = generate, Observer
    observer = BoardObserver()
    report = dict(
        status="PASS",
        top=top,
        mode="game" if game else "layout" if ctx else "native",
        full_q=len(observer.graph.state_bits),
        retained_q=board.get("registers"),
        state_bits=board.get("registers", len(observer.graph.state_bits)),
        lamps=128,
        board=board,
        period_gt=board.get("periodGT"),
        revision=prepare.REVISION,
    )
    runs = []
    with tempfile.TemporaryDirectory(prefix="vex-view-") as temp:
        for i, patches in enumerate((None, generate.PATCHED)):
            folder = Path(temp) / str(i)
            summary = engine.generate(folder, patches=patches, observer=observer)
            rows = read(folder / "edges.json")
            payload = romboard.bus(summary, rows) if top in (romboard.TOP, flash.TOP) else None
            require(
                summary["upstream_recording"] and len(rows) == (98 if i else 94),
                "wrong original CPU run",
            )
            if ctx:
                rows, summary = _project(rows, summary, ctx)
            run = _trace(summary, rows)
            if payload:
                run["rom"] = payload
            if ctx:
                if i:
                    report["manual"] = _second_run(project, ctx, rows, summary, run, console)
                else:
                    report["automatic"] = _first_run(project, ctx, rows, summary, run, game)
            runs.append(run)
        if burn:
            third, receipt = _burn(project, ctx, Path(burn), observer, Path(temp) / "burn", game)
            runs.append(third)
            report["burn"] = receipt
    data = dict(
        version=1,
        top=top,
        revision=prepare.REVISION,
        fullQ=report["full_q"],
        board=board,
        runs=runs,
    )
    if top in (romboard.TOP, flash.TOP):
        data["rom"] = romboard.image()
        report["program_sha256"] = data["rom"]["hexSHA256"]
        if report.get("automatic", {}).get("rom"):
            board["romReadback"] = report["automatic"]["rom"]
    if frames:
        data["camera"], data["embeddedPNG"] = media._capture(
            project, frames, ctx["closure"], ctx["spec"], runs[0], ctx["pinNames"]
        )
        for item in data["camera"]["entries"]:
            if item["edge"]:
                item["led"] = _hex(item["led"])
    for run in runs:
        for row in run["observed"].values():
            row[0] = _hex(row[0])
    if report.get("manual", {}).get("console"):
        board["console"] = report["manual"]["console"]
    return data, report


def dataset(**kwargs):
    return _data(**kwargs)[0]


def audit(project, *, game=False, console=None, phase=None, burn=None):
    """Compare two new Vex runs to every retained Q and all available game samples."""
    return _data(project=project, game=game, console=console, phase=phase, burn=burn)[1]


def _parts(data):
    """Keep large screenshots outside parsed JSON. The result needs no server."""
    text = (HERE / "replay.html").read_text(encoding="utf8")
    web = media.WEB
    values = {
        "@@GEIST@@": base64.b64encode((web / "Geist.woff2").read_bytes()).decode("ascii"),
        "@@LICENSE@@": html.escape((web / "Geist-LICENSE.txt").read_text(encoding="utf8")),
        "@@MARK@@": (web / "minechip-mark.svg").read_text(encoding="utf8"),
    }
    for token, value in values.items():
        require(text.count(token) == 1, "invalid viewer resource marker")
        text = text.replace(token, value)
    meta = {k: v for k, v in data.items() if k != "embeddedPNG"}
    payload = json.dumps(meta, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    require(text.count("@@DATA@@") == text.count("@@PHOTOS@@") == 1, "invalid data marker")
    before, after = text.split("@@PHOTOS@@")
    yield before.replace("@@DATA@@", payload)
    for i, encoded in enumerate(data.get("embeddedPNG", ())):
        require(re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", encoded), "invalid inline image")
        yield f'<script type="text/plain" id="png-{i}">'
        yield encoded
        yield "</script>\n"
    yield after


def render(data):
    return "".join(_parts(data))


def write_page(out, data):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", newline="\n", dir=out.parent, delete=False
    ) as stream:
        temp = Path(stream.name)
        try:
            stream.writelines(_parts(data))
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(out)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--burn", type=Path, help="verified firmware replacement directory for vex_flash8"
    )
    parser.add_argument("--project", type=Path)
    parser.add_argument(
        "--game", action="store_true", help="require a CLOSED archive and all game samples"
    )
    parser.add_argument(
        "--phase", type=Path, help="external projection folder for a pre-release layout only"
    )
    parser.add_argument(
        "--console", type=Path, help="programmed console trial with 93 measured lamp words"
    )
    parser.add_argument(
        "--frames", type=Path, help="complete camera album from the same game archive"
    )
    parser.add_argument("--audit-out", type=Path, help="write the CPU audit as a new JSON file")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.suffix.lower() != ".html" or args.out.resolve() == (HERE / "replay.html").resolve():
        parser.error("choose a separate HTML file")
    if args.audit_out and (args.audit_out.exists() or args.audit_out.suffix.lower() != ".json"):
        parser.error("choose a new audit JSON file")
    for target in (args.out, args.audit_out):
        for source in (args.project, args.phase, args.console, args.frames, args.burn):
            if target and source and target.resolve().is_relative_to(source.resolve()):
                parser.error("write outside the project and evidence folders")
    data, report = _data(
        rom=True,
        burn=args.burn,
        project=args.project,
        game=args.game,
        phase=args.phase,
        console=args.console,
        frames=args.frames,
    )
    write_page(args.out, data)
    if args.audit_out:
        args.audit_out.parent.mkdir(parents=True, exist_ok=True)
        with args.audit_out.open("x", encoding="utf8") as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
    print(
        data["top"],
        report["mode"],
        "| RTL",
        [len(t["samples"]) for t in data["runs"]],
        "| measured",
        [len(t["observed"]) for t in data["runs"]],
        "| Q",
        report["state_bits"],
        "| photos",
        len(data.get("embeddedPNG", ())),
        "|",
        args.out,
    )


if __name__ == "__main__":
    main()
