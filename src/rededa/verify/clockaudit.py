"""Offline check of a Java Harness automatic-clock trial.

The audit recomputes every measurement from the timestamp columns.
No Java instance, Yosys, SAT solver or source RTL is needed.
An intact build directory also permits independent replay of the already
proved, extracted physical state machine.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from pathlib import Path

_TRACE = (
    "edge,segment,rise_gt,fall_gt,period_gt,high_gt,low_gt,sample_gt,run,clock,"
    "root,inputs,expected_q,observed_q,expected,observed,status"
)
_LOCKS = (
    "edge,segment,phase,root_gt,bit,name,master_gt,slave_gt,master_delay_gt,"
    "slave_delay_gt,skew_gt,master_locked,slave_locked,status"
)
_HOLD = "tick,elapsed_gt,run,clock,root,observed_q,observed,status"


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _match(row, where, **expected):
    for key, value in expected.items():
        actual = row.get(key)
        if type(actual) is not type(value) or actual != value:
            raise ValueError(f"{where} {key}: expected {value!r}, got {actual!r}")


def _integer(n, field, low=0, high=2**31 - 1):
    _require(type(n) is int and low <= n <= high, f"{field} must be {low}..{high}")
    return n


def _bits(value, width, name):
    _require(
        isinstance(value, str) and len(value) == width and not set(value) - set("01"),
        f"{name} must be exactly {width} bits",
    )
    return value


def _pin(pos):
    _require(
        isinstance(pos, list) and len(pos) == 3 and all(type(n) is int for n in pos),
        f"invalid pin {pos!r}",
    )
    return tuple(pos)


def _tick(row, key):
    value = row[key]
    _require(
        bool(re.fullmatch(r"0|[1-9][0-9]{0,9}", value)), f"invalid {key}={value!r}"
    )
    return _integer(int(value), key)


def _unique(items):
    obj = dict(items)
    _require(len(obj) == len(items), "duplicate JSON key")
    return obj


class _Evidence:
    def __init__(self, out):
        self.out = out
        self.sha = hashlib.sha256()

    def read(self, name):
        blob = (self.out / name).read_bytes()
        self.sha.update(name.encode() + b"\0" + len(blob).to_bytes(8, "big") + blob)
        return blob.decode("utf-8-sig")

    def json(self, name):
        return json.loads(self.read(name), object_pairs_hook=_unique)

    def lines(self, name):
        # Long holds and trunk monitors can write millions of transitions.
        # Hash and parse a single stream instead of reading the whole file.
        path = self.out / name
        size = path.stat().st_size
        self.sha.update(name.encode() + b"\0" + size.to_bytes(8, "big"))
        with path.open("rb") as fp:
            for i, line in enumerate(fp):
                self.sha.update(line)
                yield line.decode("utf8" if i else "utf-8-sig")
            _require(fp.tell() == size, f"{name} changed during audit")

    def rows(self, name, header, count):
        cols = header.split(",")
        source = csv.reader(self.lines(name), strict=True)
        _require(next(source, None) == cols, f"{name} header mismatch")
        n = 0
        for raw in source:
            _require(n < count, f"extra {name} row {n}")
            _require(len(raw) == len(cols), f"malformed {name} row {n}")
            row = dict(zip(cols, raw, strict=True))
            _match(row, f"{name} row {n}", status="PASS")
            n += 1
            yield row
        _require(n == count, f"incomplete {name}: {n}/{count} rows")


def _reference(out, spec, report, names, width, *, aperture=False, activation=None, fresh=None):
    """Seal the source oracle against simultaneous edits of expected and observed."""
    from .formal import _read_graph

    def load(name):
        return json.loads(
            (out / name).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique
        )

    layout = load("layout.json") if (out / "layout.json").exists() else None
    clock = report["clock"]
    mixed = spec.get("mode") == "mixed"
    if mixed:
        from . import mixed_clock

        _require(layout is not None and not aperture, "missing mixed oscillator layout")
    if layout is not None:
        _match(layout, "layout", clock=clock, top=report["top"])
        for key, value in layout["oscillator"].items():
            _match(spec, "oscillator", **{key: value})
        _require(layout["inputs"].get(clock) == spec["clock"], "manual clock binding")
        _require(len(layout["inputs"]) == len(spec["inputs"]), "input width mismatch")
        _require(len(layout["outputs"]) == width, "output width mismatch")
        _require(set(layout["registers"]) == set(names), "layout register set mismatch")
        if mixed:
            mixed_clock.bind(out, layout, report, spec)
        elif aperture:
            _require(
                spec.get("mode") == "aperture"
                and list(layout["registers"]) == list(names),
                "aperture register order mismatch",
            )
            for name, reg in layout["registers"].items():
                _match(reg, name, slave=reg["q"])
        else:
            for pin in spec["registers"]:
                _match(
                    layout["registers"][pin["name"]],
                    pin["name"],
                    master=pin["master"],
                    slave=pin["slave"],
                )
        for ctrl in ("clock", "reset"):
            if spec.get(ctrl) is not None:
                i = list(layout["inputs"].values()).index(spec[ctrl])
                _require(spec["inputs"][i] == "0", f"{ctrl} remains enabled")
    else:
        _require(spec["inputs"][-1] == "0", "manual CLK must be low")
    if not (out / "physical.json").exists():
        return False
    raw = load("physical.json")
    graph = _read_graph(raw)
    write_ids = mixed_clock.enables(raw, graph, report["clock_paths"], fresh=fresh) if mixed else {}
    del raw
    bundle = [
        graph.inputs,
        graph.outputs,
        graph.state,
        graph.next_state,
        graph.clock,
        graph.nodes,
    ]
    digest = hashlib.sha256(
        json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    _match(report["formal"], "physical proof", physical_graph_sha256=digest)
    _require(
        set(names) == graph.state.keys() and graph.clock == clock,
        "physical clock or register binding mismatch",
    )
    order = list(layout["inputs"]) if layout else [*graph.inputs, clock]
    lamps = list(layout["outputs"]) if layout else list(graph.outputs)
    _require(
        set(order) == {*graph.inputs, clock} and set(lamps) == graph.outputs.keys(),
        "physical interface mismatch",
    )
    data = dict(zip(order, map(int, spec["inputs"]), strict=True))
    q0 = (layout or {}).get("idle_state", {})
    q = _bits("".join(str(q0.get(n, 0)) for n in names), len(names), "idle state")

    def step(state, mask, *, capture=False):
        # Each bit of a Python integer is one independent evaluation. The
        # selected data pins remain stable throughout this trial (_cycles).
        values = {v: mask if data[k] else 0 for k, v in graph.inputs.items()}
        values.update((graph.state[n], v) for n, v in zip(names, state, strict=True))

        def read(literal):
            return values[abs(literal)] ^ (mask if literal < 0 else 0)

        for node in graph.order:
            op, fan = graph.nodes[node]
            if op in ("IN", "STATE"):
                continue
            if op in ("TRUE", "FALSE"):
                value = mask if op == "TRUE" else 0
            elif op in ("NOT", "BUF"):
                value = read(fan[0]) ^ (mask if op == "NOT" else 0)
            elif op == "OR":
                value = 0
                for pin in fan:
                    value |= read(pin)
            else:
                raise ValueError(f"unsupported extracted device {op}")
            values[node] = value
        if capture and mixed and activation is not None:
            activation.update(
                initial="".join(map(str, initial)),
                writes={name: read(node) for name, node in write_ids.items()},
            )
        return (
            [read(graph.next_state[n]) for n in names],
            [read(graph.outputs[n]) for n in lamps],
        )

    initial = list(map(int, q))
    if spec.get("reset") is not None:
        pins = (
            [k for k, p in layout["inputs"].items() if p == spec["reset"]]
            if layout
            else [k for k in graph.inputs if k == spec.get("reset_input")]
        )
        _require(len(pins) == 1 and data[pins[0]] == 0, "bad reset binding")
        data[pins[0]] = 1
        initial, _ = step(initial, 1)
        data[pins[0]] = 0
        _match(spec, "reset transition", resetQ="".join(map(str, initial)))

    # The trace provides candidate states, never an assumption about their
    # correctness. Check Q[i] = D(Q[i-1]) for every bit and every edge,
    # anchoring bit zero at the independently determined starting Q. This
    # includes the transition across the pause. A first incorrect Q cannot
    # be hidden by later entries that happen to follow it consistently.
    edges = spec["expected"]
    mask = (1 << len(edges)) - 1

    def columns(field):
        bits = zip(*(e[field] for e in edges), strict=True)
        return [int("".join(reversed(col)), 2) for col in bits]

    after = columns("q")
    before = [((col << 1) & mask) | q0 for col, q0 in zip(after, initial, strict=True)]
    actual_q, _ = step(before, mask, capture=True)
    _, actual_y = step(after, mask)
    failures = []
    for keys, got, expected in (
        (names, actual_q, after),
        (lamps, actual_y, columns("out")),
    ):
        for name, a, b in zip(keys, got, expected, strict=True):
            delta = a ^ b
            if delta:
                failures.append(((delta & -delta).bit_length() - 1, name))
    if failures:
        edge, name = min(failures)
        raise ValueError(f"physical replay edge {edge}: incorrect {name}")
    return True


def _cycles(ev, spec, meta, width, period, split, *, register_bits=None):
    planned = spec["expected"]
    if register_bits is None:
        register_bits = len(spec["registers"])
    count = len(planned)
    half = period // 2
    sample = _integer(spec["sampleDelay"], "sampleDelay", 1, period - 1)
    _integer(spec.get("minHigh", 1), "minHigh", 1, half)
    _integer(spec.get("minLow", 1), "minLow", 1, half)
    _integer(spec["minPeriod"], "minPeriod", 2, period)
    _integer(spec["maxPeriod"], "maxPeriod", period, 10_000_000)
    cycles, periods, highs, lows = [], [], [], []
    for i, row in enumerate(ev.rows("run-trace.csv", _TRACE, count)):
        where = f"edge {i}"
        rise, fall, at = (_tick(row, k) for k in ("rise_gt", "fall_gt", "sample_gt"))
        high = fall - rise
        _require(
            high == half and at - rise == sample,
            f"{where} high or sample time mismatch",
        )
        highs.append(high)
        if i:
            _require(rise > max(cycles[-1][1:]), f"overlapping samples at {where}")
        new_segment = i in (0, split)
        if not new_segment:
            delta, low = rise - cycles[-1][0], rise - cycles[-1][1]
            _require(
                delta == period and low == half,
                f"{where} root period or low time mismatch",
            )
            periods.append(delta)
            lows.append(low)
        q = _bits(planned[i]["q"], register_bits, f"{where} Q")
        y = _bits(planned[i]["out"], width, f"{where} outputs")
        root = at < fall
        run = root or i + 1 not in (split, count)
        _match(
            row,
            where,
            edge=str(i),
            segment="run" if i < split else "resume",
            period_gt="" if new_segment else str(delta),
            high_gt=str(high),
            low_gt="" if new_segment else str(low),
            run=str(int(run)),
            clock="0",
            root=str(int(root)),
            inputs=spec["inputs"],
            expected_q=q,
            observed_q=q,
            expected=y,
            observed=y,
        )
        cycles.append((rise, fall, at))
    _match(
        meta, "period summary", min_period_gt=min(periods), max_period_gt=max(periods)
    )
    return cycles, {
        "period_gt": periods[0],
        "period_samples": len(periods),
        "high_gt": max(highs),
        "low_gt": min(lows),
        "sample_delay_gt": sample,
    }


def _program_reads(ev, names, spec, cycles):
    """Bind reads to the post-edge PC already checked against observed Q."""
    import io

    from ..pnr.program_rom import Shape

    pins = ev.json("program-rom.json")
    shape = Shape.pins(pins)
    if pins.get("direct"):
        binding = ev.json("firmware/socket/binding.json")
        image = ev.read("firmware/program.hex")
        _require(
            pins.get("socket") is True
            and binding.get("format") == "minechip/direct-socket-1"
            and binding["status"] == "PROVED"
            and binding["free_instruction_bits"] == shape.width
            and binding["address_bits"] == shape.address_bits,
            "missing direct instruction proof",
        )
        binding = dict(binding, words=[int(w, 16) for w in image.splitlines()])
    elif pins.get("socket"):
        phase = ev.json("phase/binding.json")
        image = ev.read("firmware/program.hex")
        binding = dict(**phase["socket"], words=[int(w,16) for w in image.splitlines()],
                       program_sha256=hashlib.sha256(image.encode()).hexdigest())
    else:
        phase = ev.json("phase/binding.json")
        binding = phase["rom"]
        image = ev.read("phase/program.hex")
    _require(
        pins["format"] == "minechip/program-rom-1"
        and pins["address_q"] == binding["projected_address"]
        and len(pins["address_q"]) == len(set(pins["address_q"])) == shape.address_bits
        and len(binding["words"]) == shape.depth
        and all(type(word) is int and 0 <= word < 1 << shape.width for word in binding["words"])
        and image.encode() == shape.hex(binding["words"])
        and hashlib.sha256(image.encode()).hexdigest() == binding["program_sha256"],
        "oscillator trial has a different program",
    )
    bits = [names.index(name) for name in pins["address_q"]]
    rows = csv.reader(io.StringIO(ev.read("rom-reads.csv")), strict=True)
    _require(next(rows, None) == ["edge", "sample_gt", "address", "word"], "ROM read header mismatch")
    seen = set()
    for i, (_, _, at) in enumerate(cycles):
        state = spec["expected"][i]["q"]
        address = sum(int(state[b]) << j for j, b in enumerate(bits))
        value = binding["words"][address]
        _require(next(rows, None) == [str(i), str(at), str(address), f"{value:0{shape.digits}x}"],
                 f"settled instruction ROM mismatch on edge {i}")
        seen.add(address)
    _require(next(rows, None) is None, "extra ROM readings")
    return dict(status="PASS", samples=len(cycles), addresses=sorted(seen),
                program_sha256=binding["program_sha256"])


def _locks(ev, spec, report, cycles, split, period):
    registers = spec["registers"]
    n = len(registers)
    count = 2 * n * len(cycles)
    limit = _integer(
        spec.get("lockLimit", spec["maxPeriod"]), "lockLimit", 1, 20_000_000
    )
    allowed = _integer(spec.get("maxSkew", limit), "maxSkew", 0, limit)
    tree = report["cts"]
    paths = report["clock_paths"]
    nominal = 2 * _integer(tree["insertion_rt"], "tree insertion", 1)
    longest = max(
        _integer(r[key], key)
        for r in paths.values()
        for key in ("master_rt", "slave_rt")
    )
    _require(2 * longest >= nominal, "impossible root insertion delay")
    last = [-1] * (2 * n)
    earliest, latest, spread, pair = limit, 0, 0, 0
    for i, row in enumerate(ev.rows("clock-skew.csv", _LOCKS, count)):
        wave, bit = divmod(i, n)
        edge, fall = divmod(wave, 2)
        phase = "fall" if fall else "rise"
        root = cycles[edge][fall]
        name = registers[bit]["name"]
        where = f"edge {edge} {phase} {name}"
        master, slave = _tick(row, "master_gt"), _tick(row, "slave_gt")
        skew = slave - master
        _match(
            row,
            where,
            edge=str(edge),
            segment="run" if edge < split else "resume",
            phase=phase,
            root_gt=str(root),
            bit=str(bit),
            name=name.replace('"', "_"),
            master_delay_gt=str(master - root),
            slave_delay_gt=str(slave - root),
            skew_gt=str(skew),
            master_locked=str(1 - fall),
            slave_locked=str(fall),
        )
        if not bit:
            first, final = master, master
        for side, t in enumerate((master, slave)):
            k = 2 * bit + side
            delta = t - root
            port = "slave_rt" if side else "master_rt"
            expected = nominal + 2 * (paths[name][port] - longest)
            _require(
                last[k] < t
                and 0 <= delta <= limit
                and delta < period // 2
                and delta == expected,
                f"{where} invalid {port} insertion or arrival order",
            )
            last[k] = t
            first, final = min(first, t), max(final, t)
            earliest, latest = min(earliest, delta), max(latest, delta)
        pair = max(pair, abs(skew))
        spread = max(spread, final - first)
    _require(
        spread <= allowed
        and latest == nominal
        and spread == 2 * _integer(tree["skew_rt"], "tree skew"),
        "measured lock spread or delay disagrees with CTS",
    )
    return {
        "skew_gt": spread,
        "max_pair_skew_gt": pair,
        "max_lock_spread_gt": spread,
        "insertion_gt": latest,
        "min_insertion_gt": earliest,
        "lock_waves": 2 * len(cycles),
        "lock_pairs": count,
    }


def _hold(ev, spec, meta, cycles, split, period, delay):
    pause = _integer(spec["pauseTicks"], "pauseTicks", 1, 20_000_000)
    duration = max(pause, (period + 1) // 2)
    frozen = spec["expected"][split - 1]
    minimum = _integer(meta["min_ticks"], "min_ticks", 1)
    limit = max(
        _integer(meta["settle_ticks"], "settle_ticks", 1),
        max(spec["sampleDelay"], spec.get("lockLimit", spec["maxPeriod"]))
        + minimum
        + _integer(meta["quiet_ticks"], "quiet_ticks"),
    )

    def drained(t, edge):
        _, fall, sample = cycles[edge]
        _require(
            max(fall + max(delay, minimum), sample) <= t <= fall + limit,
            f"incorrect drain time after edge {edge}",
        )

    start = None
    for j, row in enumerate(ev.rows("clock-hold.csv", _HOLD, duration + 1)):
        if j == 0:
            start = _tick(row, "tick")
            drained(start, split - 1)
        _match(
            row,
            f"hold tick {j}",
            tick=str(start + j),
            elapsed_gt=str(j),
            run="0",
            clock="0",
            root="0",
            observed_q=frozen["q"],
            observed=frozen["out"],
        )
    resumed = cycles[split][0] - (start + duration)
    _integer(
        resumed,
        "resume latency",
        1,
        _integer(
            spec.get("startupLimit", 2 * spec["maxPeriod"]),
            "startupLimit",
            1,
            20_000_000,
        ),
    )
    drained(_integer(meta["tick"], "final tick"), len(cycles) - 1)
    _match(meta, "hold duration", paused_hold_gt=duration)
    return {
        "pause_gt": duration,
        "hold_samples": duration + 1,
        "resume_latency_gt": resumed,
    }


def _lab(out, status):
    if (out / "lab.json").exists():
        lab = json.loads(
            (out / "lab.json").read_text(encoding="utf-8-sig"),
            object_pairs_hook=_unique,
        )
        for key, attr in [
            ("maxTicks", "max_ticks"),
            ("settleTicks", "settle_ticks"),
            ("minTicks", "min_ticks"),
            ("quietTicks", "quiet_ticks"),
            ("dynamic", "dynamic"),
            ("fast", "fast"),
            ("keepChunks", "keep_chunks"),
        ]:
            if key in lab:
                _match(status, "lab configuration", **{attr: lab[key]})


def _summary(report, result):
    period = result["period_gt"]
    # A completed project may have been published by an older version of
    # qualify.py that stored just the original five summary fields.
    game = report["game"]
    _require(game["status"] in {"RUNNING", "NOT_RUN", "PASS"}, "invalid release state")
    for key, row in [
        ("autonomous", report["autonomous"]),
        ("game.autonomous", game.get("autonomous")),
    ]:
        if row is None and key == "game.autonomous" and game["status"] != "PASS":
            continue
        if row["status"] == "NOT_RUN" and game["status"] != "PASS":
            _match(row, key, period_gt=period)
        else:
            required = {"status", "edges", "period_gt", "skew_gt", "pause_gt"}
            if "clock_trunk" in result:
                required.add("clock_trunk")
            _match(
                row,
                key,
                **{k: result[k] for k in required | (result.keys() & row.keys())},
            )


def _verify(out):
    ev = _Evidence(out)
    spec = ev.json("osc.json")
    status = ev.json("osc-status.json")
    # report.json changes from RUNNING to PASS after qualification. It is a
    # cross-reference, deliberately excluded from the stable trace digest.
    report = json.loads(
        (out / "report.json").read_text(encoding="utf-8-sig"), object_pairs_hook=_unique
    )
    registers = spec["registers"]
    names = [r["name"] for r in registers]
    n = len(names)
    count = len(spec["expected"])
    _require(
        n
        and all(isinstance(name, str) and name.strip() for name in names)
        and len({name.replace('"', "_") for name in names}) == n,
        "missing or duplicate register names",
    )
    _require(
        set(names) == report["clock_paths"].keys(), "register paths do not match taps"
    )
    _match(report, "report", registers=n, clocked_bits=n)
    _require(
        isinstance(report["clock"], str) and report["clock"].strip(),
        "missing clock name",
    )
    proof = report["formal"]
    _match(
        proof,
        "formal interface",
        status="PROVED",
        state_bits=n,
        clock=report["clock"],
        top=report["top"],
    )
    width = _integer(proof["output_bits"], "output bits", 1)
    _bits(
        spec["inputs"], _integer(proof["data_bits"], "input bits") + 1, "switch vector"
    )
    split = _integer(spec["pauseAfter"], "pauseAfter", 2, count - 2)
    period = _integer(spec["period_gt"], "period_gt", 4, 10_000_000)
    half_rt = _integer(spec["half_rt"], "half_rt", 1)
    _require(period == 4 * half_rt, "nominal ring period inconsistent with half_rt")
    mixed = spec.get("mode") == "mixed"
    if mixed:
        from . import mixed_clock
    else:
        _require(not report["cts"].get("bank_pulses"), "missing mixed clock mode")
        _match(report["cts"], "CTS", sinks=2 * n)
    _match(
        report["cts"]["source"],
        "CTS source",
        period_gt=period,
        half_rt=half_rt,
        root=spec["root"],
    )
    if "period_gt" in report.get("core", {}):
        _match(report["core"], "routed source", period_gt=period)
    pins = [_pin(spec[key]) for key in ("run", "root", "clock")]
    if spec.get("reset") is not None:
        pins.append(_pin(spec["reset"]))
        _bits(spec["resetQ"], n, "resetQ")
    if mixed:
        pins.extend(mixed_clock.controls(spec, report))
    else:
        for r in registers:
            pins.extend((_pin(r["master"]), _pin(r["slave"])))
            _match(
                report["clock_paths"][r["name"]],
                "lock pin " + r["name"],
                master=r["master"],
                slave=r["slave"],
            )
    _require(len(set(pins)) == len(pins), "duplicate switch or lock coordinates")
    _match(
        status,
        "Java status",
        status="PASS",
        phase="FINISHED",
        detail="complete",
        osc=True,
        osc_stage="DRAIN",
        reload=True,
        build_only=False,
        errors=0,
        vector=count - 1,
        total_vectors=count,
        root_rises=count,
        qualified_edges=count,
        lock_waves=count * 2 if any("master" in r for r in registers) else 0,
        q_bits=n,
        commands_placed=0,
    )
    _lab(out, status)
    cycles, pulse = _cycles(ev, spec, status, width, period, split)
    if mixed:
        activation = {}
        replay = _reference(out, spec, report, names, width, activation=activation)
        _require(replay, "missing physical replay of gated write events")
        wave = mixed_clock.locks(ev, spec, report, cycles, split, period,
                                 status=status, activation=activation)
    else:
        wave = _locks(ev, spec, report, cycles, split, period)
    _require(
        pulse["sample_delay_gt"] >= wave["insertion_gt"],
        "sample precedes the last rising lock transition",
    )
    _match(
        status,
        "measured skew",
        max_lock_spread_gt=wave["max_lock_spread_gt"],
        max_pair_skew_gt=wave["max_pair_skew_gt"],
    )
    pause = _hold(ev, spec, status, cycles, split, period, wave["insertion_gt"])
    if not mixed:
        replay = _reference(out, spec, report, names, width)
    reads = {}
    if spec.get("clock_link"):
        from ..verify.clockline import audit_oscillator
        reads["clock_trunk"] = audit_oscillator(
            ev.json("layout.json"), spec, cycles, ev.lines("osc-events.csv")
        )
    if (out / "program-rom.json").is_file() or (out / "rom-reads.csv").is_file():
        reads["program_rom"] = _program_reads(ev, names, spec, cycles)
    result = {
        **reads,
        "status": "PASS",
        "edges": count,
        "run_edges": split,
        "resumed_edges": count - split,
        "register_bits": n,
        "output_bits": width,
        **pulse,
        **wave,
        **pause,
        "physical_replay": replay,
        "evidence_sha256": ev.sha.hexdigest(),
    }
    _summary(report, result)
    return result


def verify(out: Path) -> dict:
    """Recompute a full trial from saved files or raise ValueError on any conflict."""
    try:
        return _verify(Path(out))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        csv.Error,
    ) as exc:
        raise ValueError(f"automatic clock evidence: {exc}") from exc
