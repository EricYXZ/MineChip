"""Operate a disposable physical Vex Snake board, then audit its observed pins.

The JVM receives terminal coordinates, a timing contract and optional runs of
joystick input. It never receives instruction bytes, state names, a reference
model, expected lamp values or a simulated game. The checker runs separately
after the isolated game has closed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import uuid

from minechip.paths import ROOT
from minechip.play import check_release
from rededa.camera_plan import clocked_plan

PANEL = 16
LIGHTS = PANEL * PANEL
INPUTS = ("reset", "pause", "up", "right", "down", "left", "wrap", "seed")
# Two fruit, four turns, then a turn into the remaining body. The last
# segment exercises a restart. Only lever masks go into the client.
DEFAULT = "22:idle,8:pause,69:idle,14:down,14:right,14:down,14:left,14:up,1:reset,9:idle"
# The key regression sends only a mode flag and an upper bound to Java.
# These *expected observed* segments are private to the offline checker.
KEY_FORMAT = "minechip/snake-keys-1"
KEY_SEGMENTS = "256:wrap,8:wrap,14:down+wrap,1:down+wrap,1:reset+wrap,155:idle,1:reset,24:up"
KEY_EVENTS = [
    "0:wrap", "0:toggle", "263:down", "277:blur", "278:step", "279:reset",
    "280:wrap", "280:toggle", "435:reset", "436:up", "436:toggle", "459:toggle",
]
FILES = (
    "well.json",
    "initial-rom.csv",
    "segments.csv",
    "raw-trace.csv",
    "rom-reads.csv",
    "play-status.json",
)
RAW = "edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed"
SEGMENTS = "segment,first_edge,count,inputs,arm_gt,run_gt,stop_gt,park_gt"


def _need(ok, why):
    if not ok:
        raise ValueError("Snake: " + why)


def _read(file):
    return json.loads(file.read_bytes())


def _sha(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _bits(mask):
    return f"{mask:08b}"[::-1] + "0"


def sequence(text):
    """Decode e.g. 21:idle,14:down,2:pause,9:left+wrap. Durations are board edges."""
    _need(isinstance(text, str) and len(text) <= 8192, "invalid sequence")
    result = []
    for token in text.lower().split(","):
        duration, sep, keys = token.strip().partition(":")
        _need(sep and re.fullmatch(r"[1-9][0-9]{0,3}", duration), "expected EDGES:control")
        labels = keys.split("+") if keys != "idle" else []
        _need(
            len(labels) == len(set(labels)) and set(labels) <= set(INPUTS),
            "use idle or a combination of " + ", ".join(INPUTS),
        )
        mask = sum(1 << INPUTS.index(k) for k in labels)
        _need((mask & 60).bit_count() <= 1, "one direction at a time")
        result.append([int(duration), mask])
    _need(
        len(result) <= 256 and 1 <= sum(s for s, _ in result) <= 4096,
        "use 1..4096 total edges in at most 256 segments",
    )
    return result


def plan(project, *, rate=600, check=False, controls=None, key_check=False):
    """Bind labels to the signed physical contacts. No test vectors leave this process."""
    project = Path(project)
    _need(type(rate) is int and 200 <= rate <= 2400, "choose a rate limit of 200..2400 GT/s")
    _need(check or controls is None, "--sequence requires --check")
    if key_check:
        _need(check and controls is None, "keyboard test requires an isolated, fixed input trial")
    signed = _read(project / "closure.json")
    _need(
        isinstance(signed.get("top"), str)
        and signed.get("status") == "CLOSED"
        and signed.get("lamp_panel", {}).get("size") == [PANEL, PANEL]
        and signed["clock"]["status"] == "PASS",
        "expected an approved 16x16 joystick panel",
    )
    osc = _read(project / "osc.json")
    pins = _read(project / "pin-map.json")["pins"]
    rom = _read(project / "program-rom.json")
    levers = {p["name"]: p["contact"] for p in pins if p["kind"] in ("input", "clock")}
    lights = {p["name"]: p["contact"] for p in pins if p["kind"] == "output"}
    _need(
        set(levers) == {*INPUTS, "clk"}
        and levers["clk"] == osc["clock"]
        and set(lights) == {f"led[{i}]" for i in range(LIGHTS)}
        and [p["contact"] for p in pins if p["kind"] == "run"] == [osc["run"]],
        "unrecognized joystick or display",
    )
    with (project / "test.txt").open(encoding="ascii") as stream:
        states = [list(map(int, line.split()[1:])) for line in stream if line.startswith("state ")]
    _need(
        LIGHTS <= len(states) == len(osc["registers"]) <= 4096
        and len(rom["address_probes"]) == len(rom["address_q"]) == 6
        and len(rom["data_probes"]) == 32,
        "incomplete physical taps",
    )
    steps = sequence(DEFAULT if controls is None else controls) if check else []
    if key_check:
        steps = sequence(KEY_SEGMENTS)
    cfg = dict(
        format=KEY_FORMAT if key_check else "minechip/snake-console-1",
        check=check,
        rate=rate,
        archive=signed["archive_sha256"],
        switches=[levers[k] for k in (*INPUTS, "clk")],
        root=osc["root"],
        run=osc["run"],
        lamps=[lights[f"led[{i}]"] for i in range(LIGHTS)],
        states=states,
        address=rom["address_probes"],
        data=rom["data_probes"],
        wait=signed["timing"]["sample_gt"],
        period=signed["clock"]["period_gt"],
        delay=signed["clock"]["sample_delay_gt"],
        segments=[] if key_check else steps,
        edges=sum(n for n, _ in steps),
    )
    contacts = [
        cfg["run"],
        cfg["root"],
        *cfg["lamps"],
        *cfg["states"],
        *cfg["address"],
        *cfg["data"],
        *cfg["switches"],
    ]
    _need(
        all(len(p) == 3 and all(type(x) is int for x in p) and -64 <= p[1] <= 319 for p in contacts)
        and len(set(map(tuple, contacts))) == len(contacts),
        "overlapping or invalid terminal positions",
    )
    _need(
        cfg["period"] == osc["period_gt"]
        and cfg["delay"] == osc["sampleDelay"]
        and 32 <= cfg["period"] <= 20000
        and cfg["period"] % 2 == 0
        and cfg["period"] // 2 < cfg["delay"] < cfg["period"]
        and 32 <= cfg["wait"] <= 20000,
        "invalid timing contract",
    )
    bound = (cfg["edges"] + 3 * len(steps)) * cfg["period"] + 2 * len(steps) * cfg["wait"]
    _need(2 * bound <= (86400 - 180) * rate, "split this long sequence into shorter trials")
    return cfg


def expected(project, words, actions):
    """Replay the frozen instruction-port reference after observation. All inputs are explicit."""
    from rededa import formal, gold, patterns

    names = [reg["name"] for reg in _read(project / "osc.json")["registers"]]
    pc = [names.index(key) for key in _read(project / "program-rom.json")["address_q"]]
    top = _read(project / "closure.json")["top"]
    module = _read(project / "socket-formal/gold.json")["modules"][top]
    circuit = gold.decode(module, names)
    controls = [circuit.inputs[k] for k in INPUTS]
    data = [circuit.inputs[f"rom_data[{i}]"] for i in range(32)]
    regs = [circuit.state[n] for n in names]
    next_state = [circuit.next_state[n] for n in names]
    display = [regs.index(circuit.outputs[f"led[{i}]"]) for i in range(LIGHTS)]
    _need(
        len(words) == 64
        and len(set(pc)) == 6
        and circuit.clock == "clk"
        and set(circuit.inputs.values()) == set(controls + data),
        "unexpected open CPU interface",
    )
    q = [False] * len(names)

    def address():
        return sum(int(q[i]) << j for j, i in enumerate(pc))

    for action in actions:
        word = words[address()]
        v = {"0": False, "1": True, "x": False, "z": False}
        v.update(zip(regs, q, strict=True))
        v.update((pin, bool(action >> k & 1)) for k, pin in enumerate(controls))
        v.update((pin, bool(word >> k & 1)) for k, pin in enumerate(data))
        for net, op, args in circuit.gates:
            v[net] = formal._gold_gate(patterns.Bool, op, [v[k] for k in args])
        q = [v[k] for k in next_state]
        bits = "".join("1" if value else "0" for value in q)
        # These are post-edge steady-state ROM pins, not a CPU instruction commit.
        a = address()
        yield a, words[a], bits, "".join(bits[i] for i in display)


def _fields(project):
    order = [r["name"] for r in _read(project / "osc.json")["registers"]]
    names = _read(project / "phase/state-map.json")
    fields = {}
    for key, width in (
        ("head", 8),
        ("tail", 8),
        ("food", 8),
        ("span", 5),
        ("trail", 2),
        ("alive", 1),
        ("dead", 1),
        ("won", 1),
        ("growing", 1),
        ("blocked", 1),
    ):
        fields[key] = [
            order.index(names[key if width == 1 else f"{key}[{i}]"]) for i in range(width)
        ]
    return fields


def _csv(folder, name, header, count):
    file = folder / name
    _need(file.stat().st_size <= max(8192, (count + 1) * 5000), "oversized " + name)
    with file.open(encoding="ascii", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        _need(reader.fieldnames == header.split(","), "invalid " + name + " columns")
        rows = list(reader)
    _need(
        len(rows) == count and all(None not in row and None not in row.values() for row in rows),
        "incomplete " + name,
    )
    return rows


def validate(project, evidence, cfg, *, burn=None):
    """Check the segmented clocks, every Q bit, the 16×16 lamps and both ROM probe buses."""
    from rededa.program_readback import readback

    status = _read(evidence / "play-status.json")
    key_check = cfg["format"] == KEY_FORMAT
    segments = sequence(KEY_SEGMENTS) if key_check else cfg["segments"]
    count, period, delay, wait = (cfg[k] for k in ("edges", "period", "delay", "wait"))
    positions = [0, *(mask for _, mask in segments)]
    pulls = sum((old ^ new).bit_count() for old, new in zip(positions, positions[1:]))
    if key_check:
        # PAUSE rises on focus loss, falls on F7, then rises again on F6.
        pulls += 3
        _need(status.get("key_events") == KEY_EVENTS, "missing keyboard events")
    _need(
        cfg["check"]
        and count > 0
        and _read(evidence / "well.json") == cfg
        and status["status"] == "PASS"
        and status["archive_sha256"] == cfg["archive"]
        and status["samples"] == count
        and status["lamp_count"] == LIGHTS
        and status["segments"] == len(segments)
        and status["run_transitions"] == 2 * len(segments)
        and status["switches_written"] == 2 * len(segments) + pulls
        and status["peak_rate_limit"] == cfg["rate"]
        and status["running"] is False
        and status["clock"] is False,
        "incomplete or mismatched observation",
    )
    source = burn or project
    top = _read(project / "closure.json")["top"]
    image = readback(source, archive=source / (top + ".zip"))
    _need(
        image["status"] == image["assembly"] == "PASS"
        and image["archive_sha256"] == cfg["archive"],
        "incorrect saved ROM",
    )
    words = image["words"]
    initial = _csv(evidence, "initial-rom.csv", "sample_gt,address,word", 1)[0]
    _need(
        initial["address"] == "0" and initial["word"] == f"{words[0]:08x}",
        "unexpected initial ROM pins",
    )
    raw = _csv(evidence, "raw-trace.csv", RAW, count)
    reads = _csv(evidence, "rom-reads.csv", "edge,sample_gt,address,word", count)
    times = _csv(evidence, "segments.csv", SEGMENTS, len(segments))
    schedule = []
    parked = 0
    for i, ((n, mask), s) in enumerate(zip(segments, times, strict=True)):
        base = len(schedule)
        arm, on, stop, end = [int(s[k]) for k in ("arm_gt", "run_gt", "stop_gt", "park_gt")]
        first = int(raw[base]["rise_gt"])
        _need(
            s["segment"] == str(i)
            and s["first_edge"] == str(base)
            and s["count"] == str(n)
            and s["inputs"] == _bits(mask)
            and arm >= parked
            and on == arm + wait
            and on < first <= on + period
            and stop == first + (n - 1) * period + period // 2
            and end == stop + period + wait,
            f"invalid timing in segment {i}",
        )
        if i == 0:
            _need(on == int(initial["sample_gt"]), "initial readout must precede the first rise")
        parked = end
        schedule.extend((mask, first + j * period) for j in range(n))
    _need(
        len(schedule) == count and status["tick"] == parked + int(key_check),
        "incorrect total edge count or final drain",
    )
    fields = _fields(project)
    changes = []
    collisions = []
    summary = {
        k: [] for k in ("start", "move", "turn", "growth", "pause", "collision", "reset", "win")
    }
    last = {k: 0 for k in fields}
    previous = "0" * LIGHTS
    decoded = []
    reference = expected(project, words, (mask for mask, _ in schedule))
    for i, (row, bus, (mask, rise), ref) in enumerate(
        zip(raw, reads, schedule, reference, strict=True)
    ):
        addr, word, q, led = ref
        at = rise + delay
        _need(
            row
            == dict(
                edge=str(i),
                rise_gt=str(rise),
                fall_gt=str(rise + period // 2),
                sample_gt=str(at),
                inputs=_bits(mask),
                observed_q=q,
                observed=led,
            )
            and len(q) == len(cfg["states"]),
            f"physical CPU, joystick, lamps or clock mismatch at edge {i + 1}",
        )
        _need(
            bus == dict(edge=str(i), sample_gt=str(at), address=str(addr), word=f"{word:08x}"),
            f"physical instruction ROM differs from PC at edge {i + 1}",
        )
        state = {
            k: sum(int(row["observed_q"][x]) << j for j, x in enumerate(bits))
            for k, bits in fields.items()
        }
        frame = f"{int(led[::-1], 2):0{LIGHTS // 4}x}"
        decoded.append(
            [
                i + 1,
                at,
                mask,
                addr,
                f"{word:08x}",
                frame,
                state["head"],
                state["tail"],
                state["food"],
                state["span"] + 2,
                state["trail"],
                state["alive"],
                state["dead"],
                state["won"],
            ]
        )
        if led != previous:
            changes.append({"edge": i + 1, "led_hex": frame})
        if mask & 1:
            summary["reset"].append(i + 1)
            _need(not state["alive"] and "1" not in led, "reset did not clear board")
        else:
            if state["alive"] and not last["alive"]:
                summary["start"].append(i + 1)
            if last["alive"] and state["head"] != last["head"]:
                summary["move"].append(i + 1)
                if state["trail"] != last["trail"]:
                    summary["turn"].append(i + 1)
            if state["span"] > last["span"] and last["alive"]:
                summary["growth"].append(i + 1)
            if mask & 2 and last["alive"] and not last["growing"]:
                _need(led == previous, "unexpected movement while paused")
                summary["pause"].append(i + 1)
            if state["dead"] and not last["dead"]:
                summary["collision"].append(i + 1)
                collisions.append(
                    dict(
                        edge=i + 1, head=state["head"], cause="wall" if state["blocked"] else "body"
                    )
                )
            if state["won"] and not last["won"]:
                summary["win"].append(i + 1)
        previous, last = led, state
    if key_check:
        _need(
            summary["reset"] == [280, 436]
            and summary["start"] == [7, 286, 442]
            and summary["collision"] == [426]
            and collisions[0]["cause"] == "wall"
            and decoded[277][6] == 136
            and decoded[-1][6] == 102
            and decoded[-1][11] == 1,
            "watchdog continuation, turn, automatic stop or restart failed",
        )
    if burn is None and segments == sequence(DEFAULT):
        _need(
            all(summary[k] for k in ("move", "turn", "growth", "pause", "collision", "reset"))
            and len(summary["start"]) >= 2
            and len(summary["growth"]) >= 2
            and any(c["cause"] == "body" for c in collisions),
            "default snake scenario incomplete",
        )
    report = dict(
        format="minechip/snake-audit-1",
        status="PASS",
        top=top,
        archive_sha256=cfg["archive"],
        hardware_q=len(cfg["states"]),
        lamp_panel=[PANEL, PANEL],
        edges=count,
        period_gt=period,
        segments=segments,
        lever_pulls=status["switches_written"],
        events=summary,
        collisions=collisions,
        changes=changes,
        addresses=sorted({int(r["address"]) for r in reads}),
        program_sha256=image["hex_sha256"],
        files={f: _sha(evidence / f) for f in FILES},
    )
    return report, decoded


def _decoded_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    header = (
        "edge,sample_gt,controls,rom_address,rom_word,lamps_hex,"
        "head,tail,food,length,heading,alive,dead,won"
    )
    writer.writerow(header.split(","))
    writer.writerows(rows)
    return output.getvalue().encode("ascii")


def _save(dest, report, rows):
    (dest / "snake.csv").write_bytes(_decoded_csv(rows))
    report["files"]["snake.csv"] = _sha(dest / "snake.csv")
    (dest / "snake-audit.json").write_bytes((json.dumps(report, indent=2) + "\n").encode("ascii"))


def play(project, *, rate=600, check=False, controls=None, out=None, verify=None, burn=None, key_check=False):
    from rededa import runtime
    from minechip.flash import extract, verify_burn

    project = Path(project).resolve()
    burn = Path(burn).resolve() if burn else None
    check = check or key_check
    _need(out is None or check, "--out requires --check or --key-check")
    if out is not None:
        out = Path(out).absolute()
        _need(
            not out.exists()
            and not out.is_symlink()
            and not out.resolve().is_relative_to(project)
            and not (burn and out.resolve().is_relative_to(burn)),
            "use a new evidence directory outside the signed board",
        )
    signed = check_release(project)
    top = _read(project / "closure.json")["top"]
    if verify is not None:
        evidence = Path(verify).resolve()
        stored = _read(evidence / "well.json")
        rate = stored["rate"]
        controls = ",".join(
            f"{n}:" + ("+".join(k for i, k in enumerate(INPUTS) if mask >> i & 1) or "idle")
            for n, mask in stored["segments"]
        )
        key_check = stored["format"] == KEY_FORMAT
        if key_check:
            controls = None
    _need(not key_check or not burn, "keyboard test requires the factory board")
    config = plan(
        project, rate=rate, check=check or verify is not None, controls=controls, key_check=key_check
    )
    _need(
        signed["top"] == top and signed["archive"]["sha256"] == config["archive"], "release changed"
    )
    if burn:
        report = verify_burn(project, burn)
        _need(
            report["top"] == top and report["archive_sha256"],
            "expected a Snake firmware burned with --world",
        )
        config["archive"] = report["archive_sha256"]
    if verify is None:
        take = "snake_" + uuid.uuid4().hex[:10]
        evidence = ROOT / "build/lab" / take
        with TemporaryDirectory(prefix="minechip-snake-") as temp:
            work = Path(temp)
            archive = (burn or project) / (top + ".zip")
            with archive.open("rb") as stream:
                _need(
                    hashlib.file_digest(stream, "sha256").hexdigest() == config["archive"],
                    "world changed",
                )
                stream.seek(0)
                world = extract(stream, work / "copy", top=top)
            settings = work / "snake.json"
            settings.write_text(json.dumps(config), encoding="utf8")
            command = [
                *runtime.lab_command(),
                "-Take",
                take,
                "-Build",
                str(project),
                "-Reload",
                str(world),
                "-Play",
                str(settings),
            ]
            if check:
                command.append("-WaitForExit")
            print(f"Snake | {take} | {rate} GT/s | {evidence}", flush=True)
            subprocess.run(command, cwd=ROOT, check=True)
    if check or verify is not None:
        report, rows = validate(project, evidence, config, burn=burn)
        if verify is None:
            _save(evidence, report, rows)
            if out is not None:
                out.parent.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=out.parent, prefix=".snake-") as temp:
                    stage = Path(temp) / "audit"
                    stage.mkdir()
                    for name in (*FILES, "snake.csv", "snake-audit.json"):
                        shutil.copyfile(evidence / name, stage / name)
                    stage.rename(out)
                evidence = out
        else:
            report["files"]["snake.csv"] = hashlib.sha256(_decoded_csv(rows)).hexdigest()
            _need(
                _sha(evidence / "snake.csv") == report["files"]["snake.csv"],
                "changed decoded trace",
            )
            _need(report == _read(evidence / "snake-audit.json"), "changed audit")
        print(
            f"PASS | {report['edges']} edges | {len(report['changes'])} lamp updates | {evidence}"
        )
    else:
        print("F6 开始或暂停，方向键转向，F7 单步，F8 复位。输入 /snake help 查看控制说明。")
    return evidence


def snake_plan(scene, spec):
    """Frame the first move and first growth on the signed, unmodified square board.

    Use the release trace only to choose trigger edges. The shot list carries
    camera coordinates and edge numbers, never a framebuffer or switch drive.
    """
    panel = scene["terminals"]["outputs"]
    if len(panel) != 256 or spec.get("inputs") != "0" * 9:
        raise ValueError("snake photos require a 16x16 zero-input board")
    x, y, z = panel[0]["pin"]
    for index, lamp in enumerate(panel):
        row, col = divmod(index, 16)
        if (
            lamp["name"] != f"led[{index}]"
            or tuple(lamp["pin"]) != (x - 2 * col, y - 2 * row, z)
            or lamp["facing"] != "north"
        ):
            raise ValueError("snake photos require the original north-facing lamp order")

    cfg = clocked_plan(scene, spec)
    # The CPU consumes the first fruit before the *next* food write appears
    # on the lamps. Trigger on the visible change, not the MMIO write cycle.
    changes = cfg["views"][2:5]
    counts = [spec["expected"][shot["edge"] - 1]["out"].count("1") for shot in changes]
    if counts != [4, 4, 5]:
        raise ValueError("snake trace lacks the initial body, first move or visible growth")

    # Give forced chunks time to load before RUN. A second view at the same
    # edge is taken while the integrated server is still frozen.
    views = [dict(cfg["views"][0], settleTicks=120, fov=72)]
    for i, change in enumerate(changes):
        views.append(dict(change, fov=65))
        if i != 1:
            edge = change["edge"]
            views.append(
                dict(
                    name=f"console-{edge:05d}",
                    pose=scene["views"]["console"],
                    edge=edge,
                    fov=72,
                    settleTicks=24,
                )
            )
    cfg.update(views=views, renderReadyTicks=6)
    return cfg


def main(argv=None):
    p = argparse.ArgumentParser(prog="minechip snake", description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("--burn", type=Path, help="use a separately burned Snake world on this board")
    p.add_argument(
        "--rate", type=int, default=600, help="maximum 200..2400 GT/s during an active run"
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="run the hidden, bounded lever trial")
    mode.add_argument(
        "--key-check", action="store_true", help="exercise the keyboard control path in a hidden copy"
    )
    mode.add_argument(
        "--verify", type=Path, help="audit existing evidence without starting Minecraft"
    )
    p.add_argument(
        "--sequence",
        dest="controls",
        help="test segments in edges, e.g. 22:idle,14:down,8:left+wrap",
    )
    p.add_argument("--out", type=Path, help="copy checked samples to a new directory after --check")
    args = p.parse_args(argv)
    if args.controls is not None and not args.check:
        p.error("--sequence requires --check")
    play(**vars(args))
    return 0


if __name__ == "__main__":
    main()
