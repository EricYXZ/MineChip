"""Read-only, architecture-level verification of the MineChip march_bist board."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import re
import subprocess
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from ..source_binding import signed_example
from .triple_trace import bits, require, verify_take

TOP = "march_bist"
SOURCE = Path(__file__).resolve().parent / "rtl" / f"{TOP}.sv"
PINS = ("reset", "fault", "clk")
LED = tuple(f"led[{i}]" for i in range(8))
CONTROL = ("step[0]", "step[1]", "step[2]", "step[3]", "inverted")
RAM = tuple(f"mem[{i}][{j}]" for i in range(8) for j in range(4))
STATE = RAM + CONTROL + LED
# Explicit row oracle. No dependence on the SV parity expression or layout.
TAGS = (0xA, 3, 0, 9, 6, 0xF, 0xC, 5)
INVERSE = tuple(15 - value for value in TAGS)
TAPE = tuple(
    (read, row, word, 32 * polarity + 16 * read + (word & 8) + row)
    for polarity, words in enumerate((TAGS, INVERSE))
    for read in (False, True)
    for row, word in enumerate(words)
)


@dataclass(frozen=True)
class State:
    words: tuple[int, ...] = (0,) * 8
    phase: int = 0
    led: int = 0

    def edge(self, reset=0, fault=0):
        if reset:
            return State(self.words)
        read, row, word, lamps = TAPE[self.phase]
        data = list(self.words)
        if not read:
            data[row] = word
        if self.led & 128 or (read and data[row] ^ fault != word):
            lamps += 128
        elif self.led & 64 or (read and row == 7):
            lamps += 64
        return State(tuple(data), (self.phase + 1) % 32, lamps)

    def sample(self, drive):
        lamps = bits(self.led, 8)
        return (
            drive,
            lamps,
            "".join(bits(x, 4) for x in self.words) + bits(self.phase, 5) + lamps,
        )


def execute(actions):
    """Data is stable from setup through falling clock. Start with all Q low."""
    state = State()
    result = [state.sample("000")]
    for reset, fault in actions:
        pair = f"{reset}{fault}"
        result.append(state.sample(pair + "0"))
        state = state.edge(reset, fault)
        result.extend(state.sample(pair + clock) for clock in "10")
    result.append(state.sample("000"))
    return result


def programs():
    """Reproduce the shipped stimulus independently of the compiled vectors."""
    rng = random.Random(2604)
    manual = execute((int(i in (0, 63)), rng.getrandbits(2) >> 1) for i in range(64))
    rng = random.Random(2604)
    held = State(INVERSE)
    require(manual[-1] == held.sample("000"), "unexpected SRAM after the final reset")
    cold = [
        manual[-1],
        *(held.sample(bits(rng.getrandbits(2), 2) + "0") for _ in range(32)),
        manual[-1],
    ]
    ring = execute([(0, 0)] * 24)
    return manual, cold, ring


def specification():
    """A one-hot 32-action lookup table for the arbitrary-state RTL miter."""
    nodes = {}

    def gate(op, *args):
        key = len(nodes) + 1
        nodes[key] = op, args
        return key

    q = {k: gate("STATE") for k in STATE}
    reset, fault = gate("IN"), gate("IN")

    def match(word, value):
        return gate("AND", *(v if value >> i & 1 else -v for i, v in enumerate(word)))

    select = [match([q[k] for k in CONTROL], i) for i in range(32)]
    bad = [q["led[7]"]]
    d = {}
    for row, tag in enumerate(TAGS):
        names = RAM[row * 4 : row * 4 + 4]
        observed = [q[k] for k in names]
        observed[0] = gate("XOR", observed[0], fault)
        for base, target in ((8, tag), (24, INVERSE[row])):
            bad.append(gate("AND", select[base + row], -match(observed, target)))
        write = gate("AND", -reset, gate("OR", select[row], select[row + 16]))
        for bit, name in enumerate(names):
            value = select[row if tag >> bit & 1 else row + 16]
            d[name] = gate("MUX", q[name], value, write)
    error = gate("OR", *bad)
    passed = gate("AND", -error, gate("OR", q["led[6]"], select[15], select[31]))
    # Index the combined phase and six nonsticky lamp bits by the old phase.
    table = [((i + 1) % 32) + 32 * op[3] for i, op in enumerate(TAPE)]
    for bit, key in enumerate(CONTROL + LED[:6]):
        value = gate("OR", *(s for s, word in zip(select, table) if word >> bit & 1))
        d[key] = gate("AND", -reset, value)
    d[LED[6]] = gate("AND", -reset, passed)
    d[LED[7]] = gate("AND", -reset, error)
    return {
        "inputs": {"reset": reset, "fault": fault},
        "outputs": {k: q[k] for k in LED},
        "state": q,
        "next": d,
        "clock": "clk",
        "nodes": nodes,
    }


def prove(source=SOURCE):
    from rededa.formal import prove as miter

    with tempfile.TemporaryDirectory(prefix="minechip-bist-proof-") as tmp:
        proof = miter(source, TOP, specification(), Path(tmp))
    require(
        proof["status"] == "PROVED",
        f"architecture miter {proof['status']} {proof.get('reason', '')}",
    )
    require(
        proof["checked_bits"] == 53 and proof["symbolic_variables"] == 47,
        "incomplete miter",
    )
    return {
        k: proof[k]
        for k in ("status", "checked_bits", "state_bits", "symbolic_variables")
    }


def simulate(source=SOURCE):
    """Drive the bare RTL. Set Q to the world's cold state once per trial."""
    manual, cold, ring = programs()
    directed = execute([(0, 0)] * 24 + [(0, 1), (0, 0), (1, 1)])
    runs = [manual + cold, ring, directed]
    probes = ",".join("dut." + k for k in reversed(STATE))
    bench = f"""module bench;
    reg [2:0] pins;
    wire [7:0] led;
    march_bist dut(.reset(pins[2]),.fault(pins[1]),.clk(pins[0]),.led(led));
    wire [44:0] state_bits={{{probes}}};
    integer i,fd,n;
    initial begin
        pins=0;
        #1;
        dut.step=0;dut.led=0;dut.inverted=0;
        for(i=0;i<8;i=i+1) dut.mem[i]=0;
        fd=$fopen("switches.txt","r");
        while (!$feof(fd)) begin
            n=$fscanf(fd,"%b",pins);
            if(n==1) begin #1; $display("%b %b %b",pins,led,state_bits); end
        end
        $fclose(fd);
    end
endmodule
"""
    with tempfile.TemporaryDirectory(prefix="minechip-bist-sim-") as tmp:
        work = Path(tmp)
        (work / "dut.sv").write_bytes(Path(source).read_bytes())
        (work / "bench.sv").write_text(bench, encoding="ascii")
        subprocess.run(
            [
                "iverilog",
                "-g2012",
                "-s",
                "bench",
                "-o",
                "test.vvp",
                "dut.sv",
                "bench.sv",
            ],
            cwd=tmp,
            check=True,
            timeout=60,
        )
        for trial, rows in enumerate(runs):
            (work / "switches.txt").write_text(
                "".join(d + "\n" for d, _, _ in rows), encoding="ascii"
            )
            log = subprocess.run(
                ["vvp", "test.vvp"],
                cwd=tmp,
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            ).stdout.splitlines()
            require(len(log) == len(rows), "incomplete Icarus run")
            for i, (line, (d, y, q)) in enumerate(zip(log, rows, strict=True)):
                require(
                    line.split() == [d, y[::-1], q[::-1]],
                    f"Icarus mismatch in trial {trial}, sample {i}",
                )
    return {"status": "PASS", "samples": sum(map(len, runs)), "trials": len(runs)}


