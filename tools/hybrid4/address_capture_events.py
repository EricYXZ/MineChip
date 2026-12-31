"""GT checks of the physical address hold on both clock edges."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256

from rededa.pnr import near_bank_lvs
from rededa.verify import lvs, ticks
from rededa.verify.cycle_activity import _CALLS

from . import address_capture_inspect as physical
from .bank_guard_study import _json
from .short_bank_proof import check
from .short_bank_study import _Readings


class _Monitor(_Readings):
    """Check separate old-address write-through and new-address epochs."""

    def __init__(self, e, native, circuit, contract, tests, wave, period, split, capture, edge):
        super().__init__(*native, circuit, contract, tests, period)
        self.split = split
        self.old_address = wave["initial"]
        self.capture = capture
        self.edge = edge
        self.gate_times = Counter()
        self.gates = {q for _, q in capture["address_locks"]} if capture else set()
        levers = {name: p for p, name in e.inputs.items()}
        self.front = tuple(lvs.shift(levers[n], lvs.SIDE["south"], 2)
                           for n in contract.read_address)
        self.output_time = dict(zip(self.out, capture["output_rt"], strict=True)) if capture else {}
        for q in self.front:
            check(circuit[q].kind == "repeater" and q not in self.present, "missing real read latch")
            self.present[q] = self.last[q] = int(circuit[q].initial > 0)
            self.roles[q] = "address"

    def finish(self, now):
        while self.phase < 2 * len(self.tests):
            index, read = divmod(self.phase, 2)
            limit = index * self.step + (self.step if read else self.split)
            if now < limit:
                break
            d, wa, ra, enabled = self.tests[index]
            if not read and enabled and wa in self.memory:
                self.memory[wa] = d
                self.opens += len(self.out)
            addr = ra if read else self.old_address
            for q, data, mask, arm, row, bit in self.cells:
                value = self.memory[row] >> bit & 1
                self.read(q, value)
                self.read(data, d >> bit & 1)
                self.read(mask, int(row != addr))
                self.read(arm, value * int(row == addr))
            for j, p in enumerate(self.front):
                self.read(p, addr >> j & 1)
            for j, p in enumerate(self.out):
                self.read(p, self.memory.get(addr, 0) >> j & 1)
            if read:
                self.old_address = addr
            self.phase += 1
            self.counts.clear()

    def changed_at(self, net, p, v):
        self.aperture.changed_at(net, p, v)
        self.finish(net.now)
        if p in self.gates:
            row, gt = divmod(net.now, self.step)
            target = self.capture["close_rt" if v else "release_rt"]
            check(row < len(self.tests) and gt == self.edge + 2 * target,
                  "late, repeated or incorrectly phased address lock")
            self.gate_times[p, bool(v)] += 1
        if p in self.present:
            if p in self.output_time and net.now % self.step >= self.split:
                check(net.now % self.step == self.edge + 2 * self.output_time[p],
                      "an address-dependent output moved outside its predicted aperture")
            self.present[p] = int(v > 0)
            self.counts[p] += 1


def run(master, native, contract, wave, writes, limits, *, guarded=None, reverse=False,
        high_rt=None, low_rt=None):
    """Consume physical address events, never replace them with simultaneous words."""
    e, capture = guarded if guarded else (native[0], None)
    timing = near_bank_lvs._measure(master, *native)
    delay = timing["clock_delay_rt"]
    half = limits["half_rt"]
    rising = 2 * max(2, max(t.get("setup_rt", 0) for t in timing["inputs"].values()) - delay + 2)
    high = half if high_rt is None else high_rt
    low = half if low_rt is None else low_rt
    period = 2 * (high + low)
    check(high >= half and low >= half, "insufficient high or low phase")
    edge = rising + 2 * delay
    split = edge + 2 * (timing["q_read_max_rt"] + 7)
    check(split < edge + 2 * limits["first_rt"], "write and read response epochs overlap")
    if capture:
        check(edge + 2 * (max(capture["output_rt"]) + 2) < period,
              "this pulse schedule samples before readout")
    body = physical.devices(e, native, contract, wave["initial"])
    pins = {name: q for q, name in e.inputs.items()}
    tests = []
    drives = []
    spans = limits.get("contacts", [(limits["first_rt"], limits["last_rt"])] * len(contract.read_address))
    check(len(spans) == len(contract.read_address), "incorrect physical read bus width")
    for i, (write, frame) in enumerate(zip(writes, wave["frames"], strict=True)):
        d, wa, _, we = write
        origin = i * period
        tests.append((d, wa, frame["final"], we))
        for bus, word in ((contract.data, d), (contract.write_address, wa), ((contract.enable,), we)):
            drives.extend((origin, pins[k], 15*(word >> bit & 1)) for bit, k in enumerate(bus))
        drives.extend(((origin + rising, pins[e.clock], 15),
                       (origin + rising + 2 * high, pins[e.clock], 0)))
        for gt, bit, value in frame["events"]:
            check(type(bit) is int and 0 <= bit < len(spans) and value in (0, 15)
                  and 2 * spans[bit][0] <= gt <= 2 * spans[bit][1] and gt % 2 == 0,
                  "read event arrived outside its physical envelope")
            drives.append((origin + edge + gt, pins[contract.read_address[bit]], value))
    check(bool(tests), "an empty drive stream proves nothing")
    if reverse:
        drives.reverse()
        body = dict(reversed(tuple(body.items())))
    observer = _Monitor(e, native, body, contract, tests, wave, period, split, capture, edge)
    queue = ticks.Network(body, monitor=observer, event_limit=10_000_000, trace_limit=2)
    stop = len(tests) * period + edge + 2 * limits["last_rt"] + 32
    trace = queue.run(drives, stop)
    observer.finish(stop)
    pulses = observer.aperture
    check(not trace["pending"] and not trace["warning_counts"] and not pulses.active
          and pulses.opened == pulses.closed == observer.opens,
          "write or quiescence failure: " + str(trace["warning_counts"]))
    for q in observer.gates:
        check(observer.gate_times[q, True] == observer.gate_times[q, False] == len(tests),
              "missing address lock interval")
    gate_edges = observer.gate_times.total()
    calls = sum(_CALLS.get(k, 0) * n for k, n in trace["changes_by_kind"].items())
    calls += (2 * observer.opens + gate_edges) * _CALLS["repeater"]
    return dict(
        cycles=len(tests), changes=trace["predicted_changes"], peak=trace["peak_changes_per_gt"],
        modeled_calls_per_edge=calls / len(tests), changes_by_kind=trace["changes_by_kind"],
        contacts=dict(observer.changed), extra_edges=dict(observer.excess),
        clock_rise_gt=rising, high_rt=high, low_rt=low, gate_edges=gate_edges,
        write_opens=pulses.opened, write_closes=pulses.closed,
        final_memory_sha256=sha256(_json(observer.memory)).hexdigest(),
    )
