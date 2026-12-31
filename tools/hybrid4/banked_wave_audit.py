"""Recover the minimum transition count of each real endpoint from raw GT records.

Unlike a sample-only comparison this includes every voltage arriving at each
write mask, its feedback complement and each sense conductor. A nonzero
enabled write physically needs two transitions on the write branch, and
must suppress and then restore the feedback even if old equals new.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
from pathlib import Path
from struct import Struct

from tools.weave3_micro.meter import digest, require
from . import banked_voltage, banked_voltage_clock, banked_voltage_check, banked_voltage_gt
from . import lab_io as io


def _traces(path, index, row):
    event = Struct("<IIB")
    prior = 0
    number = 0
    hist = Counter()
    seen = defaultdict(list)
    phase = 0
    with gzip.open(path, "rb") as data:
        while buf := data.read(9*65536):
            require(len(buf) % event.size == 0, "incomplete raw event")
            for gt, pin, value in event.iter_unpack(buf):
                require(prior <= gt and 0 < gt <= row["span_gt"]*row["phases"]
                        and value < 16 and pin < len(index), "invalid voltage or event ordering")
                prior = gt
                number += 1
                hist[index[pin]] += 1
                slot = (gt-1)//row["span_gt"]
                while phase < slot:
                    yield phase, seen
                    seen = defaultdict(list)
                    phase += 1
                if pin in index.watched:
                    seen[pin].append(value)
    while phase < row["phases"]:
        yield phase, seen
        seen = defaultdict(list)
        phase += 1
    require(number == row["events"] and dict(hist) == row["kinds"] and digest(path) == row["trace"],
            "incomplete event accounting")


class Watch(list):
    def __init__(self, devices, lanes):
        self.order = sorted(devices)
        super().__init__(devices[p].kind for p in self.order)
        self.labels = {}
        ids = {p: i for i, p in enumerate(self.order)}
        self.watched = set()
        for j, e in enumerate(lanes):
            for key, point in e.taps.items():
                role, *suffix = key if isinstance(key, tuple) else (key,)
                self.labels[j, role, *suffix] = ids[point]
            for bit, point in enumerate(e.outputs):
                self.labels[j, "output", bit] = ids[point]
        self.watched.update(self.labels.values())


def _one(source, seq, lanes, devices, cases, info):
    row = info["exposures"][seq]
    ids = Watch(devices, lanes)
    require(io.sha(ids.order) == row["order"] and row["reverse"] is bool(seq),
            "trace uses another electrode ordering")
    path = source / f"events-{seq}.bin.gz"
    excess, missing, observed, least, failures = Counter(), Counter(), Counter(), Counter(), {}
    words = [0]*8
    old = [devices[p].initial for p in ids.order]
    records = _traces(path, ids, row)
    changed = Counter()
    for k, events in records:
        sampled = k % 2
        data, w, r, mask = cases[min(k//2, len(cases)-1)]
        previous = words
        if sampled:
            words = banked_voltage_gt.transition(words, data, w, mask, info["width"])
        for label, pin in ids.labels.items():
            lane, role, *suffix = label
            location = suffix[0] if suffix else -1
            selected = bool(sampled and (mask >> (lane//2)) & 1 and location == w)
            old_word = previous[w] >> (4*lane) & 15
            new_word = words[w] >> (4*lane) & 15
            activity = events.get(pin, [])
            value = activity[-1] if activity else old[pin]
            expected = None
            if role == "write":
                expected = [new_word, 0] if selected and new_word else []
            elif role == "feedback":
                expected = (([0] if old_word else []) + ([new_word] if new_word else [])) if selected else []
            elif role in ("word", "write_gate", "feedback_gate"):
                expected = ([0, 15] if role == "write_gate" else [15, 0]) if selected else []
            elif role in ("din", "q", "retained", "read", "sense_gate", "bus", "output"):
                digit = words[r] >> (lane*4) & 15
                if role == "din":
                    v = data >> (lane*4) & 15
                elif role in ("q", "retained"):
                    v = words[location] >> (lane*4) & 15
                elif role == "read":
                    v = digit if r == location else 0
                elif role == "sense_gate":
                    v = 0 if r == location else 15
                elif role == "bus":
                    v = digit
                else:
                    v = (digit >> location & 1)*15
                expected = [v] if v != old[pin] else []
            else:
                # Converter arithmetic points are also inspected. The full
                # physical extraction at every sample separately fixes value.
                expected = [value] if value != old[pin] else []
            observed[role] += len(activity)
            least[role] += len(expected)
            if activity != expected:
                if len(activity) > len(expected):
                    excess[role] += len(activity)-len(expected)
                elif len(activity) < len(expected):
                    missing[role] += len(expected)-len(activity)
                else:
                    changed[role] += 1
                failures.setdefault(role, dict(phase=k, lane=lane, site=ids.order[pin],
                                               signal=label, expected=expected, actual=activity))
        for pin, track in events.items():
            old[pin] = track[-1]
    return dict(status="REJECT" if failures else "SCREENED", events=row["events"],
                endpoints=len(ids.labels), physical_sites=len(ids.watched), minimum=dict(least),
                transitions=dict(observed), excess=dict(excess), missing=dict(missing),
                changed=dict(changed), first=failures, trace=row["trace"])


def run(folder, source, *, replay=False):
    folder, source = Path(folder), Path(source)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    data = io.read(source / "result.json")
    cases = io.read(source / "cases.json")
    require(io.sha(cases) == data["operations"] and len(data["exposures"]) == 2,
            "wrong operation sequence")
    b = banked_voltage.build(data["width"], aligned=data.get("aligned", False))
    lanes = banked_voltage_check.extract(b)
    devices = banked_voltage_gt._devices(lanes, False)
    if "clocked" in data:
        b = banked_voltage_clock.attach(b)
        devices.pop(b.pulse)
        devices.update(banked_voltage_clock.validate(b, lanes))
    report = []
    for seq in (0, 1):
        row = _one(source, seq, lanes, devices, cases, data)
        print(seq, row["status"], row["excess"], row["missing"], row["changed"], flush=True)
        report.append(row)
    result = dict(format="minechip/byte-mask-audit-1", trial=digest(source / "result.json"),
                  status="REJECT" if any(r["status"] == "REJECT" for r in report) else "SCREENED",
                  exposures=report)
    return io.freeze(folder / "result.json", result, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    args = p.parse_args(argv)
    run(args.folder, args.source, replay=args.replay)


if __name__ == "__main__":
    main()