def _load(p):
    return json.loads(p.read_bytes())


def _script(path, layout, rows):
    controls = defaultdict(list)
    for line in path.read_text(encoding="utf8").splitlines():
        key, *values = line.split()
        controls[key].append(values)
    for key, coords in (
        ("in", layout["inputs"].values()),
        ("clock", [layout["inputs"]["clk"]]),
        ("out", layout["outputs"].values()),
        ("state", [layout["registers"][k]["q"] for k in STATE]),
    ):
        require(
            controls[key] == [list(map(str, pt)) for pt in coords],
            f"wrong {key} probe order",
        )
    require(
        controls["test"] == [list(s) for s in rows], "probe script and oracle disagree"
    )


def _binding(out, layout, report):
    graph = _load(out / "physical.json")
    proof = report["formal"]
    src = signed_example(out, SOURCE, "different BIST source")
    require(report["top"] == layout["top"] == TOP, "different BIST source")
    require(
        graph["clock"] == layout["clock"] == "clk"
        and tuple(graph["inputs"]) == PINS[:-1]
        and tuple(layout["inputs"]) == PINS
        and tuple(graph["outputs"]) == tuple(layout["outputs"]) == LED
        and tuple(graph["state"]) == tuple(layout["registers"]) == STATE
        and graph["next"].keys() == graph["state"].keys(),
        "wrong BIST interface",
    )
    fields = [graph[k] for k in ("inputs", "outputs", "state", "next", "clock")]
    fields.append({int(i): node for i, node in graph["nodes"].items()})
    graph_digest = hashlib.sha256(
        json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    require(
        proof == _load(out / "formal/equivalence.json")
        and proof["status"] == "PROVED"
        and proof["checked_bits"] == 53
        and proof["state_bits"] == 45
        and proof["physical_graph_sha256"] == graph_digest
        and proof["rtl_sha256"]
        == hashlib.sha256(len(src).to_bytes(8, "big") + src).hexdigest()
        and proof["miter_sha256"]
        == hashlib.sha256((out / "formal/proof.smt2").read_bytes()).hexdigest(),
        "invalid physical miter binding",
    )


def _windows(out, take, layout, manual, width):
    """Check selected-row and peripheral lock windows, even on no-change writes."""
    with (out / f"{take}_timing.csv").open(encoding="utf-8-sig", newline="") as f:
        times = list(csv.DictReader(f))
    events = defaultdict(list)
    with (out / f"{take}_events.csv").open(encoding="utf-8-sig", newline="") as f:
        for ev in csv.DictReader(f):
            if not re.fullmatch(r"Q[0-9]+", ev["kind"]):
                continue
            i, j, tick = int(ev["vector"]), int(ev["kind"][1:]), int(ev["tick"])
            require(
                0 <= i < len(manual)
                and 0 <= j < 45
                and int(times[i]["start_tick"]) <= tick < int(times[i]["sample_tick"]),
                f"{take} Q event outside sample",
            )
            pos = ", ".join(map(str, layout["registers"][STATE[j]]["q"]))
            m = re.search(r"locked=(true|false),powered=(true|false)\]", ev["detail"])
            require(
                m and ev["detail"].startswith(pos + " Block{minecraft:repeater}"),
                f"{take} wrong Q probe {j}",
            )
            events[i, j].append((tick, m[1] == "true", str(int(m[2] == "true"))))
    count = changes = 0
    for i, (d, _, q) in enumerate(manual):
        if d[-1] == "0":
            continue
        old = manual[i - 1][2]
        read, row, _, _ = TAPE[int(old[32:37][::-1], 2)]
        opened = list(range(32, 45))
        if d[0] == "0" and not read:
            opened.extend(range(row * 4, row * 4 + 4))
        for j in opened:
            window = events.pop((i, j), [])
            change = old[j] != q[j]
            expect = (
                [(False, old[j])] + ([(False, q[j])] if change else []) + [(True, q[j])]
            )
            require(
                [(locked, val) for _, locked, val in window] == expect
                and window[-1][0] - window[0][0] == width > 0
                and (not change or window[0][0] < window[1][0] < window[2][0]),
                f"{take} bad lock window at sample {i}, {STATE[j]}",
            )
            count += 1
            changes += int(change)
    require(not events, f"{take} spurious Q window outside writes")
    return {"bit_windows": count, "flips": changes, "width_gt": width}


def _cold(out, game, layout, cold):
    key = game["lab"]
    require(
        isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]+", key),
        "invalid experiment name",
    )
    stage = out / "cold" / key
    summary = _load(stage / "summary.json")
    q = cold[0][2]
    require(
        summary == game["cold_reload"]
        and summary["status"] == "PASS"
        and summary["evidence"] == f"cold/{key}"
        and summary["source_take"] == f"reloaded_{key}"
        and summary["reload_take"] == f"cold_{key}"
        and summary["vectors"] == len(cold)
        and summary["writes"] == summary["clock_edges"] == 0
        and summary["final_q"] == q
        and summary["set_bits"] == q.count("1") == 16
        and summary["identical_snapshots"] is True
        and summary["before_sha256"] == summary["after_sha256"],
        "bad retained-state binding",
    )
    for phase in ("before", "after"):
        audit = _load(stage / f"{phase}.json")
        idle = audit["idle"]
        require(
            audit["snapshot_sha256"] == summary[phase + "_sha256"]
            and audit["status"] == "PASS"
            and audit["difference_count"] == 0
            and idle["pending_ticks"] == idle["run"] == idle["clock_root"] == 0
            and idle["inputs"] == dict.fromkeys(PINS, 0)
            and idle["outputs"] == dict.fromkeys(LED, 0)
            and idle["registers"] == dict(zip(STATE, map(int, q), strict=True)),
            f"wrong {phase} cold image",
        )
    _script(stage / "test.txt", layout, cold)
    return {
        **verify_take(stage, "retained", cold, cold=True),
        "retained_ones": q.count("1"),
    }


