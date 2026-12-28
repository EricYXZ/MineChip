"""Independent time-tap model for the two imported MineChip masters."""

from __future__ import annotations
import argparse
from collections import Counter
import csv
from dataclasses import dataclass, field
import json
from pathlib import Path

DIGITS = (
    "abcdef",
    "bc",
    "abdeg",
    "abcdg",
    "bcfg",
    "acdfg",
    "acdefg",
    "abc",
    "abcdefg",
    "abcdfg",
)


def encode(digit, point=False):
    return sum(1 << "abcdefg".index(c) for c in DIGITS[digit]) + (128 if point else 0)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def bits(value, width):
    return format(value, "0" + str(width) + "b")[::-1]


@dataclass
class Meter:
    digit: int = 0
    head: int = 0
    point: int = 0
    lamps: int = 0
    words: list[int] = field(default_factory=lambda: [0] * 8)
    counts: Counter = field(default_factory=Counter)

    @property
    def snapshot(self):
        return (
            "".join(bits(v, 8) for v in self.words)
            + bits(self.lamps, 8)
            + bits(self.digit, 4)
            + bits(self.head, 3)
            + str(self.point)
        )

    def advance(self, reset, hold, mode):
        if reset:
            self.digit = self.head = self.point = self.lamps = 0
            self.counts["reset"] += 1
        elif hold:
            self.counts["hold"] += 1
        else:
            self.counts[("live", "minus3", "minus8", "blank")[mode]] += 1
            live = encode(self.digit, self.point)
            # Read the displaced oldest word before advancing the ring.
            self.lamps = (live, self.words[self.head - 3], self.words[self.head], 0)[
                mode
            ]
            self.words[self.head] = live
            self.head = (self.head + 1) % 8
            self.digit = (self.digit + 1) % 10
            if self.digit == 0:
                self.point ^= 1
        return self.lamps


def rows(file):
    with file.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read(file):
    return json.loads(file.read_bytes())


def _manual(folder, prefix, meter, *, cold=False):
    samples = rows(folder / (prefix + ".csv"))
    state = rows(folder / (prefix + "_states.csv"))
    previous = 0
    for i, (sample, actual) in enumerate(zip(samples, state, strict=True)):
        where = f"{prefix} sample {i}"
        inputs = sample["inputs"]
        check(
            inputs == actual["inputs"]
            and len(inputs) == 5
            and set(inputs) <= {"0", "1"},
            where + " inputs",
        )
        reset, hold, tap0, tap1, clk = map(int, inputs)
        check(not cold or not clk, where + " unexpected cold edge")
        if clk and not previous:
            meter.advance(reset, hold, tap0 + 2 * tap1)
        previous = clk
        check(sample["observed"] == bits(meter.lamps, 8), where + " lamp mismatch")
        check(actual["observed_q"] == meter.snapshot, where + " state mismatch")
        check(
            sample["status"] == actual["status"] == "PASS",
            where + " failed acquisition",
        )
    check(samples and not previous, prefix + " clock did not park")
    return len(samples)


def audit(folder):
    folder = Path(folder)
    layout = read(folder / "layout.json")
    receipt = read(folder / "closure.json")
    check(
        receipt.get("status") == "CLOSED" and receipt["top"] == "digit_history",
        "expected signed digit_history",
    )
    check(
        list(layout["inputs"]) == ["reset", "hold", "tap[0]", "tap[1]", "clk"],
        "wrong input order",
    )
    check(
        list(layout["outputs"]) == [f"led[{i}]" for i in range(8)], "wrong lamp order"
    )
    names = (
        [f"history.mem[{i}][{j}]" for i in range(8) for j in range(8)]
        + [
            f"{bus}[{i}]"
            for bus, w in [("led", 8), ("digit", 4), ("head", 3)]
            for i in range(w)
        ]
        + ["point"]
    )
    check(list(layout["registers"]) == names, "wrong register sequence")
    masters = read(folder / "library.json")["masters"]
    check(
        len(masters) == 2
        and {a["module"] for a in masters} == {"rom_digit_segments", "sram_2r1w_8x8"}
        and all(a["source"] == "imported" for a in masters),
        "expected two physical imports",
    )
    result = {}
    prev = None
    for take in ("placed", "reloaded"):
        meter = Meter()
        count = _manual(folder, take, meter)
        check(count == receipt["samples_per_load"], "missing " + take + " samples")
        check(
            set(meter.counts) == {"reset", "hold", "live", "minus3", "minus8", "blank"},
            "incomplete tap exercise",
        )
        current = (meter.snapshot, meter.counts)
        check(prev is None or current == prev, "different end state")
        prev = current
        result[take] = dict(
            samples=count, edges=sum(meter.counts.values()), actions=dict(meter.counts)
        )
    root = folder / "cold" / read(folder / "report.json")["game"]["lab"]
    count = _manual(root, "retained", meter, cold=True)
    check(count == receipt["cold_reload"]["vectors"], "missing retained samples")
    result["cold"] = dict(samples=count, ones=meter.snapshot.count("1"))
    meter = Meter()
    measured = rows(folder / "run-trace.csv")
    check(
        len(measured) == receipt["clock"]["edges"] and len(measured) >= 20,
        "incomplete automatic sequence",
    )
    lights = []
    for i, row in enumerate(measured):
        check(row["inputs"] == "00000", f"automatic edge {i} controls")
        value = meter.advance(0, 0, 0)
        check(
            row["observed"] == bits(value, 8) and row["observed_q"] == meter.snapshot,
            f"automatic edge {i} mismatch",
        )
        lights.append(f"{value:02X}")
    result["automatic"] = dict(edges=len(measured), hex=lights)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "project", type=Path, nargs="?", default=Path("build/v2/digit_history")
    )
    print(json.dumps(audit(p.parse_args().project), indent=2))
