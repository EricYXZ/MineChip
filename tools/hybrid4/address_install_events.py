"""Clock a real placed CPU through STEP, checking both read response epochs.

The firmware and launch states come from the original signed body. The
archive is a stimulus, not proof. Physical register transitions and every
read suppression, selected contribution and bitline are checked separately.
No active control is injected directly into the memory.
"""
from __future__ import annotations

from collections import Counter
from graphlib import TopologicalSorter
from hashlib import sha256

from rededa.verify import levels, lvs, preview, ticks
from rededa.verify.cycle_activity import _Meter
from rededa.verify.memory_ticks import WordMonitor

from . import short_bank_wave
from .address_install import point
from .bank_guard_study import _json
from .short_bank_proof import _arm, check


def _initial(e, data, idle):
    """Restore all additional actual controls after the quiescent timing cut."""
    values = levels.settled(e, data, idle)
    levels.passive_levels(e, values)
    control = {q: tuple(p for p in parents if p not in values)
               for q, parents in e.inputs_by_device.items() if q not in values}
    for q in TopologicalSorter(control).static_order():
        check(q in control and q not in e.locks and e.kind(q) in lvs.TORCH | {"repeater"},
              "unbound active device in the auxiliary timing component")
        values[q] = int(any(values[p] for p in e.pin(q))) ^ int(e.kind(q) in lvs.TORCH)
    return preview.devices_for(e, values)


class _Audit:
    """Sample all memory and CPU state before each new physical write aperture."""

    def __init__(self, e, device, stats, osc, projection, area, contract, oracle,
                 *, guard=None, test_count=None):
        self.root = tuple(e.oscillator["root"])
        self.step = osc["period_gt"]
        self.clock = stats["cts"]["insertion_rt"]
        self.monitor = WordMonitor(stats, device, {}, 65536, ())
        self.pulse_nodes = self.monitor.pulse_nodes
        self.names = [r["name"] for r in osc["registers"]]
        self.reg = {n: r["q"] for n, r in e.reg.items()}
        self.out = tuple(e.outputs[k] for k in e.layout["outputs"])
        self.probes = set(self.reg.values())
        check(len(self.names) == len(self.reg) == len(set(self.names)) == len(self.probes)
              and set(self.names) == set(self.reg), "unbound full-chip Q or response oracle")
        count = len(osc["expected"]) if test_count is None else test_count
        check(1 <= count <= len(osc["expected"]) == len(projection["observations"]),
              "invalid captured firmware edge count")
        self.rows = osc["expected"][:count]
        self.sources = tuple(source[1] for source in projection["sources"])
        ordinals = [self.names.index(name) for name in self.sources]
        check(["".join(r["q"][i] for i in ordinals) for r in self.rows]
              == projection["observations"][:count], "changed physical Q launch challenge")
        info = e.layout["near_banks"][area]
        self.wires = {}
        for ordinal, name in enumerate(contract.names):
            p = e.reg[info["names"][name]]["q"]
            row, j = divmod(ordinal, len(contract.outputs))
            mismatch, selected = _arm(e, p)
            self.wires[p] = ("q", contract.rows[row], j)
            self.wires[mismatch] = ("suppress", contract.rows[row], j)
            self.wires[selected] = ("sense", contract.rows[row], j)
        self.outlets = tuple(e.driven[tuple(info["outputs"][n])][0] for n in contract.outputs)
        for i, q in enumerate(self.outlets):
            self.wires[q] = ("output", None, i)
        self.front = tuple(lvs.shift(tuple(info["inputs"][n]), lvs.SIDE["south"])
                           for n in contract.read_address)
        for i, q in enumerate(self.front):
            self.wires[q] = ("address", None, i)
        check(len(self.wires) == 3 * len(contract.names) + len(self.outlets) + len(self.front),
              "aliased read or memory state probes")
        self.current = {q: int(device[q].initial > 0) for q in self.wires}
        self.previous = self.current.copy()
        self.indices = {p: self.names.index(e.qpins[p]) for p in self.wires
                        if self.wires[p][0] == "q"}
        self.old = oracle["initial"]
        self.addresses = [r["final"] for r in oracle["frames"][:count]]
        self.gates, self.timing = set(), guard
        if guard is not None:
            for local, driver in guard["address_locks"]:
                p, side = point(local, info["offset"]), point(driver, info["offset"])
                check(p in self.front and e.locks[p] == side and device[side].initial == 0,
                      "missing, aliased or pre-asserted entrance gate")
                self.gates.add(side)
            check(len(self.gates) == len(self.front), "hidden or shared hold")
        self.split = 2 * (self.clock + oracle["q_settle_rt"])
        self.phases = self.root_count = self.falling = 0
        self.start = self.last_rise = None
        self.totals = Counter()
        self.excess = Counter()
        self.edges = Counter()
        self.pulses = Counter()
        self.array_data = {e.reg[n]["d"] for n in info["names"].values()}
        self.d_edges = Counter()
        self.trace = []
        self.state = {q: int(device[q].initial > 0) for q in self.probes | set(self.out)}
        self.q_initial = self.state.copy()
        self.q_edges = Counter()

    def _sample(self, index, read):
        row = self.rows[index]
        bits = row["q"]
        check(len(bits) == len(self.names), "incomplete state observation")
        address = self.addresses[index] if read else self.old
        words = {}
        for q, ordinal in self.indices.items():
            _, code, bit = self.wires[q]
            words[code] = words.get(code, 0) | (int(bits[ordinal]) << bit)
        for q, (role, code, bit) in self.wires.items():
            data = words.get(code, 0) >> bit & 1
            if role == "q":
                expected = data
            elif role == "suppress":
                expected = int(code != address)
            elif role == "sense":
                expected = data * int(code == address)
            elif role == "output":
                expected = words.get(address, 0) >> bit & 1
            else:
                expected = address >> bit & 1
            check(self.current[q] == expected, f"unsettled {role} at {q}, edge {index}, phase {int(read)}")
            flips = self.edges[q]
            required = int(self.previous[q] != expected)
            check(flips >= required, "a physical memory transition was not observed")
            self.excess[role] += flips - required
            self.totals[role] += flips
            self.previous[q] = expected
        self.edges.clear()
        if read:
            actual = "".join(str(self.state[self.reg[k]]) for k in self.names)
            output = "".join(str(self.state[k]) for k in self.out)
            check(actual == bits and output == row["out"], f"full-chip response differs at edge {index}")
            self.trace.append([actual, output])
            for q in self.probes:
                minimum = int(self.q_initial[q] != self.state[q])
                check(self.q_edges[q] == minimum, "an architectural state made an extra transition")
                self.q_initial[q] = self.state[q]
            self.q_edges.clear()
            self.old = address

    def finish(self, gt):
        if self.start is None:
            return
        while self.phases < 2 * len(self.rows):
            index, read = divmod(self.phases, 2)
            limit = self.start + index * self.step + (self.step if read else self.split)
            if gt < limit:
                return
            self._sample(index, bool(read))
            self.phases += 1

    def changed_at(self, net, q, value):
        self.finish(net.now)
        self.monitor.changed_at(net, q, value)
        self.meter.changed_at(net, q, value)
        if q == self.root:
            if value:
                if self.start is None:
                    self.start = net.now
                check(net.now == self.start + self.step * self.root_count, "unexpected STEP rising edge")
                self.last_rise = net.now
                self.root_count += 1
            else:
                check(self.last_rise is not None and net.now == self.last_rise + self.step // 2,
                      "physical high half-phase differs")
                self.falling += 1
        if q in self.gates:
            moment = self.timing["close_rt" if value else "release_rt"]
            check(self.last_rise is not None and net.now == self.last_rise + 2*(self.clock + moment),
                  "the real read close/release phase differs from the measured one")
            self.pulses[q, bool(value)] += 1
        if q in self.wires:
            self.edges[q] += 1
            self.current[q] = int(value > 0)
        if q in self.state:
            self.state[q] = int(value > 0)
            if q in self.probes:
                self.q_edges[q] += 1
        if q in self.array_data:
            self.d_edges[q] += 1


