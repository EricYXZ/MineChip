"""Executable event protocol and continuous, closed-loop GT checks."""

from __future__ import annotations

from collections import defaultdict
import re

from . import device_lab, event_links
from .. import lvs
from ..frontend.events import require


def _eval(g, inputs, state):
    values = {1: 1}
    values.update({v: inputs[k] for k, v in g.inputs.items()})
    values.update({v: state[k] for k, v in g.state_bits.items()})

    def bit(i):
        return values[abs(i)] ^ (i < 0)

    for i, (op, args) in g.nodes.items():
        if i in values:
            continue
        require(op in ("OR", "XOR"), f"unsupported operation {op}")
        values[i] = int(any(map(bit, args))) if op == "OR" else bit(args[0]) ^ bit(args[1])
    return [{k: bit(v) for k, v in table.items()} for table in (g.next_bits, g.outputs)]


def _packed(values):
    return "".join(str(v) for v in values.values())


def _expand(design, updates):
    g = design.graph
    values = dict.fromkeys(g.inputs, 0)
    latch = {b["enable"][0] for b in design.banks.values() if b["latch"]}
    for delta in updates:
        require(isinstance(delta, dict), "each step must be an object of lever names and values")
        bits = {}
        for k, v in delta.items():
            names = [k] if k in values else g.ports.get(k, (None, ()))[1]
            require(
                names
                and all(pin in values and pin not in bits for pin in names)
                and type(v) is int
                and 0 <= v < (1 << len(names)),
                f"unknown, duplicated or out-of-range input {k}",
            )
            bits.update({pin: (v >> i) & 1 for i, pin in enumerate(names)})
        changed = {k for k, v in bits.items() if v != values[k]}
        if changed.intersection(design.clocks):
            require(
                changed.issubset(design.clocks),
                "settle data, reset and enable before changing clocks",
            )
        if changed.intersection(set(design.resets) | latch):
            require(len(changed) == 1, "operate latch and asynchronous reset pins separately")
        values.update(bits)
        yield values.copy()


def program(design):
    """Exercise inhibit, data changes during high, reset and same-step transfers."""
    controls = {b["enable"][0]: b["enable"][1] for b in design.banks.values() if b["enable"]}
    data = [k for k in design.graph.inputs if k not in {*controls, *design.clocks, *design.resets}]
    plan = [{}]
    pins = dict.fromkeys(design.graph.inputs, 0)

    def set_pins(changes):
        if any(pins[k] != v for k, v in changes.items()):
            plan.append(changes)
            pins.update(changes)

    def enable(on):
        for k, high in controls.items():
            set_pins({k: high if on else 1 - high})

    def word(value):
        changes = {k: (value >> i) & 1 for i, k in enumerate(data)}
        # If a transparent latch sees combinational D logic, two data
        # changes can arrive on different ticks. Use one input per step
        # unless the bank has independent, direct data contacts.
        if any(b["latch"] and pins[b["enable"][0]] for b in design.banks.values()):
            from ..frontend.events import specialize

            for bit, bank in design.banks.items():
                if not bank["latch"]:
                    continue
                data_pin = specialize(
                    design.graph, design.graph.next_bits[bit], dict([bank["enable"]])
                )
                if abs(data_pin) not in design.graph.inputs.values():
                    for pin, v in changes.items():
                        set_pins({pin: v})
                    return
        set_pins(changes)

    def clocks(high, ports=None):
        set_pins(dict.fromkeys(ports or design.clocks, int(high)))

    for k, high in design.resets.items():
        set_pins({k: 1 - high})
    enable(False)
    word(-1)
    clocks(True)
    enable(True)
    word(0)
    clocks(False)
    word(-1)
    for k in design.clocks:
        clocks(True, [k])
        enable(False)
        word(0)
        clocks(False, [k])
        enable(True)
        word(-1)
    for value in (0, 1, -1, 0x55, 0xAA, -1):
        word(value)
        clocks(True)
        clocks(False)
    for k, high in design.resets.items():
        set_pins({k: high})
        clocks(True)
        word(0)
        clocks(False)
        word(-1)
        set_pins({k: 1 - high})
        clocks(True)
        set_pins({k: high})
        set_pins({k: 1 - high})
        clocks(False)
    enable(False)
    word(0)
    clocks(True)
    clocks(False)
    for k in design.graph.inputs:
        set_pins({k: 0})
    return plan


