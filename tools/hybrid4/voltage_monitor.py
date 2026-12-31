"""Read-only, end-of-GT voltage state protocol for an optional lab observer.

One A terminal is the unmodified final comparator on an extracted retention
ring. Its four slot numbers are ordered by bit significance, not by position.
R (repeater) and B (bulb) retain the one-bit legacy convention. The plan sent
to the Java reader contains no answers, drives, schedule or program data.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import cached_property
import hashlib
from pathlib import Path
import re
import zlib

from tools.weave3_micro.meter import digest, require

from . import voltage_q

FORMAT = "minechip/voltage-monitor-1"
COLUMNS = "gt,vector,mark,analog_reads,binary_reads,delta,q_crc32,observed_q"
HEX = "0123456789abcdef"


@dataclass(frozen=True)
class Contact:
    kind: str
    xyz: tuple
    slots: tuple

    def __post_init__(self):
        require(
            self.kind in ("A", "B", "R")
            and type(self.xyz) is tuple
            and len(self.xyz) == 3
            and all(type(v) is int and -(1 << 31) <= v < (1 << 31) for v in self.xyz),
            "invalid voltage monitor contact",
        )
        require(
            type(self.slots) is tuple
            and len(self.slots) == (4 if self.kind == "A" else 1)
            and all(type(i) is int and i >= 0 for i in self.slots),
            "invalid Q projection slots",
        )


@dataclass(frozen=True)
class Plan:
    contacts: tuple
    geometry_sha256: str

    def __post_init__(self):
        require(
            type(self.contacts) is tuple
            and self.contacts
            and all(isinstance(c, Contact) for c in self.contacts)
            and len({c.xyz for c in self.contacts}) == len(self.contacts),
            "repeated or missing physical Q entity",
        )
        slots = [i for c in self.contacts for i in c.slots]
        require(sorted(slots) == list(range(len(slots))), "incomplete or aliased logical Q order")
        require(
            isinstance(self.geometry_sha256, str)
            and re.fullmatch("[0-9a-f]{64}", self.geometry_sha256),
            "unknown signed geometry",
        )

    @cached_property
    def width(self):
        return sum(len(c.slots) for c in self.contacts)

    @cached_property
    def analog(self):
        return sum(c.kind == "A" for c in self.contacts)

    @cached_property
    def binary(self):
        return len(self.contacts) - self.analog

    @cached_property
    def text(self):
        lines = [f"{FORMAT} {self.width} {len(self.contacts)} {self.geometry_sha256}"]
        lines.extend(" ".join(map(str, (c.kind, *c.xyz, *c.slots))) for c in self.contacts)
        return "\n".join(lines) + "\n"

    @cached_property
    def sha256(self):
        return hashlib.sha256(self.text.encode("ascii")).hexdigest()

    @classmethod
    def parse(cls, text):
        head, *rows = text.splitlines()
        tag, width, count, key = head.split(" ")
        require(tag == FORMAT and int(count) == len(rows), "wrong voltage plan header")
        contacts = []
        for line in rows:
            kind, *values = line.split(" ")
            digits = tuple(map(int, values))
            contacts.append(Contact(kind, digits[:3], digits[3:]))
        plan = cls(tuple(contacts), key)
        require(int(width) == plan.width and text == plan.text, "noncanonical voltage plan")
        return plan

    @classmethod
    def array(cls, e, order=None):
        """Use only recovered native Q entities and the real binary receiver locks."""
        sites = voltage_q.extract(e)
        n = 4 * len(sites)
        width = n + len(e.locks)
        order = tuple(range(width)) if order is None else tuple(order)
        require(
            len(order) == width
            and all(type(i) is int for i in order)
            and sorted(order) == list(range(width)),
            "Q permutation is not bijective",
        )
        analog = tuple(
            Contact("A", s.comparator, tuple(order[k] for k in s.bit_slots)) for s in sites
        )
        binary = tuple(Contact("R", p, (order[n + i],)) for i, p in enumerate(e.locks))
        return cls(analog + binary, e.digest)

    def bind(self, e, order=None):
        require(self == Plan.array(e, order), "unproved comparator, slot significance or Q order")
        return self

    def bits(self, values):
        """Decode measured levels, independently of the JVM's projection."""
        result = ["?"] * self.width
        for contact, value in zip(self.contacts, values, strict=True):
            require(
                type(value) is int
                and 0 <= value <= 15
                and (contact.kind == "A" or value in (0, 15)),
                "invalid physical Q amplitude",
            )
            for weight, destination in enumerate(contact.slots):
                result[destination] = str((value >> weight) & 1)
        return "".join(result)

    def level_values(self, q):
        """Invert the public Q order to get one expected amplitude per real entity."""
        require(
            type(q) is str and len(q) == self.width and set(q) <= set("01"),
            "wrong width or non-binary logical Q",
        )
        return tuple(
            sum(int(q[k]) << i for i, k in enumerate(c.slots))
            if c.kind == "A"
            else 15 * int(q[c.slots[0]])
            for c in self.contacts
        )