def measure(e, stats, osc, projection, area, contract, *, q_read_max_rt, guard=None,
            reverse=False, count=None):
    """Issue true manual clock edges and leave all read and write wiring connected."""
    check(osc.get("reset") is None and osc["period_gt"] == e.oscillator["period_gt"],
          "the study requires the archived, already initialized clock contract")
    oracle = short_bank_wave.wave(projection, projection["observations"], reverse=reverse)
    # Charge every Q after the end of its four-RT aperture and through the
    # longest real return path, with two RT for the physical sample itself.
    oracle["q_settle_rt"] = q_read_max_rt + 7
    from .address_capture import bounds

    earliest = guard["release_rt"] if guard else bounds(projection)["first_rt"]
    check(oracle["q_settle_rt"] < earliest, "read sample epochs overlap")
    data = dict(zip(e.layout["inputs"], map(int, osc["inputs"]), strict=True))
    check(not data[e.clock], "start with manual STEP low")
    devices = _initial(e, data, e.layout.get("idle_state", {}))
    monitor = _Audit(e, devices, stats, osc, projection, area, contract, oracle,
                     guard=guard, test_count=count)
    n = len(monitor.rows)
    step = osc["period_gt"]
    pin = tuple(e.layout["inputs"][e.clock])
    drives = [(i*step+j*step//2, pin, 15*(1-j)) for i in range(n) for j in (0, 1)]
    stop = (n + 1) * step
    monitor.meter = _Meter(e, devices, 0, stop)
    if reverse:
        devices = dict(reversed(tuple(devices.items())))
    engine = ticks.Network(devices, monitor=monitor, trace_limit=2, event_limit=10_000_000)
    result = engine.run(drives, stop)
    monitor.finish(stop)
    check(not result["pending"] and not result["warning_counts"]
          and monitor.root_count == monitor.falling == monitor.meter.edges == n
          and monitor.phases == n * 2 and not monitor.monitor.active
          and monitor.monitor.opened == monitor.monitor.closed,
          "unstable manual run: " + str(result["warning_counts"]))
    check(all(monitor.pulses[q, v] == n for q in monitor.gates for v in (True, False)),
          "a protected bit missed or duplicated a phase")
    return dict(
        scope="manual GT projection over the complete physical processor",
        edges=n, root_gt=monitor.start, period_gt=step, reverse=reverse,
        measured=monitor.meter.report(n), openings=monitor.monitor.opened,
        closings=monitor.monitor.closed, changes=dict(monitor.totals),
        extra_edges=dict(monitor.excess), write_data_edges=monitor.d_edges.total(),
        control_edges=monitor.pulses.total(), states=len(e.reg),
        trace_sha256=sha256(_json(monitor.trace)).hexdigest(),
    )