def run(design, net, updates):
    require(isinstance(updates, list) and 1 <= len(updates) <= 1024, "use 1..1024 steps")
    rows = list(_expand(design, updates))
    state = net.idle.copy()
    prev = dict.fromkeys(net.inputs, 0)
    cases = []
    probes = [r[key] for r in net.returns.values() for key in ("d", "lock", "store")]
    monitors = ["edge." + k for k in net.clocks] + ["lock." + k for k in net.states]
    monitors.extend("toggle." + k for k in net.bulbs)
    monitors.extend("root." + k for k in net.feeds)
    monitors.extend(net.rail_watches)
    evidence = net.waveform(rows)
    require(
        not (set(evidence["warning_counts"]) - {"GLITCH"}),
        "incomplete GT trace or an observer/torch failed",
    )
    samples = evidence["samples"]
    cursor = suppressed = writes = pulses = transitions = 0
    for i, row in enumerate(rows):
        flags = {k: int(row[k] and not prev[k]) for k in net.clocks}
        old, prev = prev, row
        inputs = {**row, **flags}
        next_q, _ = _eval(design.graph, inputs, state)
        _, output = _eval(design.graph, row, next_q)
        opened = net.steady(inputs, state, edge=True)
        values = net.steady(row, next_q)
        changes = defaultdict(list)
        start = i * net.period + 1
        while cursor + 1 < len(samples) and samples[cursor + 1]["gt"] <= (i + 1) * net.period:
            a, b = samples[cursor : cursor + 2]
            for k, v in b["signals"].items():
                if v != a["signals"][k]:
                    changes[k].append([b["gt"] - start, int(bool(v))])
            cursor += 1
        event_links.check(net, changes)
        levels = samples[cursor]["signals"]
        for k, p in net.outputs.items():
            require(
                values[p] == output[k] and levels[k] == 15 * output[k],
                f"output {k} incorrect at step {i}",
            )
        for k, rise in flags.items():
            if k in net.feeds:
                manual = 2 * (net.feeds[k]["manual_rt"] - 3)
                require(
                    changes["root." + k] == ([[manual, row[k]]] if row[k] != old[k] else []),
                    f"{k}: missed manual edge",
                )
            t = 2 * (net.pulses[k]["fast_rt"] + 1)
            expected = [[t, 1], [t + 8, 0]] if rise else []
            require(changes["edge." + k] == expected, f"detector {k} failed at step {i}")
            pulses += rise
        for k, r in net.returns.items():
            timing = net.routes[k]
            lock = r["lock"]
            active = not opened[lock]
            if k in net.bulbs:
                after = state[k] ^ opened[r["gate"]]
                t = 2 * (timing["open_rt"] + 1)
                toggle = after != state[k]
                require(
                    changes["toggle." + k] == ([[t, 1], [t + 8, 0]] if toggle else [])
                    and changes["bulb." + k] == ([[t, after]] if toggle else [])
                    and levels["bulb." + k] == 15 * after,
                    f"wrong copper pulse or retained state at {k}, step {i}",
                )
            else:
                after = int(opened[r["d"]] if active else state[k])
            require(after == next_q[k], f"extracted write mismatch for {k} at step {i}")
            q = changes["q." + k]
            require(
                levels["q." + k] == 15 * after and len(q) == int(state[k] != after),
                f"lost or repeated transition at {k}, step {i}",
            )
            transitions += len(q)
            require(levels["lock." + k] == 15 * values[lock], f"unrecovered gate {k} at step {i}")
            window = changes["lock." + k]
            if flags.get(timing["clock"]):
                capture = active and values[lock]
                start_rt = timing["open_rt"]
                expected = [[2 * start_rt, 0], [2 * start_rt + 8, 1]] if capture else []
                require(window == expected, f"unsafe capture window {k} at step {i}: {window}")
                writes += int(capture)
                suppressed += int(not capture)
            else:
                require(len(window) <= 1, f"uncommanded write pulse at {k}, step {i}")
        cases.append(
            dict(
                drive=_packed(row),
                observed=_packed(output),
                state=_packed(next_q),
                probes="".join("f" if values[p] else "0" for p in probes),
                watches=[changes[k] for k in monitors],
                changes=[changes["q." + k] for k in net.states],
            )
        )
        state = next_q
    forecast = {
        k: evidence[k]
        for k in ("scope", "predicted_changes", "peak_changes_per_gt", "changes_by_kind", "pending")
    }
    forecast.update(
        edge_pulses=pulses,
        open_windows=writes,
        inhibited_windows=suppressed,
        state_transitions=transitions,
        pulse_gt=8,
        windows="PASS",
    )
    return cases, forecast, evidence, probes


