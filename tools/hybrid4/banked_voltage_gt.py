"""Whole-array event model with byte strobes and all real unlabelled control fanouts.

Retain every value change, including events on internal mask branches. This
is a static candidate screen. Only a separate Java series can admit it.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
import gzip
from itertools import product
from pathlib import Path
from random import Random
from struct import Struct

from rededa.verify.ticks import Network
from tools.weave3_micro.meter import digest, require
from . import banked_voltage as macro, banked_voltage_check as check, lab_io as io
from .chip_transitions import _walk


def operations(width):
    rng = Random(0xDD143)
    n = width // 8
    full = (1 << n) - 1
    seq = [(rng.getrandbits(width), i, 7-i, full) for i in range(8)]
    seq.extend((rng.getrandbits(width), 7-r, r, 0) for r in _walk(8))
    # Every write row, independent read row and byte enable vector.
    suits = list(product(range(8), range(8), range(1 << n)))
    rng.shuffle(suits)
    seq.extend((rng.getrandbits(width), w, r, mask) for w, r, mask in suits)
    # A different permutation of every ordered amplitude pair per lane.
    for a, b in product(range(16), repeat=2):
        for code in (a, b):
            word = sum(((code + j*7) % 16) << (4*j) for j in range(width//4))
            row = (a + 3*b) % 8
            seq.append((word, row, row, full))
    seq.append((0, 0, 0, 0))
    return seq


def transition(words, data, row, mask, width):
    require(len(words) == 8 and type(row) is int and 0 <= row < 8
            and type(data) is int and 0 <= data < 2**width
            and type(mask) is int and 0 <= mask < 2**(width//8), "invalid physical write")
    result = list(words)
    for i in range(width//8):
        if mask >> i & 1:
            bits = 255 << (8*i)
            result[row] = (result[row] & ~bits) | (data & bits)
    return tuple(result)


def _plan(b, operations, span, *, full_clock=False):
    words = (0,) * 8
    previous = [0] * len(b.inputs)
    drives = []
    checkpoints = []
    for k, (value, w, r, mask) in enumerate(operations):
        require(type(r) is int and 0 <= r < 8, "invalid physical read")
        pins = [(x >> j) & 1 for x, n in ((value, b.width), (w, 3), (r, 3), (mask, b.width//8))
                for j in range(n)] + [0]
        start = 1 + 2 * k * span
        for p, bit, old in zip(b.inputs, pins, previous, strict=True):
            if bit != old:
                drives.append((start, p, bit * 15))
        previous = pins
        high = span if full_clock else 8
        drives.extend([(start+span, b.inputs[-1], 15), (start+span+high, b.inputs[-1], 0)])
        checkpoints.append((pins, words, r, w, 0))
        words = transition(words, value, w, mask, b.width)
        checkpoints.append((pins, words, r, w, mask))
    if full_clock:
        checkpoints.append((pins, words, r, w, 0))
    return drives, checkpoints


@contextmanager
def _raw(path, replay):
    """Fixed-width GT, canonical electrode index, and new amplitude."""
    with path.open("rb" if replay else "xb") as f:
        with gzip.GzipFile(filename="", mode="rb" if replay else "wb", fileobj=f,
                           compresslevel=3, mtime=0) as stream:
            def record(data):
                if replay:
                    require(stream.read(len(data)) == data, "changed array waveform")
                else:
                    stream.write(data)
            yield record
            if replay:
                require(not stream.read(1), "unconsumed array events")


def _devices(lanes, reverse):
    collected = {}
    for e in lanes:
        for p, device in e.devices([0]*8, reverse=reverse).items():
            require(collected.setdefault(p, device) == device, "conflicting common fanout")
    return dict(sorted(collected.items(), reverse=reverse))


def simulate(b, lanes, cases, target, *, reverse=False, replay=False, half_gt=None):
    shift = 0
    span = 2 * max(e.settle_rt for e in lanes) + 40
    devices = _devices(lanes, reverse)
    if half_gt is not None:
        from . import banked_voltage_clock
        require(type(half_gt) is int and half_gt >= 8, "invalid board clock")
        parts = banked_voltage_clock.validate(b, lanes)
        require(devices.pop(b.pulse).kind == "source" and parts.keys().isdisjoint(devices),
                "undeclared strobe load")
        devices = dict(sorted((devices | parts).items(), reverse=reverse))
        span = half_gt
        shift = 3
    drives, checks = _plan(b, cases, span, full_clock=bool(shift))
    order = sorted(devices)
    index = {p: i for i, p in enumerate(order)}
    live = {p: devices[p].initial for p in order}
    seen = defaultdict(list)
    observed = []
    errors, extras, counts = Counter(), Counter(), Counter()
    first = {}
    event = Struct("<IIB")
    bucket = bytearray()
    windows = 0
    last = 0

    def issue(group, key, k, reason):
        group[key] += 1
        first.setdefault(key, (k, reason))

    def finish(k):
        nonlocal windows
        pins, words, r, w, mask = checks[k]
        if shift:
            window = [(6, 15), (14, 0)] if k % 2 else []
            if list(seen.get(b.pulse, ())) != window:
                issue(errors, "pulse", k, (seen.get(b.pulse), window))
        out = sum(int(bool(live[p])) << j for j, p in enumerate(b.outputs))
        q = [0]*8
        bus = 0
        for j, e in enumerate(lanes):
            active = bool(mask >> (j//2) & 1)
            bus |= live[e.taps["bus"]] << (j*4)
            bits = [*pins[j*4:j*4+4], *pins[b.width:b.width+6], pins[b.width+6+j//2], 0]
            want = e.levels(bits, [(word >> (j*4)) & 15 for word in words])
            mismatch = next((p for p, v in want.items() if live[p] != v), None)
            if mismatch is not None:
                issue(errors, "settling", k, [j, mismatch, want[mismatch], live[mismatch]])
            sites = [("bus", e.taps["bus"])] + [("output", p) for p in e.outputs]
            for row, cell in enumerate(e.cells):
                q[row] |= live[cell.junction] << (4*j)
                sites.extend([("q", cell.junction), ("retained", cell.retained),
                              ("sense", e.taps["read", row]),
                              ("address_gate", e.taps["sense_gate", row])])
                writing = active and row == w
                windows += int(writing)
                for tag, lo, hi, v in (("write_gate", e.open_rt, e.close_rt, 0),
                                       ("feedback_gate", e.inhibit_rt, e.inhibit_rt, 15)):
                    pin = e.taps[tag, row]
                    expected = [(2*(lo+shift), v), (2*(hi+4+shift), 15-v)] if writing else []
                    actual = seen.get(pin, ())
                    if list(actual) != expected:
                        issue(errors, tag, k, (j, row, actual, expected))
                for tag, pin in (("write", cell.write), ("feedback", cell.feedback),
                                 ("word", e.taps["word", row])):
                    changes = seen.get(pin, ())
                    if len(changes) > 2*int(writing):
                        issue(extras, tag, k, (j, row, changes))
            for tag, pin in sites:
                if len(seen.get(pin, ())) > 1:
                    issue(extras, tag, k, (j, pin, seen[pin]))
        if out != words[r] or bus != out or tuple(q) != words:
            issue(errors, "visible", k, (out, bus, q, words))
        observed.append((out, bus, q))
        seen.clear()

    class Watch:
        pulse_nodes = frozenset()
        current = 0

        def changed_at(self, net, p, value):
            nonlocal last
            phase, tick = divmod(net.now-1, span)
            while self.current < phase:
                finish(self.current)
                self.current += 1
            if live[p] == value:
                issue(errors, "duplicate", phase, p)
            seen[p].append((tick, value))
            live[p] = value
            counts[devices[p].kind] += 1
            last = max(last, tick)
            bucket.extend(event.pack(net.now, index[p], value))
            if len(bucket) >= 65536:
                record(bucket)
                bucket.clear()

    monitor = Watch()
    if reverse:
        drives.reverse()
    with _raw(target, replay) as record:
        result = Network(devices, monitor=monitor, event_limit=10_000_000).run(
            drives, span * len(checks))
        record(bucket)
    for step in range(monitor.current, len(checks)):
        finish(step)
    if shift and any(live[p] != dev.initial for p, dev in parts.items()):
        issue(errors, "strobe_idle", len(checks), "not restored")
    bad = bool(errors or extras or result["pending"] or result["warning_counts"])
    return dict(status="REJECT" if bad else "SCREENED", reverse=reverse, commits=len(cases),
                phases=len(checks), span_gt=span, last_gt=last, width_rt=4, windows=windows,
                order=io.sha(order), stimuli=io.sha(drives), events=sum(counts.values()),
                kinds=dict(counts), trace=digest(target), pending=result["pending"],
                warnings=result["warning_counts"], observations=io.sha(observed),
                errors=dict(errors), excess_sites=dict(extras), first=first)


def run(folder, width, *, limit=None, replay=False, half_gt=None, aligned=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    b = macro.build(width, aligned=aligned)
    lanes = check.extract(b)
    cases = operations(width)[:limit]
    require(cases, "empty byte test")
    report = dict(format="minechip/byte-wave-1", width=width, limit=limit, layout=check.characterize(
        b, lanes)["layout"], operations=io.sha(cases), exposures=[])
    if aligned:
        report["aligned"] = True
    if half_gt is not None:
        from . import banked_voltage_clock
        b = banked_voltage_clock.attach(b)
        arms = banked_voltage_clock.validate(b, lanes)
        blocks = [[*p, raw] for p, raw in sorted(b.blocks.items())]
        report["clocked"] = dict(half_gt=half_gt, layout=io.sha(blocks), blocks=len(blocks),
                                 size=[max(a)-min(a)+1 for a in zip(*b.blocks, strict=True)],
                                 pulse=banked_voltage_clock.sweep(b, arms))
        io.freeze(folder / "clocked.json", dict(blocks=blocks, inputs=b.inputs, outputs=b.outputs),
                  replay)
    io.freeze(folder / "cases.json", cases, replay)
    for seq in (0, 1):
        row = simulate(b, lanes, cases, folder / f"events-{seq}.bin.gz",
                       reverse=bool(seq), replay=replay, half_gt=half_gt)
        report["exposures"].append(row)
        print(row, flush=True)
    a, z = report["exposures"]
    require(a["observations"] == z["observations"], "event ordering changed settled results")
    report["status"] = ("REJECT" if any(r["status"] != "SCREENED"
                                       for r in report["exposures"]) else "SCREENED")
    return io.freeze(folder / "result.json", report, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--width", type=int, default=32)
    p.add_argument("--limit", type=int)
    p.add_argument("--half-gt", type=int)
    p.add_argument("--aligned", action="store_true")
    p.add_argument("--replay", action="store_true")
    args = p.parse_args(argv)
    result = run(args.out, args.width, limit=args.limit, replay=args.replay, half_gt=args.half_gt,
                 aligned=args.aligned)
    return int(result["status"] != "SCREENED")


if __name__ == "__main__":
    raise SystemExit(main())
