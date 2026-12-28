"""Independent 2R1W word workload, simultaneous port checks and cold readback."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise, product
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP = "three_port_ram"
SOURCE = HERE / "rtl" / f"{TOP}.sv"
TRACES = HERE / "traces"
FIELDS = ("drive", "expected", "expected_q")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def bits(value, width):
    require(0 <= value < 1 << width, "value does not fit the bus")
    return f"{value:0{width}b}"[::-1]


def _bus(name, width):
    return [name] if width == 1 else [f"{name}[{i}]" for i in range(width)]


@dataclass(frozen=True)
class Workload:
    depth: int
    width: int
    main: list[tuple[str, str, str]]
    cold: list[tuple[str, str, str]]
    final: tuple[int, ...]

    @property
    def aw(self):
        return (self.depth - 1).bit_length()

    @property
    def inputs(self):
        return [
            "we",
            *_bus("waddr", self.aw),
            *_bus("raddr0", self.aw),
            *_bus("raddr1", self.aw),
            *_bus("din", self.width),
        ]

    @property
    def outputs(self):
        return _bus("dout0", self.width) + _bus("dout1", self.width)

    @property
    def state(self):
        return [
            pin
            for r in range(self.depth)
            for pin in _bus(f"memory.mem[{r}]", self.width)
        ]


def workload(depth=5, width=3):
    require(
        type(depth) is int and type(width) is int and depth >= 2 and width >= 1,
        "expected a depth >= 2 and a positive width",
    )
    aw = (depth - 1).bit_length()
    n = 1 << aw
    main_count = 2 + 3 * (2 * depth * width + 2 * depth + n**3 + n * n + n)
    cold_count = n * n + 1
    merge = main_count + cold_count > 2000
    if merge:
        # For wider data buses, walk bits with distinct read pairs. Count
        # those writes toward the Cartesian sweep instead of repeating them.
        main_count -= 3 * depth * min(n * n, 2 * width)
    require(
        main_count + cold_count <= 2000,
        "full address and walking-bit sweep exceeds the 2000-sample limit",
    )
    mask = (1 << width) - 1
    cells = [0] * depth
    rows = []

    def read(address):
        return cells[address] if address < depth else 0

    def sample(en, w, r0, r1, din, clock):
        drive = (
            str(en)
            + bits(w, aw)
            + bits(r0, aw)
            + bits(r1, aw)
            + bits(din, width)
            + str(clock)
        )
        lamps = bits(read(r0), width) + bits(read(r1), width)
        return drive, lamps, "".join(bits(v, width) for v in cells)

    def issue(en, w, r0, r1, din):
        rows.append(sample(en, w, r0, r1, din, 0))
        if en and w < depth:
            cells[w] = din
        rows.append(sample(en, w, r0, r1, din, 1))
        rows.append(sample(en, w, r0, r1, din, 0))

    rows.append(sample(0, 0, 0, 0, 0, 0))
    # Toggle every stored bit in isolation. The ordinary sweep alternates
    # the colliding read port while its peer watches a neighbouring row.
    walked = set()
    for addr, bit in product(range(depth), range(width)):
        neighbour = (addr + 1) % depth
        for side, word in enumerate((1 << bit, 0)):
            if merge:
                x, y = divmod((2 * bit + side) % (n * n), n)
                r0, r1 = (addr + x) % n, (addr + y) % n
                walked.add((addr, r0, r1))
            else:
                r0, r1 = (neighbour, addr) if side else (addr, neighbour)
            issue(1, addr, r0, r1, word)
    for addr in range(depth):
        issue(1, addr, addr, addr, 1 + addr % mask)
    domain = range(n)
    # All enabled W/R0/R1 triples, including the three invalid address codes.
    # Every valid write changes at least one bit. Invalid writes carry nonzero data.
    for r0, r1, w in product(domain, repeat=3):
        if (w, r0, r1) in walked:
            continue
        change = 1 + (5 * w + r0 + 3 * r1) % mask
        issue(1, w, r0, r1, read(w) ^ change)
    # Disabled Latin square covers every ordered pair on any two address
    # buses. Follow with an explicit diagonal of three-way collisions.
    for r0, r1 in product(domain, repeat=2):
        w = (r0 + r1) % n
        issue(0, w, r0, r1, read(w) ^ mask)
    for w in domain:
        issue(0, w, w, w, read(w) ^ mask)
    for w in range(depth):
        # Distinct retained words on the default 5x3, including 111.
        issue(1, w, w, (w + 1) % depth, (3 * (w + 1)) & mask or mask)
    rows.append(sample(0, 0, 0, 0, 0, 0))
    cold = [sample(0, 0, r0, r1, 0, 0) for r0, r1 in product(domain, repeat=2)]
    cold.append(cold[0])
    require(
        len(rows) == main_count and cold[0] == rows[-1],
        "internal workload length or idle mismatch",
    )
    return Workload(depth, width, rows, cold, tuple(cells))


def _encode(rows):
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(FIELDS)
    writer.writerows(rows)
    return stream.getvalue().encode("ascii")


def paths(out):
    return Path(out) / f"{TOP}.csv", Path(out) / f"{TOP}.readback.csv"


def generate(out: Path, depth: int = 5, width: int = 3):
    data = workload(depth, width)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    require(not any(p.exists() for p in paths(out)), "choose a fresh output directory")
    for path, rows in zip(paths(out), (data.main, data.cold), strict=True):
        with path.open("xb") as stream:
            stream.write(_encode(rows))
    return len(data.main), list(data.final)


def _load(path):
    return json.loads(path.read_bytes())


def _csv(path):
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def verify_files(folder, data):
    for path, expected in zip(paths(folder), (data.main, data.cold), strict=True):
        with path.open(newline="", encoding="utf-8-sig") as f:
            rows = csv.reader(f)
            require(tuple(next(rows, ())) == FIELDS, f"{path.name} needs {FIELDS}")
            for i, (actual, want) in enumerate(zip(rows, expected, strict=True)):
                require(tuple(actual) == want, f"{path.name} differs at sample {i}")


def decode(drive, data):
    """Unpack with shift/mask arithmetic independent of the sample builder."""
    require(
        len(drive) == 2 + 3 * data.aw + data.width and set(drive) <= set("01"),
        "bad switch word",
    )
    value = int(drive[::-1], 2)
    mask = (1 << data.aw) - 1
    return (
        value & 1,
        *((value >> (1 + j * data.aw)) & mask for j in range(3)),
        (value >> (1 + 3 * data.aw)) & ((1 << data.width) - 1),
        value >> (1 + 3 * data.aw + data.width),
    )


def coverage(data):
    """Replay packed storage, checking every Q and both independent read fields."""
    n = 1 << data.aw
    width = data.width
    mask = (1 << width) - 1
    state = 0
    previous = None
    enabled = set()
    effective = set()
    disabled = set()
    up = set()
    down = set()
    edges = invalid = held = 0
    require(
        len(data.main) + len(data.cold) <= 2000 and (len(data.main) - 2) % 3 == 0,
        "bad sample count",
    )
    for i, (drive, lamps, q) in enumerate(data.main):
        we, w, r0, r1, din, clk = decode(drive, data)
        require(clk == int(i % 3 == 2), f"missing setup, edge or fall at {i}")
        if i and i % 3 in (0, 2):
            require(
                previous == drive[:-1], f"data changed with a clock transition at {i}"
            )
        previous = drive[:-1]
        if clk:
            edges += 1
            if not we:
                held += 1
                disabled.add((w, r0, r1))
            else:
                enabled.add((w, r0, r1))
                if w >= data.depth:
                    invalid += 1
                else:
                    offset = w * width
                    new = (state & ~(mask << offset)) | (din << offset)
                    delta = state ^ new
                    if delta:
                        effective.add((w, r0, r1))
                        if delta.bit_count() == 1:
                            (up if new & delta else down).add(delta.bit_length() - 1)
                    state = new
        require(
            int(q[::-1], 2) == state and len(q) == data.depth * width,
            f"Q mismatch at {i}",
        )
        y0 = (state >> (width * r0)) & mask
        y1 = (state >> (width * r1)) & mask
        require(
            int(lamps[::-1], 2) == (y0 | (y1 << width)) and len(lamps) == 2 * width,
            f"read mismatch at {i}",
        )
    require(
        len(enabled) == n**3 and len(effective) == data.depth * n * n,
        "missing address triples or non-changing write",
    )
    require(
        up == down == set(range(data.depth * width)), "walking-bit coverage incomplete"
    )
    for x, y in ((0, 1), (0, 2), (1, 2)):
        require(
            len({(pin[x], pin[y]) for pin in disabled}) == n * n,
            "missing inhibited address pair",
        )
    require(
        all((r, r, r) in disabled for r in range(n)),
        "missing disabled same-address tests",
    )
    require(
        state and data.cold[0] == data.cold[-1] == data.main[-1], "bad retained state"
    )
    require(set(data.main[0][0] + data.main[-1][0]) == {"0"}, "switches not parked")
    pairs = set()
    for drive, lamps, q in data.cold:
        we, w, r0, r1, din, clk = decode(drive, data)
        require(
            not (we or w or din or clk) and q == data.main[-1][2],
            "cold test may not change stored bits",
        )
        pairs.add((r0, r1))
        require(
            lamps
            == bits((state >> (width * r0)) & mask, width)
            + bits((state >> (width * r1)) & mask, width),
            "cold read mismatch",
        )
    require(len(pairs) == n * n, "cold read-pair coverage incomplete")
    return {
        "samples": len(data.main),
        "rising_edges": edges,
        "enabled_address_triples": len(enabled),
        "valid_changed_triples": len(effective),
        "disabled_edges": held,
        "invalid_writes": invalid,
        "isolated_up": len(up),
        "isolated_down": len(down),
        "cold_samples": len(data.cold),
        "cold_pairs": len(pairs),
        "retained_words": list(data.final),
    }


def simulate(data):
    """Use Icarus to check both buses and the actual macro state at every drive."""
    from rededa.multiport import GENERIC

    size = len(data.inputs) + 1
    samples = [*data.main, *data.cold]
    bench = f"""module bench;
    localparam integer D={data.depth}, W={data.width}, A={data.aw}, N={len(samples)};
    reg [{size - 1}:0] drive, words[0:N-1];
    wire [W-1:0] y0,y1;
    wire [D*W-1:0] q;
    three_port_ram #(.DEPTH(D),.WIDTH(W)) dut(
        .clk(drive[{size - 1}]),.we(drive[0]),.waddr(drive[1 +: A]),
        .raddr0(drive[1+A +: A]),.raddr1(drive[1+2*A +: A]),
        .din(drive[1+3*A +: W]),.dout0(y0),.dout1(y1));
    genvar row;
    for(row=0;row<D;row=row+1)
        assign q[row*W +: W]=dut.memory.mem[row];
    integer i;
    initial begin
        $readmemb("switches.mem",words);
        drive=0;
        #1;
        for(i=0;i<D;i=i+1) dut.memory.mem[i]=0;
        #1;
        for(i=0;i<N;i=i+1) begin
            drive=words[i];
            #1;
            $display("%b %b",{{y1,y0}},q);
        end
    end