class Board(device_lab.Board):
    def tests(self, cases):
        raw = super().tests(cases)
        if not any("pulses" in c for c in cases):
            return raw
        out = []
        vectors = iter(cases)
        for line in raw.decode().splitlines():
            out.append(line)
            if line.startswith("test "):
                for pin, start, stop in next(vectors).get("pulses", ()):
                    out.append(f"pulse {pin} {start} {stop}")
        return ("\n".join(out) + "\n").encode()

    def _check_events(self, events, lines, timing, name):
        super()._check_events(events, lines, timing, name)
        pulses = sorted(
            (
                int(r["vector"]),
                int(r["tick"]) - int(timing[int(r["vector"])]["start_tick"]),
                r["detail"],
            )
            for r in events
            if r["kind"] == "PULSE"
        )
        expected = sorted(
            (i, t, f"{pin} {level}")
            for i, line in enumerate(lines)
            for pin, start, stop in line.get("pulses", ())
            for v in (int(line["drive"][pin]),)
            for t, level in ((start, 1 - v), (stop, v))
        )
        require(pulses == expected, "missing, extra or mistimed lever pulse")
        actual = defaultdict(list)
        for row in events:
            m = re.fullmatch(r"([QW])([0-9]+)", row["kind"])
            if not m:
                continue
            i = int(row["vector"])
            require(0 <= i < len(lines), "event outside test vector")
            gt = int(row["tick"]) - int(timing[i]["start_tick"])
            require(0 < gt < self.period, f"late {row['kind']} event")
            k, j = m[1], int(m[2])
            pos = (self.states if k == "Q" else self.watches)[j]
            kind, attrs = lvs.parse(
                row["detail"].split("Block{minecraft:", 1)[1].replace("}", "", 1)
            )
            require(
                kind == lvs.parse(self.blocks[pos])[0]
                and attrs.get("powered") in ("true", "false"),
                f"invalid event block at {pos}",
            )
            actual[i, k, j].append(
                [gt, int(attrs["powered"] == "true"), int(attrs.get("lit") == "true")]
            )
        for i, line in enumerate(lines):
            for j, expected in enumerate(line["watches"]):
                got = actual[i, "W", j]
                require(
                    [v[:2] for v in got] == expected,
                    f"{name} step {i} W{j} window {got}, expected {expected}",
                )
            for j, expected in enumerate(line["changes"]):
                goal = [[t + off, power, v] for t, v in expected for off, power in ((0, 1), (2, 0))]
                got = actual[i, "Q", j]
                require(got == goal, f"{name} step {i} Q{j} pulses {got}, expected {goal}")