def verify_project(out, *, measured=False):
    out = Path(out)
    manual, cold, ring = programs()
    layout = _load(out / "layout.json")
    report = _load(out / "report.json")
    _binding(out, layout, report)
    _script(out / "test.txt", layout, manual)
    require(
        _load(out / "vectors.json") == [[d, y] for d, y, _ in manual]
        and _load(out / "states.json") == [q for _, _, q in manual],
        "manual vector or Q mismatch",
    )
    require(
        _load(out / "cold-program.json")
        == {"final_q": manual[-1][2], "samples": [list(row) for row in cold]},
        "cold program mismatch",
    )
    osc = _load(out / "osc.json")
    expected = [{"q": q, "out": y} for d, y, q in ring if d[-1] == "1"]
    require(
        osc["mode"] == "aperture"
        and osc["inputs"] == "000"
        and not osc.get("reset")
        and osc["expected"] == expected
        and osc["pauseAfter"] == 12
        and all(
            osc[k] == layout["oscillator"][k]
            for k in ("root", "run", "clock", "period_gt")
        ),
        "automatic clock program mismatch",
    )
    result = {"compiled": "PASS"}
    if not measured:
        return result
    from rededa import bankaudit

    game = report["game"]
    closure = _load(out / "closure.json")
    require(
        game["status"] == "PASS"
        and game["runs"] == ["placed", "reloaded"]
        and game["pretest_image"] is True
        and game["world_graph_match"] is True
        and game["vectors_per_run"] == len(manual)
        and closure["status"] == "CLOSED"
        and closure["top"] == TOP
        and closure["sampled_vectors"] == 2 * len(manual),
        "missing independent game loads",
    )
    for name in game["runs"]:
        result[name] = verify_take(out, name, manual)
        result[name].update(
            _windows(out, name, layout, manual, 2 * report["cts"]["pulse_width_rt"])
        )
    result["cold"] = _cold(out, game, layout, cold)
    clock = bankaudit.verify(out)
    require(
        clock == closure["clock"]
        and clock["status"] == "PASS"
        and clock["qualified_pulses"] == 48,
        "clock acquisition differs from closure",
    )
    result["clock"] = {
        k: clock[k]
        for k in ("edges", "period_gt", "qualified_pulses", "pause_gt", "resumed_edges")
    }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="MineChip march_bist project")
    parser.add_argument(
        "--measured",
        action="store_true",
        help="require and replay all real measurements",
    )
    parser.add_argument(
        "--simulate", action="store_true", help="run Icarus in a temporary directory"
    )
    parser.add_argument(
        "--proof",
        action="store_true",
        help="prove all RTL outputs and state bits with Yosys and Z3",
    )
    args = parser.parse_args(argv)
    if args.measured and not args.project:
        parser.error("--measured requires --project")
    manual, cold, ring = programs()
    lamps = [int(y[::-1], 2) for d, y, _ in manual if d[-1] == "1"]
    result = {
        "model": {
            "first_error_edge": next(i for i, y in enumerate(lamps, 1) if y & 128),
            "final_led": lamps[-1],
            "retained_hex": "".join(
                f"{int(cold[-1][2][i : i + 4][::-1], 2):X}" for i in range(0, 32, 4)
            ),
            "automatic_led": [
                f"{int(y[::-1], 2):02X}" for d, y, _ in ring if d[-1] == "1"
            ],
        }
    }
    if args.project:
        result["project"] = verify_project(args.project, measured=args.measured)
    if args.simulate:
        result["icarus"] = simulate()
    if args.proof:
        result["architecture"] = prove()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
