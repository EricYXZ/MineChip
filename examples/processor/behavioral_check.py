"""Independent Micro8 ISA checks for the inference-only behavioral_cpu.sv."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from graphlib import TopologicalSorter
from itertools import islice
from pathlib import Path

from ..source_binding import signed_example
from . import assembler, machine, proof
from .generate import check
from .verify import image

TOP = "behavioral_cpu"
SOURCE = Path(__file__).with_name(TOP + ".sv")
OUTPUTS = tuple(machine.OUTPUT_ORDER)
STATE = tuple(
    [f"{bank}[{r}][{i}]" for bank in ("rf", "dmem") for r in range(8) for i in range(8)]
    + [f"pc[{i}]" for i in range(4)]
    + list(OUTPUTS)
)


def _json(path):
    return json.loads(path.read_bytes())


def _save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf8", newline="\n")


def _sha(blob):
    return hashlib.sha256(blob).hexdigest()


def program():
    code = assembler.assemble(assembler.DEFAULT.read_text(encoding="utf8"))
    check(
        image(SOURCE.read_bytes()) == assembler.words(code),
        "firmware differs from scanner.asm",
    )
    return code


@dataclass(frozen=True)
class Interface:
    state: tuple[str, ...] = STATE
    outputs: tuple[str, ...] = OUTPUTS

    def __post_init__(self):
        check(
            len(self.state) == len(STATE) and set(self.state) == set(STATE),
            "wrong Q bit names",
        )
        check(
            len(self.outputs) == len(OUTPUTS) and set(self.outputs) == set(OUTPUTS),
            "wrong LED names",
        )

    def observe(self, value):
        q = value.q("micro8s")
        leds = machine.bits(value.led)
        if self.state != STATE:
            table = dict(zip(STATE, q, strict=True))
            q = "".join(table[k] for k in self.state)
        if self.outputs != OUTPUTS:
            table = dict(zip(OUTPUTS, leds, strict=True))
            leds = "".join(table[k] for k in self.outputs)
        return leds, q


@dataclass
class Replay:
    samples: list[tuple[str, str, str]]
    last: machine.State
    edges: int
    reset_edges: list[int]
    writes: list[tuple[int, int]]


def manual_drives(cycles):
    """Predict the compiler's reset, running and park protocol independently."""
    check(
        type(cycles) is int and 1 <= cycles <= 65536, "manual cycles must be 1..65536"
    )
    words = ["00"]
    for i in range(cycles):
        reset = str(int(i == 0 or i + 1 == cycles))
        words.extend((reset + "0", reset + "1", reset + "0"))
    words.append("00")
    return words


def execute(drives, interface=Interface(), *, initial=None):
    """Interpret all levels, including adjacent resets and repeated high samples."""
    code = program()
    last = "00"
    edges = 0
    resets = []
    writes = []
    samples = []
    value = machine.State() if initial is None else initial
    for i, drive in enumerate(drives):
        check(drive in ("00", "01", "10", "11"), f"bad reset/clk sample {i}")
        if last[1] != drive[1]:
            check(i and last[0] == drive[0], f"reset changed with clock at sample {i}")
            if drive[1] == "1":
                reset = drive[0] == "1"
                if reset:
                    resets.append(edges)
                event = machine.step(value, code, reset)
                value = event.state
                if event.out:
                    writes.append((edges, value.led))
                edges += 1
        samples.append((drive, *interface.observe(value)))
        last = drive
    check(samples and last == "00", "inputs must finish parked low")
    return Replay(samples, value, edges, resets, writes)


def autonomous(edges, interface=Interface()):
    check(type(edges) is int and 1 <= edges <= 65536, "bad automatic edge count")
    return execute(["00", "01", "00"] * edges, interface)


def rising(automatic):
    """The ring drives the internal root, so both manual switches stay off."""
    return [{"q": q, "out": led} for _, led, q in automatic.samples[1::3]]