endmodule
"""
    with tempfile.TemporaryDirectory(prefix="rededa-2r1w-") as tmp:
        work = Path(tmp)
        (work / "dut.sv").write_bytes(SOURCE.read_bytes())
        (work / "model.sv").write_text(GENERIC, encoding="ascii")
        (work / "bench.sv").write_text(bench, encoding="ascii")
        (work / "switches.mem").write_text(
            "".join(a[::-1] + "\n" for a, _, _ in samples), encoding="ascii"
        )
        subprocess.run(
            [
                "iverilog",
                "-g2012",
                "-s",
                "bench",
                "-o",
                "check.vvp",
                "model.sv",
                "dut.sv",
                "bench.sv",
            ],
            cwd=tmp,
            check=True,
            timeout=60,
        )
        log = subprocess.run(
            ["vvp", "check.vvp"],
            cwd=tmp,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.splitlines()
    require(len(log) == len(samples), "incomplete Icarus result")
    for i, (line, (_, lamps, q)) in enumerate(zip(log, samples, strict=True)):
        require(
            line.split() == [lamps[::-1], q[::-1]], f"Icarus mismatch at sample {i}"
        )
    return len(log)


def verify_take(folder, name, expected, *, cold=False):
    """Audit one complete physical experiment directly against the word model."""
    folder = Path(folder)

    def rows(suffix=""):
        return _csv(folder / f"{name}{suffix}.csv")

    status = _load(folder / f"{name}_status.json")
    require(
        status["status"] == "PASS"
        and status["phase"] == "FINISHED"
        and status["total_vectors"] == len(expected)
        and status["errors"] == 0
        and status["reload"] is True
        and status["build_only"] is False
        and status["commands_placed"] == 0
        and status["q_bits"] == len(expected[0][2]),
        f"{name} incomplete reload",
    )
    initial = rows("_initial")
    require(len(initial) == 1, f"{name} needs one initial sample")
    start = initial[0]
    require(
        (start["inputs"], start["observed"], start["observed_q"]) == expected[0]
        and start["clock"] == "0"
        and start["status"] == "PASS"
        and start["pending_ticks"] == "0",
        f"{name} wrong initial state",
    )
    samples, state, timing = rows(), rows("_states"), rows("_timing")
    require(
        len(samples) == len(expected) == len(state) == len(timing),
        f"{name} missing sample",
    )
    last_tick = int(start["tick"])
    changes = []
    clock = "0"
    for i, ((drive, lamps, q), s, r, t) in enumerate(
        zip(expected, samples, state, timing, strict=True)
    ):
        require(
            s["status"] == r["status"] == t["status"] == "PASS"
            and r["q_checked"] == "true",
            f"{name} unchecked row {i}",
        )
        require(
            s["inputs"] == r["inputs"] == drive and r["clock"] == drive[-1],
            f"{name} wrong controls at {i}",
        )
        require(s["expected"] == s["observed"] == lamps, f"{name} lamp mismatch at {i}")
        require(
            r["expected_q"] == r["observed_q"] == q, f"{name} state mismatch at {i}"
        )
        require(
            r["vector"] == t["vector"] == str(i)
            and s["tick"] == r["tick"] == t["sample_tick"],
            f"{name} sample misalignment at {i}",
        )
        tick = int(s["tick"])
        require(
            last_tick < int(t["start_tick"]) <= tick
            and tick - int(t["start_tick"]) == int(t["elapsed_gt"])
            and t["pending_ticks"] == "0"
            and int(t["quiet_gt"]) >= status["quiet_ticks"] >= 12,
            f"{name} unsettled timing at {i}",
        )
        if clock != drive[-1]:
            changes.append((str(i), drive[-1]))
        clock = drive[-1]
        last_tick = tick
    events = rows("_events")
    require(
        [(e["vector"], e["detail"]) for e in events if e["kind"] == "DRIVE"]
        == [(str(i), row[0]) for i, row in enumerate(expected)],
        f"{name} incomplete drive events",
    )
    observed = []
    for e in events:
        kind = e["kind"]
        require(kind not in ("FAIL", "INSTALL"), f"{name} unexpected {kind}")
        if cold:
            require(not re.fullmatch("Q[0-9]+", kind), f"{name} cold state changed")
        if kind == "clock":
            match = re.search(r"powered=(true|false)", e["detail"])
            require(match, f"{name} unrecognized clock event")
            observed.append((e["vector"], str(int(match[1] == "true"))))
    require(
        observed == changes and (not cold or not changes),
        f"{name} missing or extra clock transitions",
    )
    return {
        "samples": len(samples),
        "rising_edges": sum(level == "1" for _, level in changes),
        "last_tick": last_tick,
    }


def _windows(out, name, data, pulse_gt, registers):
    """Every write must physically open exactly the selected row once."""
    timing = _csv(out / f"{name}_timing.csv")
    observed = defaultdict(list)
    for row in _csv(out / f"{name}_events.csv"):
        qbit = re.fullmatch(r"Q([0-9]+)", row["kind"])
        if not qbit:
            continue
        i = int(row["vector"])
        bit = int(qbit[1])
        tick = int(row["tick"])
        require(
            0 <= i < len(data.main) and 0 <= bit < len(registers),
            f"{name} unknown Q event",
        )
        require(
            int(timing[i]["start_tick"]) <= tick < int(timing[i]["sample_tick"]),
            f"{name} Q outside sample {i}",
        )
        detail = row["detail"]
        pos = re.match(r"(-?\d+),\s*(-?\d+),\s*(-?\d+) ", detail)
        require(
            pos and list(map(int, pos.groups())) == registers[data.state[bit]]["q"],
            f"{name} wrong Q position {bit}",
        )
        lock = re.search(r"locked=(true|false)", detail)
        powered = re.search(r"powered=(true|false)", detail)
        require(
            lock and powered and "minecraft:repeater" in detail,
            f"{name} missing Q properties",
        )
        observed[i, bit].append((tick, lock[1] == "true", int(powered[1] == "true")))
    windows = 0
    flips = 0
    require(
        type(pulse_gt) is int and pulse_gt > 0, "missing extracted aperture duration"
    )
    for i, (drive, _, q) in enumerate(data.main):
        enable, w, _, _, _, clock = decode(drive, data)
        if not enable or not clock or w >= data.depth:
            continue
        for bit in range(w * data.width, (w + 1) * data.width):
            events = observed.pop((i, bit), [])
            old, new = int(data.main[i - 1][2][bit]), int(q[bit])
            required = [
                (False, old),
                *([(False, new)] if old != new else []),
                (True, new),
            ]
            require(
                [(locked, v) for _, locked, v in events] == required,
                f"{name} unexpected Q waveform at {i}/{bit}",
            )
            require(
                events[-1][0] - events[0][0] == pulse_gt
                and all(a[0] < b[0] for a, b in pairwise(events)),
                f"{name} bad Q pulse width at {i}/{bit}",
            )
            windows += 1
            flips += int(old != new)
    require(not observed, f"{name} spurious Q event on an unselected or disabled word")
    return {"bit_windows": windows, "bit_flips": flips, "pulse_gt": pulse_gt}


def verify_project(out, data, *, measured=False):
    out = Path(out)
    physical = _load(out / "physical.json")
    require(
        list(physical["inputs"]) == data.inputs
        and list(physical["outputs"]) == data.outputs
        and list(physical["state"]) == data.state
        and physical["clock"] == "clk",
        "physical port or state order differs",
    )
    report = _load(out / "report.json")
    require(
        report["top"] == TOP
        and report["formal"]["status"] == "PROVED"
        and report["formal"]["checked_bits"] == len(data.outputs) + len(data.state),
        "wrong board or missing proof",
    )
    vectors = _load(out / "vectors.json")
    states = _load(out / "states.json")
    require(
        vectors == [[d, y] for d, y, _ in data.main]
        and states == [q for _, _, q in data.main],
        "compiled vectors disagree",
    )
    q = data.main[-1][2]
    program = _load(out / "cold-program.json")
    require(
        program["final_q"] == q and program["samples"] == [list(r) for r in data.cold],
        "compiled cold program differs",
    )
    if not measured:
        return {"compiled": "PASS"}
    game = report["game"]
    require(
        game["status"] == "PASS"
        and game["runs"] == ["placed", "reloaded"]
        and game["pretest_image"] is True
        and game["world_graph_match"] is True
        and game["vectors_per_run"] == len(data.main),
        "expected two independent loads of the pretest world",
    )
    result = {k: verify_take(out, k, data.main) for k in game["runs"]}
    registers = _load(out / "layout.json")["registers"]
    require(list(registers) == data.state, "wrong Q coordinates or bit order")
    for name in game["runs"]:
        result[name].update(
            _windows(out, name, data, 2 * report["cts"]["pulse_width_rt"], registers)
        )
    key = game["lab"]
    require(
        isinstance(key, str) and re.fullmatch("[a-zA-Z0-9_-]+", key), "invalid lab name"
    )
    stage = out / "cold" / key
    evidence = _load(stage / "summary.json")
    require(
        evidence == game["cold_reload"]
        and evidence["status"] == "PASS"
        and evidence["source_take"] == "reloaded_" + key
        and evidence["reload_take"] == "cold_" + key
        and evidence["evidence"] == "cold/" + key
        and evidence["clock_edges"] == evidence["writes"] == 0
        and evidence["vectors"] == len(data.cold)
        and evidence["final_q"] == q
        and evidence["set_bits"] == q.count("1")
        and evidence["identical_snapshots"] is True,
        "incomplete retained-world evidence",
    )
    digest = evidence["before_sha256"]
    require(
        digest == evidence["after_sha256"] and re.fullmatch("[0-9a-f]{64}", digest),
        "cold snapshot changed",
    )
    for label in ("before", "after"):
        audit = _load(stage / f"{label}.json")
        idle = audit["idle"]
        require(
            audit["status"] == "PASS"
            and audit["snapshot_sha256"] == digest
            and idle["registers"] == dict(zip(data.state, map(int, q), strict=True))
            and idle["outputs"]
            == dict(zip(data.outputs, map(int, data.cold[0][1]), strict=True))
            and idle["inputs"] == dict.fromkeys([*data.inputs, "clk"], 0)
            and idle["pending_ticks"] == 0,
            f"{label} cold snapshot does not match the expected words",
        )
    result["retained"] = verify_take(stage, "retained", data.cold, cold=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth", type=int, default=5)
    parser.add_argument("--width", type=int, default=3)
    dest = parser.add_mutually_exclusive_group()
    dest.add_argument("--out", type=Path, help="write a new CSV pair in this directory")
    dest.add_argument(
        "--check",
        type=Path,
        help="compare an existing CSV pair with regenerated expectations",
    )
    parser.add_argument(
        "--simulate", action="store_true", help="rerun the 2R1W macro in Icarus"
    )
    parser.add_argument(
        "--project",
        type=Path,
        help="verify both board programs and the extracted interface",
    )
    parser.add_argument(
        "--measured",
        action="store_true",
        help="require both completed game runs and a retained-world readback",
    )
    args = parser.parse_args(argv)
    if args.measured and not args.project:
        parser.error("--measured requires --project")
    data = workload(args.depth, args.width)
    result = coverage(data)
    if args.out:
        generate(args.out, data.depth, data.width)
    folder = args.check or args.out
    if folder is None and (data.depth, data.width) == (5, 3):
        folder = TRACES
    if folder is not None:
        verify_files(folder, data)
        result["csv"] = "PASS"
    if args.simulate:
        result["icarus_samples"] = simulate(data)
    if args.project:
        result["project"] = verify_project(args.project, data, measured=args.measured)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
