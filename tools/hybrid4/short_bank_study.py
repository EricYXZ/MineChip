"""Reproducible non-production bench for two-layer 1R1W storage."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from random import Random

from rededa.pnr import near_bank, near_bank_lvs, near_bank_proof
from rededa.verify import levels, lvs, preview, ticks
from rededa.verify.cycle_activity import _CALLS
from rededa.verify.memory_ticks import WordMonitor

from . import short_bank, short_bank_proof as evidence
from .bank_guard_study import _file, _json
from .short_bank_proof import check


def _stimuli(contract, count, seed):
    rng = Random(seed)
    n = 1 << len(contract.write_address)
    # Write every physical address and every absent code. The second
    # sweep includes held writes and selecting a just-modified word.
    for i in range(count):
        row = i % n
        if i < n:
            enable = 1
            read = (3 * row + 1) % n
        else:
            enable = int(i % 3 == 0)
            read = row if enable else rng.randrange(n)
        yield rng.getrandbits(len(contract.data)), row, read, enable


def _boundaries(contract, e):
    width = len(contract.data)
    for ordinal, name in enumerate(contract.names):
        group, bit = divmod(ordinal, width)
        q = e.reg[name]["q"]
        suppress, sense = evidence._arm(e, q)
        yield q, e.reg[name]["d"], suppress, sense, contract.rows[group], bit


class _Readings:
    """Observe each actual contact before, within and after the write window."""

    def __init__(self, e, phy, devices, contract, tests, step):
        self.aperture = WordMonitor(phy.stats, devices, {}, 65536, ())
        self.step = step
        self.tests = tests
        self.inputs = contract
        self.phase = 0
        self.memory = dict.fromkeys(contract.rows, 0)
        self.cells = tuple(_boundaries(contract, e))
        self.out = tuple(e.outputs[n] for n in contract.outputs)
        self.roles = {}
        for q, d, mask, arm, *_ in self.cells:
            self.roles.update({q: "q", d: "d", mask: "suppress", arm: "sense"})
        self.roles.update(dict.fromkeys(self.out, "output"))
        check(len(self.roles) == len(self.cells) * 4 + len(self.out), "aliased measurement")
        self.last = {p: int(devices[p].initial > 0) for p in self.roles}
        self.present = self.last.copy()
        self.counts = Counter()
        self.excess = Counter()
        self.changed = Counter()
        self.opens = 0

    def read(self, point, value):
        role = self.roles[point]
        check(self.present[point] == value, f"wrong {role} or unsettled value at {point}")
        flips = self.counts[point]
        minimum = int(value != self.last[point])
        check(flips >= minimum, "missing phase endpoint change")
        if role in ("q", "d"):
            check(flips == minimum, f"extra {role} transition at {point}")
        self.changed[role] += flips
        self.excess[role] += flips - minimum
        self.last[point] = value

    def finish(self, until):
        while self.phase < until:
            d, wa, ra, enabled = self.tests[self.phase // 3]
            if self.phase % 3 == 1 and enabled and wa in self.memory:
                self.memory[wa] = d
                self.opens += len(self.out)
            for q, data, mask, arm, row, bit in self.cells:
                value = self.memory[row] >> bit & 1
                self.read(q, value)
                self.read(data, d >> bit & 1)
                self.read(mask, int(row != ra))
                self.read(arm, value * int(row == ra))
            for k, output in enumerate(self.out):
                self.read(output, self.memory.get(ra, 0) >> k & 1)
            self.phase += 1
            self.counts.clear()

    def changed_at(self, net, p, v):
        self.aperture.changed_at(net, p, v)
        self.finish(net.now // self.step)
        if p in self.present:
            self.present[p] = int(v > 0)
            self.counts[p] += 1


def activity(contract, pair, tests, step, *, read_delay=None, read_wave=None):
    e, phy = pair
    ready = {}
    if read_wave is not None:
        check(read_delay is None and len(read_wave["frames"]) == len(tests),
              "ambiguous read launch protocol")
        ready = {key: read_wave["initial"] >> bit & 1
                 for bit, key in enumerate(contract.read_address)}
    values = levels.settled(e, ready, {})
    levels.passive_levels(e, values)
    devices = preview.devices_for(e, values)
    watch = _Readings(e, phy, devices, contract, tests, step)
    pins = {name: q for q, name in e.inputs.items()}
    offsets = {}
    if read_delay is not None:
        check(len(read_delay) == len(contract.read_address)
              and all(type(t) is int and 0 <= 2*t < step for t in read_delay),
              "invalid physical read launch")
        offsets = dict(zip(contract.read_address, read_delay, strict=True))
    drive = []
    for i, (d, wa, ra, enable) in enumerate(tests):
        start = 3*i*step
        for bus, word in ((contract.data, d), (contract.write_address, wa),
                          (contract.read_address, ra), ((contract.enable,), enable)):
            if bus is contract.read_address and read_wave is not None:
                frame = read_wave["frames"][i]
                check(frame["final"] == ra, "bank stimulus disagrees with address cut")
                for gt, bit, value in frame["events"]:
                    check(0 <= gt < step and 0 <= bit < len(bus) and value in (0, 15),
                          "invalid read wavefront")
                    drive.append((start + gt, pins[bus[bit]], value))
                continue
            drive.extend((start + 2 * offsets.get(key, 0), pins[key], 15 * (word >> bit & 1))
                         for bit, key in enumerate(bus))
        drive.extend(((start+step, pins[e.clock], 15), (start+2*step, pins[e.clock], 0)))
    if offsets or read_wave is not None:
        drive.sort(key=lambda event: event[0])
    network = ticks.Network(devices, monitor=watch, event_limit=10_000_000, trace_limit=2)
    events = network.run(drive, 3*len(tests)*step)
    watch.finish(3*len(tests))
    pulses = watch.aperture
    check(
        not events["pending"] and not events["warning_counts"] and not pulses.active
        and pulses.opened == pulses.closed == watch.opens,
        "unclosed, missing or extra physical write window: " + str(events["warning_counts"]),
    )
    changes = events["changes_by_kind"]
    calls = sum(_CALLS.get(k, 0) * n for k, n in changes.items()) + 2*watch.opens*_CALLS["repeater"]
    return dict(
        edges=len(tests), changes=events["predicted_changes"], peak=events["peak_changes_per_gt"],
        modeled_calls_per_edge=calls / len(tests),
        changes_by_kind=changes, contacts=dict(watch.changed), extra_edges=dict(watch.excess),
        actual_openings=pulses.opened, actual_closings=pulses.closed,
        final_memory_sha256=sha256(_json(watch.memory)).hexdigest(),
    )


def timing(master, pair, contract):
    """Compare placement estimates with every real pin-to-output path."""
    e, _ = pair
    first = {}
    last = {}
    qmap = {r["q"] for r in e.reg.values()}
    for p in e.order:
        fan = e.inputs_by_device[p]
        if p in e.inputs and e.inputs[p] in contract.read_address:
            first[p] = last[p] = 0
        elif p not in e.clocks:
            d = e.delay.get(p, 0)
            ds = [first[q] for q in fan if q in first]
            if ds:
                first[p] = min(ds)+d
                last[p] = max(last[q] for q in fan if q in last)+d
    state = {}
    for p in e.order:
        if p in qmap:
            state[p] = 0
        elif p not in e.clocks:
            parents = [state[q] for q in e.inputs_by_device[p] if q in state]
            if parents:
                state[p] = max(parents) + e.delay[p]
    if master.aligned:
        for _, _, mask, _, _, _ in _boundaries(contract, e):
            check(first[mask] == last[mask], "read row has unequal address arrival times")
    report = []
    for i, name in enumerate(contract.outputs):
        q = e.outputs[name]
        read, stored = master.spec.read_bounds(i)
        baseline = read + 2 * (master.spec.addr_bits - 1)
        check(
            baseline == last[q] and stored == state[q],
            f"estimated read delay differs on bit {i}: {(baseline, stored)} != {(last[q], state[q])}",
        )
        report.append(dict(pin=q, address_min_rt=first[q], address_max_rt=last[q], q_rt=state[q]))
    return report


def crossfeed(master, original, contract, folder, replay):
    """Add a real ~D OR into a read mask. All-zero stored data hides the error."""
    damaged = deepcopy(master)
    e, _ = original
    _, d, mask, _, _, _ = next(_boundaries(contract, e))
    base = lvs.shift(mask, e.dirs[mask])
    p = lvs.shift(base, lvs.DOWN)
    check(p not in damaged.blocks and e.driven[lvs.shift(p, lvs.DOWN)] == [d],
          "no direct tap from D to the selected read word")
    damaged.put(p, "redstone_torch")
    trial = near_bank_lvs._probe(damaged)
    bad = evidence.prove(contract, trial, folder, replay=replay, expected="COUNTEREXAMPLE")
    return dict(point=p, defect="D backfeed through an additional read mask", result=bad)


def run(folder, rows, width, *, packed=True, align=True, count=32, pad=0,
        seed=0x53424B, taps=(), replay=False, full=False, negative=False,
        shared=False, share_data=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    args = dict(rows=tuple(rows), width=width, q_y=40, clock_pad_rt=pad)
    baseline = near_bank.make(**args, groups=1, south_read=True)
    master = short_bank.make(**args, packed=packed, align=align, read_taps=taps,
                             shared=shared, share_data=share_data)
    old = near_bank_lvs._probe(baseline)
    contract = evidence.boundary(baseline, old)
    left = evidence.metrics(baseline, old)
    check(master.inputs.keys() == baseline.inputs.keys()
          and master.outputs.keys() == baseline.outputs.keys()
          and master.registers.keys() == baseline.registers.keys(),
          "external ports or state identities changed")
    trial = near_bank_lvs._probe(master)
    right = evidence.metrics(master, trial)
    pins = timing(master, trial, contract)
    stimuli = list(_stimuli(contract, count, seed))
    check(count > 0, "the dynamic screen requires at least one active edge")
    step = max(left["max_settle_gt"], right["max_settle_gt"]) + 16
    before = activity(contract, old, stimuli, step)
    after = activity(contract, trial, stimuli, step)
    check(before["final_memory_sha256"] == after["final_memory_sha256"]
          and before["actual_openings"] == after["actual_openings"],
          "an externally visible state transition changed")
    report = dict(
        format="minechip/staggered-array-study-1", status="SCREENED", scope="standalone, no JVM",
        recipe=dict(**args, packed=packed, align=align, count=count, seed=seed,
                    read_taps=taps, full=full, negative=negative),
        contract=asdict(contract), baseline=left, proposed=right, read_delays=pins,
        baseline_events=before, proposed_events=after, phase_gt=step,
        stimuli_sha256=sha256(_json(stimuli)).hexdigest(),
    )
    # Keep the original study's exact replay schema when neither fork is used.
    if shared or share_data:
        report["recipe"].update(shared=shared, share_data=share_data)
    body = dict(clock=master.clock, inputs=master.inputs, outputs=master.outputs,
                registers=master.registers, blocks=[[*p, raw] for p, raw in sorted(master.blocks.items())])
    report["body_sha256"] = _file(folder / "electrodes.json", body, replay)
    report["proof"] = evidence.prove(contract, trial, folder / "endpoints", replay=replay)
    if negative:
        report["crossfeed"] = crossfeed(master, trial, contract, folder / "crossfeed", replay)
    if full:
        out = folder / "master"
        if not replay:
            near_bank_proof.prove(master, out, timeout_ms=180000)
        report["native"] = near_bank_proof.replay(out, timeout_ms=180000)
    _file(folder / "study.json", report, replay)
    return report


def main(argv=None):
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--rows", type=int, default=31)
    parser.add_argument("--first-row", type=int, default=1)
    parser.add_argument("--width", type=int, default=32)
    parser.add_argument("--count", type=int, default=64)
    parser.add_argument("--pad", type=int, default=0)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--unpacked", action="store_true")
    parser.add_argument("--unaligned", action="store_true")
    parser.add_argument("--shared", action="store_true")
    parser.add_argument("--share-data", action="store_true")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    rows = range(args.first_row, args.first_row + args.rows)
    record = run(
        args.out, rows, args.width, packed=not args.unpacked, align=not args.unaligned,
        count=args.count, pad=args.pad, replay=args.replay, full=args.full, negative=args.negative,
        shared=args.shared, share_data=args.share_data,
    )
    print(json.dumps({k: v for k, v in record.items() if k not in ("native", "contract", "read_delays")},
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