def cold_read(drives, manual, interface):
    check(
        drives
        and drives[0] == drives[-1] == "00"
        and all(d in ("00", "10") for d in drives),
        "cold read may not advance the clock",
    )
    cold = execute(drives, interface, initial=manual.last)
    check(
        cold.samples[0] == manual.samples[-1] and cold.edges == 0,
        "wrong reload boundary",
    )
    return cold


def specification():
    """Use the instruction specification, with direct unpacked array bit names."""
    graph = proof.specification(program(), top="micro8s")
    for section in ("state", "next"):
        graph[section] = {
            name.replace(".mem[", "["): v for name, v in graph[section].items()
        }
        check(tuple(graph[section]) == STATE, "wrong ISA projection")
    return graph


def prove(out, source=SOURCE):
    """Elaborate one bare RTL input with Yosys. No macro models participate."""
    from rededa import formal

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    isa = specification()
    _save(out / "isa.json", isa)
    (out / "scanner.asm").write_bytes(assembler.DEFAULT.read_bytes())
    return formal.prove(Path(source), TOP, isa, out, timeout_ms=60000)


def _bench(interface):
    # Names are from the closed list validated by Interface; array and bus
    # indices are constant even when a physical placement changes bit order.
    probes = ",".join("dut." + name for name in reversed(interface.state))
    lamps = ",".join("dut." + name for name in reversed(interface.outputs))
    return f"""module bench;
    reg reset, clk;
    wire [7:0] led;
    behavioral_cpu dut(.clk(clk),.reset(reset),.led(led));
    wire [139:0] q={{{probes}}};
    wire [7:0] lamps={{{lamps}}};
    reg [1:0] pins;
    integer fd,i,rows,ok;
    initial begin
        reset=0;
        clk=0;
        #1;
        dut.pc=0;
        dut.led=0;
        for (i=0;i<8;i=i+1) begin
            dut.rf[i]=0;
            dut.dmem[i]=0;
        end
        #1;
        if(q!==0) $fatal(1,"initial Q");
        fd=$fopen("samples.txt","r");
        if(!fd || !$value$plusargs("N=%d",rows)) $fatal(1,"missing vectors");
        for(i=0;i<rows;i=i+1) begin
            ok=$fscanf(fd,"%b",pins);
            if(ok!=1) $fatal(1,"missing switch sample");
            {{reset,clk}}=pins;
            #1;
            $display("%b %b %b",pins,lamps,q);
        end
        $fclose(fd);
    end
endmodule
"""