@dataclass(frozen=True)
class Interval:
    start_gt: int
    sample_gt: int
    q: str


def _row(stream):
    row = stream.readline()
    require(row.endswith("\n") and "\r" not in row, "truncated or noncanonical GT row")
    return row[:-1]


def _delta(text, values, contacts, *, initial):
    edits = []
    previous = -1
    for token in text.split(" ") if text else ():
        key, value = token.split("=")
        index = int(key)
        require(
            previous < index < len(values)
            and key == str(index)
            and len(value) == 1
            and value in HEX,
            "out-of-order, aliased or invalid voltage delta",
        )
        level = int(value, 16)
        require(
            values[index] != level and (contacts[index].kind == "A" or level in (0, 15)),
            "invalid or redundant Q delta",
        )
        edits.append((index, values[index], level))
        values[index] = level
        previous = index
    if initial:
        require(len(edits) == len(contacts), "incomplete initial Q frame")
    return edits


def _frame(stream, plan, values, gt, vector, mark, previous=None):
    raw = _row(stream).split(",")
    require(
        len(raw) == 8
        and raw[:5] == [str(gt), str(vector), mark, str(plan.analog), str(plan.binary)],
        f"missing, repeated or unmatched GT {gt}",
    )
    edits = _delta(raw[5], values, plan.contacts, initial=mark == "start")
    q = plan.bits(values) if edits or previous is None else previous
    require(
        raw[6] == f"{zlib.crc32(q.encode('ascii')):08x}"
        and raw[7] == ("" if mark == "tick" else q),
        f"independent Q projection mismatch at GT {gt}",
    )
    return q, edits


def replay(path, plan, initial_gt, initial_q, intervals, *, trace_sha256):
    """Reconstruct every GT and enforce a single monotone transition per real Q.

    GT and phase cut points are from an independently signed timing stream,
    not the monitor being checked. CRC detects inconsistent frame projection.
    Only the caller's signed SHA-256 binds the entire stream, including timing.
    """
    path = Path(path)
    require(
        path.is_file() and not path.is_symlink() and digest(path) == trace_sha256,
        "unbound raw voltage trace",
    )
    require(type(initial_gt) is int and initial_gt >= 0, "invalid initial GT")
    current = list(plan.level_values(initial_q))
    values = [-1] * len(current)
    counts = Counter()
    last = initial_gt
    samples = 0
    with path.open("r", encoding="ascii", newline="") as stream:
        require(
            _row(stream) == f"{FORMAT} {plan.sha256}" and _row(stream) == COLUMNS,
            "wrong Q manifest or trace header",
        )
        q, _ = _frame(stream, plan, values, last, -1, "start")
        require(q == initial_q and values == current, "wrong pre-drive state")
        for vector, window in enumerate(intervals):
            require(
                isinstance(window, Interval)
                and type(window.start_gt) is int
                and type(window.sample_gt) is int
                and window.start_gt == last + 1
                and window.sample_gt >= window.start_gt,
                "gapped source timing",
            )
            desired = plan.level_values(window.q)
            seen = set()
            for gt in range(window.start_gt, window.sample_gt + 1):
                mark = "sample" if gt == window.sample_gt else "tick"
                q, edits = _frame(stream, plan, values, gt, vector, mark, q)
                for i, before, after in edits:
                    require(
                        i not in seen and before == current[i] and desired[i] == after,
                        f"spurious or intermediate Q transition at GT {gt}, entity {i}",
                    )
                    seen.add(i)
                    counts[plan.contacts[i].kind] += 1
            require(
                q == window.q and tuple(values) == desired, f"incorrect sampled Q in phase {vector}"
            )
            current = desired
            last = window.sample_gt
            samples += 1
        require(samples and stream.read(1) == "", "empty trace or data beyond final sample")
    frames = last - initial_gt + 1
    return dict(
        format=FORMAT,
        status="PASS",
        scope="every GT",
        plan_sha256=plan.sha256,
        trace_sha256=trace_sha256,
        frames=frames,
        vectors=samples,
        comparator_reads=frames * plan.analog,
        binary_reads=frames * plan.binary,
        transitions=dict(counts),
        extra_edges=0,
        logical_width=plan.width,
    )