def simulate(out, manual, cold, auto, interface=Interface()):
    """Run the bare module, one process per independent all-zero launch."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / SOURCE.name).write_bytes(SOURCE.read_bytes())
    (out / "bench.sv").write_text(_bench(interface), encoding="ascii", newline="\n")
    subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-s",
            "bench",
            "-o",
            "bench.vvp",
            SOURCE.name,
            "bench.sv",
        ],
        cwd=out,
        check=True,
        timeout=60,
    )
    result = {}
    for name, rows in (
        ("manual_then_idle", manual.samples + cold.samples),
        ("automatic", auto.samples),
    ):
        words = "".join(d + "\n" for d, _, _ in rows)
        (out / "samples.txt").write_text(words, encoding="ascii", newline="\n")
        (out / (name + ".txt")).write_text(words, encoding="ascii", newline="\n")
        log = subprocess.run(
            ["vvp", "bench.vvp", f"+N={len(rows)}"],
            cwd=out,
            check=True,
            timeout=90,
            capture_output=True,
            text=True,
        ).stdout
        (out / (name + ".log")).write_text(log, encoding="ascii", newline="\n")
        lines = log.splitlines()
        check(len(lines) == len(rows), f"incomplete Icarus sequence {name}")
        for i, (line, (drive, led, q)) in enumerate(zip(lines, rows, strict=True)):
            check(
                line.split() == [drive, led[::-1], q[::-1]],
                f"Icarus differs from ISA on {name} sample {i}",
            )
        result[name] = len(rows)
    return result


def _audit_binding(out, report, graph):
    source = signed_example(out, SOURCE, "the board was built from different RTL")
    signed = report["formal"]
    check(
        report["top"] == TOP
        and report["clock"] == "clk"
        and report["registers"] == 140,
        "expected the behavioral_cpu board",
    )
    check(
        signed == _json(out / "formal/equivalence.json")
        and signed["status"] == "PROVED"
        and signed["top"] == TOP
        and signed["checked_bits"] == 148
        and signed["state_bits"] == 140,
        "missing independent physical proof",
    )
    check(
        _sha(len(source).to_bytes(8, "big") + source) == signed["rtl_sha256"]
        and _sha((out / "formal/gold.json").read_bytes())
        == signed["reference_json_sha256"]
        and _sha((out / "formal/proof.smt2").read_bytes()) == signed["miter_sha256"],
        "physical proof input digest mismatch",
    )
    check(
        list(graph["inputs"]) == ["reset"]
        and graph["clock"] == "clk"
        and graph["state"].keys() == graph["next"].keys(),
        "incorrect physical data, clock or state cut",
    )
    fields = [graph[k] for k in ("inputs", "outputs", "state", "next", "clock")]
    fields.append({int(i): node for i, node in graph["nodes"].items()})
    digest = _sha(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode())
    check(
        digest == signed["physical_graph_sha256"],
        "physical implementation changed after proof",
    )
    return Interface(tuple(graph["state"]), tuple(graph["outputs"]))


def _probe_script(out, interface, manual):
    layout = _json(out / "layout.json")
    check(
        layout["top"] == TOP
        and layout["clock"] == "clk"
        and list(layout["inputs"]) == ["reset", "clk"],
        "wrong package ports",
    )
    check(
        list(layout["registers"]) == list(interface.state)
        and list(layout["outputs"]) == list(interface.outputs),
        "project and physical probe orders differ",
    )
    lines = (out / "test.txt").read_text(encoding="utf8").splitlines()

    def column(key):
        return [line.split()[1:] for line in lines if line.startswith(key + " ")]

    check(
        column("test") == [list(sample) for sample in manual.samples],
        "test.txt and ISA differ",
    )
    for name, values in (
        ("in", layout["inputs"].values()),
        ("out", layout["outputs"].values()),
        ("clock", [layout["inputs"]["clk"]]),
        ("state", [layout["registers"][k]["q"] for k in interface.state]),
    ):
        check(
            column(name) == [list(map(str, v)) for v in values],
            f"{name} probe correspondence mismatch",
        )


def _manual(out, report, recipe, interface, require_generated):
    vectors = _json(out / "vectors.json")
    states = _json(out / "states.json")
    check(
        len(vectors) == len(states) == report["vectors"] and len(vectors) > 0,
        "incomplete manual sample set",
    )
    drives = [entry[0] for entry in vectors]
    trial = execute(drives, interface)
    check(
        trial.edges == report["clock_edges"] and trial.edges > 0,
        "manual edge count differs",
    )
    if recipe["trace"] is None:
        requested = recipe["cycles"]
        if requested is None:
            requested = min(64, recipe["limit"])
        check(
            drives == manual_drives(requested),
            "automatic manual stimulus or reset schedule changed",
        )
        check(not (out / "trace.csv").exists(), "unexpected external trace")
    else:
        check(
            not require_generated,
            "expected a compiler-generated program without a trace",
        )
        with (out / "trace.csv").open(encoding="utf-8-sig", newline="") as f:
            recorded = [row["drive"] for row in csv.DictReader(f)][: recipe["cycles"]]
        if recorded and recorded[-1] != "00":
            recorded.append("00")
        check(
            recorded == drives, "external trace differs from compiled switch sequence"
        )
    for i, ((drive, led, q), vector, state) in enumerate(
        zip(trial.samples, vectors, states, strict=True)
    ):
        check(vector == [drive, led], f"manual LED differs at sample {i}")
        check(state == q, f"manual Q differs at sample {i}")
    _probe_script(out, interface, trial)
    return trial


def _word_select(manual):
    """Infer the individual write enables solely from the running program."""
    code = program()
    value = machine.State()
    prior = "0"
    for i, (drive, _, _) in enumerate(manual.samples):
        if prior == "0" and drive[1] == "1":
            event = machine.step(value, code, drive[0] == "1")
            value = event.state
            for name in STATE[-12:]:
                yield i, name
            for bank, row in (("rf", event.dest), ("dmem", event.store)):
                if row is not None:
                    for bit in range(8):
                        yield i, f"{bank}[{row}][{bit}]"
        prior = drive[1]


def _write_windows(out, label, interface, manual, aperture_gt):
    """Match every real unlocked register bit to an architectural destination."""
    registers = _json(out / "layout.json")["registers"]
    index = {name: i for i, name in enumerate(interface.state)}
    observed = defaultdict(list)
    with (out / f"{label}_timing.csv").open(encoding="utf-8-sig", newline="") as f:
        timing = list(csv.DictReader(f))
    with (out / f"{label}_events.csv").open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            bit = re.fullmatch(r"Q(\d+)", r["kind"])
            if not bit:
                continue
            i, j, t = int(r["vector"]), int(bit[1]), int(r["tick"])
            check(
                0 <= i < len(timing) and 0 <= j < len(interface.state),
                f"{label} unbound Q event",
            )
            name = interface.state[j]
            where = re.match(r"(-?\d+),\s*(-?\d+),\s*(-?\d+) ", r["detail"])
            lock = re.search(r"locked=(true|false)", r["detail"])
            data = re.search(r"powered=(true|false)", r["detail"])
            check(
                where
                and list(map(int, where.groups())) == registers[name]["q"]
                and "minecraft:repeater" in r["detail"]
                and lock
                and data,
                f"{label} unknown register event {name}",
            )
            check(
                int(timing[i]["start_tick"]) <= t < int(timing[i]["sample_tick"]),
                f"{label} late or early Q event at {i}",
            )
            observed[i, name].append(
                (t, lock[1] == "true", "1" if data[1] == "true" else "0")
            )
    counts = Counter()
    for i, name in _word_select(manual):
        j = index[name]
        old, new = manual.samples[i - 1][2][j], manual.samples[i][2][j]
        expected = [(False, old), *([(False, new)] if old != new else []), (True, new)]
        changes = observed.pop((i, name), [])
        check(
            [(locked, bit) for t, locked, bit in changes] == expected
            and changes[-1][0] - changes[0][0] == aperture_gt
            and all(changes[k][0] < changes[k + 1][0] for k in range(len(changes) - 1)),
            f"{label} wrong write window for {name} at {i}",
        )
        counts[name.partition("[")[0]] += 1
    check(not observed, f"{label} unexpected write to an unselected register")
    return dict(counts)


def _manual_observed(out, report, interface, manual, cold):
    from examples.macros.triple_trace import verify_take

    game = report["game"]
    check(
        game["status"] == "PASS"
        and game["pretest_image"] is True
        and game["world_graph_match"] is True
        and game["vectors_per_run"] == len(manual.samples),
        "missing signed game release",
    )
    names = game["runs"]
    valid = (
        ["reloaded"]
        if len(names) == 1
        else ["placed", *(f"repeat_{i}" for i in range(1, len(names) - 1)), "reloaded"]
    )
    check(
        names == valid and 1 <= len(names) <= 20,
        "missing manual runs or invalid run labels",
    )
    observed = {label: verify_take(out, label, manual.samples) for label in names}
    for label in names:
        observed[label]["bit_windows"] = _write_windows(
            out, label, interface, manual, 2 * report["cts"]["pulse_width_rt"]
        )
    key = game["lab"]
    check(
        isinstance(key, str) and re.fullmatch("[a-zA-Z0-9_-]+", key), "invalid lab key"
    )
    stage = out / "cold" / key
    data = _json(stage / "summary.json")
    _, led, q = manual.samples[-1]
    check(
        data == game["cold_reload"]
        and data["status"] == "PASS"
        and data["final_q"] == q
        and data["set_bits"] == q.count("1")
        and data["vectors"] == len(cold.samples)
        and data["source_take"] == "reloaded_" + key
        and data["reload_take"] == "cold_" + key
        and data["evidence"] == "cold/" + key
        and data["clock_edges"] == data["writes"] == 0
        and data["identical_snapshots"] is True
        and data["before_sha256"] == data["after_sha256"]
        and re.fullmatch("[0-9a-f]{64}", data["before_sha256"]),
        "invalid cold reload binding",
    )
    for label in ("before", "after"):
        snapshot = _json(stage / (label + ".json"))
        idle = snapshot["idle"]
        check(
            snapshot["status"] == "PASS"
            and snapshot["snapshot_sha256"] == data["before_sha256"]
            and idle["inputs"] == {"reset": 0, "clk": 0}
            and idle["pending_ticks"] == 0
            and idle["registers"]
            == dict(zip(interface.state, map(int, q), strict=True))
            and idle["outputs"]
            == dict(zip(interface.outputs, map(int, led), strict=True)),
            f"{label} snapshot differs from the ISA at reload",
        )
    observed["retained"] = verify_take(stage, "retained", cold.samples, cold=True)
    return observed


def _ring_observed(out, auto):
    from rededa import bankaudit

    with (out / "run-trace.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    check(len(rows) == auto.edges, "incomplete autonomous game trace")
    for i, (row, want) in enumerate(zip(rows, rising(auto), strict=True)):
        check(
            row["edge"] == str(i)
            and row["status"] == "PASS"
            and row["inputs"] == "00"
            and row["clock"] == "0",
            f"wrong oscillator edge or manual controls at {i}",
        )
        check(
            row["observed_q"] == row["expected_q"] == want["q"]
            and row["observed"] == row["expected"] == want["out"],
            f"autonomous measurements differ from assembly at edge {i}",
        )
    # Physical waveform, pause coverage, measured period and the bank timing
    # contract are independently audited by the standard pulse checker.
    audit = bankaudit.verify(out)
    check(
        audit["status"] == "PASS" and audit["edges"] == len(rows),
        "physical pulse audit failed",
    )
    return {
        key: audit[key]
        for key in (
            "edges",
            "period_gt",
            "qualified_pulses",
            "pause_gt",
            "evidence_sha256",
        )
    }


def replay_physical(graph, interface, trials):
    """Evaluate exported voxel gates on batches of independent sample states.

    Match the stable LED values for every sample. At a low-to-high clock
    transition, also match the D cone of the preceding settled sample with
    the captured Q at the edge. Never clock the cold readback.
    """
    nodes = {int(k): (op, tuple(pins)) for k, (op, pins) in graph["nodes"].items()}
    order = tuple(
        TopologicalSorter(
            {i: tuple(abs(v) for v in pins) for i, (_, pins) in nodes.items()}
        ).static_order()
    )
    check(len(order) == len(nodes), "unbound physical signal")

    def cases():
        for label, trial in trials:
            for i, (drive, led, q) in enumerate(trial.samples):
                d = None
                if (
                    drive[-1] == "0"
                    and i + 1 < len(trial.samples)
                    and trial.samples[i + 1][0][-1] == "1"
                ):
                    d = trial.samples[i + 1][2]
                yield (label, i, drive[0], led, q, d)

    cases_iter = cases()
    samples = edges = 0
    while group := list(islice(cases_iter, 1024)):
        full = (1 << len(group)) - 1

        def column(field, index=0, rows=group):
            return int(
                "".join(
                    row[field][index] if row[field] is not None else "0"
                    for row in reversed(rows)
                ),
                2,
            )

        active = int(
            "".join("1" if row[5] is not None else "0" for row in reversed(group)), 2
        )
        samples += len(group)
        edges += active.bit_count()
        values = {graph["inputs"]["reset"]: column(2)}
        values.update(
            {graph["state"][k]: column(4, j) for j, k in enumerate(interface.state)}
        )

        def pin(v, signals=values, mask=full):
            return signals[v] if v > 0 else mask ^ signals[-v]

        for node in order:
            if node in values:
                continue
            op, pins = nodes[node]
            if op == "BUF":
                x = pin(pins[0])
            elif op == "NOT":
                x = full ^ pin(pins[0])
            elif op == "TRUE":
                x = full
            elif op == "FALSE":
                x = 0
            elif op == "OR":
                x = 0
                for p in pins:
                    x |= pin(p)
            else:
                raise ValueError(f"unexpected voxel primitive {op}")
            values[node] = x
        for bus, names, field, mask in (
            ("outputs", interface.outputs, 3, full),
            ("next", interface.state, 5, active),
        ):
            for j, key in enumerate(names):
                mismatch = mask & (pin(graph[bus][key]) ^ column(field, j))
                if mismatch:
                    label, sample, *_ = group[(mismatch & -mismatch).bit_length() - 1]
                    raise ValueError(
                        f"physical {bus} {key} differs at {label} sample {sample}"
                    )
    return {"samples": samples, "edge_transitions": edges}


def project(out, *, measured=False, require_generated=False):
    out = Path(out)
    report = _json(out / "report.json")
    recipe = _json(out / "recipe.json")
    check(
        recipe["top"] == TOP
        and not recipe.get("parameters")
        and not recipe.get("defines"),
        "expected default behavioral_cpu firmware",
    )
    graph = _json(out / "physical.json")
    interface = _audit_binding(out, report, graph)
    manual = _manual(out, report, recipe, interface, require_generated)
    cold_meta = _json(out / "cold-program.json")
    if recipe["trace"] is None:
        check(
            len(cold_meta["samples"]) == 2 + min(32, recipe["limit"]),
            "incomplete automatic cold program",
        )
    cold = cold_read([r[0] for r in cold_meta["samples"]], manual, interface)
    check(
        cold_meta["samples"] == [list(row) for row in cold.samples]
        and cold_meta["final_q"] == manual.samples[-1][2],
        "cold program differs from the final ISA state",
    )
    osc = _json(out / "osc.json")
    check(
        osc["mode"] == "aperture" and "reset" not in osc and osc["inputs"] == "00",
        "autonomous CPU must start with reset and manual clock off",
    )
    auto = autonomous(recipe["auto_edges"], interface)
    check(osc["expected"] == rising(auto), "oscillator schedule differs from assembly")
    summary = {
        "stimulus": "generated" if recipe["trace"] is None else "external trace",
        "physical_proof_bits": report["formal"]["checked_bits"],
        "compiled_source_sha256": _sha((out / "input.sv").read_bytes()),
        "physical_replay": replay_physical(
            graph, interface, [("manual", manual), ("cold", cold), ("automatic", auto)]
        ),
    }
    if measured:
        summary["observed"] = _manual_observed(out, report, interface, manual, cold)
        summary["observed"]["ring"] = _ring_observed(out, auto)
    return interface, manual, cold, auto, summary


def _table(path, trial):
    with path.open("x", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("drive", "expected", "expected_q"))
        writer.writerows(trial.samples)


def check_all(
    work,
    *,
    out=None,
    cycles=None,
    edges=None,
    measured=False,
    require_generated=False,
    icarus=False,
    formal=False,
):
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    check(not any(work.iterdir()), "use a fresh artifact directory")
    if out is None:
        check(
            not measured and not require_generated,
            "a project is required to audit measurements or stimulus provenance",
        )
        interface = Interface()
        manual = execute(manual_drives(188 if cycles is None else cycles))
        cold = cold_read(["00", "10", "00"], manual, interface)
        auto = autonomous(186 if edges is None else edges)
        summary = {"stimulus": "standalone"}
    else:
        interface, manual, cold, auto, summary = project(
            Path(out), measured=measured, require_generated=require_generated
        )
        if cycles is not None:
            check(cycles == manual.edges, "unexpected manual length")
        if edges is not None:
            check(edges == auto.edges, "unexpected oscillator length")
    summary.update(
        top=TOP,
        source_sha256=_sha(SOURCE.read_bytes()),
        assembly_sha256=_sha(assembler.DEFAULT.read_bytes()),
        manual={
            "samples": len(manual.samples),
            "edges": manual.edges,
            "reset_edges": manual.reset_edges,
            "out_count": len(manual.writes),
            "retained_ones": manual.samples[-1][2].count("1"),
        },
        cold={"samples": len(cold.samples), "edges": 0},
        automatic={
            "edges": auto.edges,
            "out_count": len(auto.writes),
            "first_out_edge": auto.writes[0][0] if auto.writes else None,
            "first_lap_hex": [f"{v:02x}" for _, v in auto.writes[:16]],
        },
    )
    _save(
        work / "interface.json",
        {
            "inputs": ["reset", "clk"],
            "outputs": interface.outputs,
            "state": interface.state,
        },
    )
    for label, trial in (("manual", manual), ("cold", cold), ("automatic", auto)):
        _table(work / (label + ".csv"), trial)
    if icarus:
        summary["icarus_samples"] = simulate(
            work / "icarus", manual, cold, auto, interface
        )
    if formal:
        result = prove(work / "proof")
        check(
            result["status"] == "PROVED" and result["checked_bits"] == 148,
            f"bare RTL versus assembly failed: {result.get('reason', result['status'])}",
        )
        summary["isa_proof"] = {
            k: result[k]
            for k in ("status", "state_bits", "checked_bits", "miter_sha256")
        }
        if out is not None:
            import z3

            solver = z3.Solver()
            solver.set(timeout=60000)
            solver.from_string(
                (Path(out) / "formal/proof.smt2").read_text(encoding="utf8")
            )
            check(solver.check() == z3.unsat, "archived physical proof did not replay")
            summary["physical_proof_replay"] = "UNSAT"
    summary["status"] = "PASS"
    _save(work / "summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project",
        type=Path,
        help="check exported manual, oscillator and cold-reload programs",
    )
    parser.add_argument(
        "--measured",
        action="store_true",
        help="also require each completed world observation",
    )
    parser.add_argument(
        "--require-generated",
        action="store_true",
        help="reject an external --trace program",
    )
    parser.add_argument(
        "--cycles",
        type=int,
        help="manual rising edges, default 188 or infer from the project",
    )
    parser.add_argument(
        "--auto-edges",
        type=int,
        help="oscillator edges, default 186 or infer from the project",
    )
    parser.add_argument(
        "--simulate", action="store_true", help="independently run bare RTL in Icarus"
    )
    parser.add_argument(
        "--proof",
        action="store_true",
        help="prove all ISA transition obligations with Yosys and Z3",
    )
    parser.add_argument(
        "--artifacts", type=Path, help="retain evidence in a new empty directory"
    )
    args = parser.parse_args(argv)
    if (args.measured or args.require_generated) and not args.project:
        parser.error("--measured and --require-generated need a project")
    with tempfile.TemporaryDirectory(prefix="behavioral-cpu-") as tmp:
        report = check_all(
            args.artifacts or Path(tmp),
            out=args.project,
            cycles=args.cycles,
            edges=args.auto_edges,
            measured=args.measured,
            require_generated=args.require_generated,
            icarus=args.simulate,
            formal=args.proof,
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
