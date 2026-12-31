"""M2 content-port contracts. The lab only receives controls and two programming payloads."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
from random import Random
import re
from typing import Callable

from rededa.export import anvil
from rededa.pnr import signal_strength
from tools.weave3_micro.meter import require
from tools.weave3_micro.model import Fixture

from . import cold, lab_io as io, meter

ZERO = "00000"
WORDS = 16
GROUP = 3
SEED = 0x4D32524F
PROGRAM_FORMAT = "hybrid4-rom-programs-1"
PROGRAM_SEEDS = (0x4D324641, 0x4D324642)
_STATIC_MATERIALS = (
    signal_strength._SOLID
    | signal_strength._GLASS
    | {
        "redstone_torch",
        "redstone_wall_torch",
        "repeater",
        "comparator",
        "lever",
        "redstone_lamp",
        "barrel",
        "deepslate_brick_wall",
        "waxed_copper_bulb",
        "observer",
        "iron_trapdoor",
        "redstone_block",
        "composter",
    }
)


def programs(width):
    """Two fixed images. Each independent lane is a permutation of all 16 strengths."""
    require(type(width) is int and width in (8, 16, 32), "unsupported ROM width")
    images = []
    for seed in PROGRAM_SEEDS:
        rng = Random(seed)
        words = [0] * WORDS
        for shift in range(0, width, 4):
            values = list(range(WORDS))
            rng.shuffle(values)
            for i, level in enumerate(values):
                words[i] |= level << shift
        images.append(tuple(words))
    return tuple(images)


def bits(value, width):
    return format(value, f"0{width}b")[::-1]


def program(values, width):
    data = tuple(values)
    require(
        len(data) == WORDS and all(type(v) is int and 0 <= v < 1 << width for v in data),
        "expected exactly sixteen unsigned ROM words",
    )
    return data


def encode(values, width, cell_bits):
    """row-major, least-significant nibble/bit first within each address."""
    require(cell_bits in (1, 4) and width in (8, 16, 32), "invalid programming width")
    mask = (1 << cell_bits) - 1
    return "".join(
        format(value >> i & mask, "x")
        for value in program(values, width)
        for i in range(0, width, cell_bits)
    )


@dataclass(frozen=True)
class Port:
    """Sealed ROM socket, disjoint live controls, and independent expected-state callbacks.

    fixture.inputs consists of four address levers (least significant first)
    then one capture lever. fixture.outputs is the low-bit-first lamp bank.
    cells is a row-major table of independent public barrel or lever locations.
    The two callbacks take (program_as_tuple, five_control_bits, held_output_bits).
    image returns the complete expected block image and comparator strengths.
    samples returns one hexadecimal digit per registered interior probe.
    """

    fixture: Fixture
    cells: tuple
    bits: int
    image: Callable
    probes: tuple
    samples: Callable

    def __post_init__(self):
        b = self.fixture
        width = self.width
        require(
            type(self.bits) is int
            and self.bits in (1, 4)
            and width in (8, 16, 32)
            and len(set(b.inputs)) == len(b.inputs) == 5
            and b.group == GROUP,
            "bad ROM pin shape",
        )
        contacts = tuple(tuple(tuple(p) for p in row) for row in self.cells)
        probes = tuple(tuple(p) for p in self.probes)
        require(
            len(contacts) == WORDS and all(len(row) == width // self.bits for row in contacts),
            "wrong ROM cell table",
        )
        object.__setattr__(self, "cells", contacts)
        object.__setattr__(self, "probes", probes)
        typed = {}
        for p, raw in b.blocks.items():
            k, f = anvil._parse(raw)
            require(k in _STATIC_MATERIALS, "unqualified dynamic or inventory-transfer component")
            typed[p] = k
            if k == "lever":
                require(f.get("powered", "false") == "false", "preprogrammed switch")
            if k == "barrel":
                require(
                    f.get("facing") == "up" and f.get("open", "false") == "false",
                    "uncalibrated or open barrel socket",
                )
        media = set(self.points)
        require(
            len(media) == WORDS * width // self.bits
            and not media.intersection(b.inputs)
            and all(len(p) == 3 and all(type(i) is int for i in p) for p in media),
            "aliased or malformed ROM contact",
        )
        require(
            set(b.inputs)
            == {p for p, k in typed.items() if k == "lever"} - (media if self.bits == 1 else set())
            and all(typed.get(p) == ("barrel" if self.bits == 4 else "lever") for p in media)
            and {p for p, k in typed.items() if k == "barrel"}
            == (media if self.bits == 4 else set()),
            "unbound or mis-typed configuration medium",
        )
        require(
            set(b.outputs) == {p for p, k in typed.items() if k == "redstone_lamp"}
            and len(set(b.outputs)) == width
            and not b.watches,
            "missing lamps or unsupported timed watches",
        )
        require(
            probes
            and len(set(probes)) == len(probes)
            and all(
                typed.get(p)
                in {
                    "redstone_torch",
                    "redstone_wall_torch",
                    "repeater",
                    "comparator",
                    "waxed_copper_bulb",
                    "observer",
                }
                for p in probes
            ),
            "invalid internal probe",
        )
        require(
            callable(self.image)
            and callable(self.samples)
            and b.period_gt >= 16
            and b.details.get("status") == "PROVED"
            and b.details.get("lvs") == "PASS"
            and b.details.get("socket_sha256") == io.sha(contacts)
            and b.details.get("delay_rt", 0) > 0
            and re.fullmatch("[a-f0-9]{64}", b.details.get("certificate_sha256", "")),
            "a verified ROM, image provider and observation provider are required",
        )

    @property
    def width(self):
        return len(self.fixture.outputs)

    @property
    def points(self):
        return tuple(p for row in self.cells for p in row)

    def encode(self, values):
        return encode(values, self.width, self.bits)

    def identity(self):
        return dict(
            **io.identity(self.fixture),
            cell_bits=self.bits,
            cells=self.cells,
            probes=self.probes,
            words=WORDS,
            width=self.width,
        )


def addresses(scored=512, warmup=16, seed=SEED):
    """Even transition coverage: each 256-edge sweep is a complete directed Euler tour."""
    require(
        type(scored) is int
        and scored > 0
        and scored % 256 == 0
        and type(warmup) is int
        and warmup >= 1,
        "use full transition sweeps and a nonempty warmup",
    )
    rng = Random(seed)
    prior = [rng.randrange(WORDS) for _ in range(warmup - 1)] + [0]
    observed = []
    for _ in range(scored // 256):
        outgoing = [list(range(WORDS)) for _ in range(WORDS)]
        for row in outgoing:
            rng.shuffle(row)
        stack, reverse = [0], []
        while stack:
            if outgoing[stack[-1]]:
                stack.append(outgoing[stack[-1]].pop())
            else:
                reverse.append(stack.pop())
        observed.extend(list(reversed(reverse))[1:])
    transitions = Counter(zip([0, *observed[:-1]], observed, strict=True))
    require(
        len(transitions) == 256 and set(transitions.values()) == {scored // 256},
        "incomplete ROM transition sweep",
    )
    return [*prior, *observed, 0]


class Plan:
    def __init__(self, width, contents, held):
        self.width = width
        self.current = program(contents, width)
        self.held = held
        self.vectors = []
        self.images = []
        self.writes = {}
        self.addresses = []

    def _push(self, drive):
        self.vectors.append((drive, self.held))
        self.images.append(self.current)

    def park(self):
        for _ in range(GROUP):
            self._push(ZERO)

    def write(self, words):
        require(self.vectors and self.vectors[-1][0] == ZERO, "unparked reflash")
        self.current = program(words, self.width)
        self.writes[len(self.vectors)] = self.current
        self.park()

    def read(self, address):
        require(0 <= address < WORDS, "bad ROM address")
        setup = bits(address, 4)
        self._push(setup + "0")
        self.held = bits(self.current[address], self.width)
        self._push(setup + "1")
        self._push(setup + "0")
        self.addresses.append(address)


def chains(width, first, second):
    first, second = program(first, width), program(second, width)
    require(first != second, "both programming writes have the same image")
    held = "0" * width
    stages = []
    for n in range(4):
        trial = Plan(width, second if n else [0] * WORDS, held)
        trial.park()
        if n == 0:
            trial.write(first)
            for a in range(WORDS):
                trial.read(a)
            trial.park()
            trial.write(second)
        order = list(range(WORDS))
        Random(SEED + n).shuffle(order)
        for a in order:
            trial.read(a)
        trial.read((5 * n + 3) % WORDS)
        # Returning the address bus to zero is a real physical transition.
        # Finish that group before witnessing a full group with no changes.
        trial.park()
        trial.park()
        stages.append(trial)
        held = trial.held
    return stages


def workload(width, contents, held, sequence):
    plan = Plan(width, contents, held)
    for a in sequence:
        plan.read(a)
    return plan


def contract(port, plan, mode, limit=io.DEFAULT_LIMIT):
    """The transport script has no test strings, expected Q or expected output data."""
    require(
        mode in ("program", "verify", "read")
        and len(plan.writes) == (2 if mode == "program" else 0),
        "programming outside the initial JVM",
    )
    require(
        len(plan.images) == len(plan.vectors)
        and plan.images
        and all(
            plan.images[i] == plan.writes[i]
            if i in plan.writes
            else (i == 0 or plan.images[i - 1] == plan.images[i])
            for i in range(len(plan.images))
        ),
        "program changed without a witnessed socket operation",
    )
    b = replace(port.fixture, vectors=plan.vectors)
    b.check(len(plan.vectors) // b.group)
    if mode == "read":
        bounds = cold.extent(b.blocks)
        air = ()
        pins = port.probes
    else:
        b, bounds, air = cold._stage(b, plan.vectors)
        cmp_pins, locks = cold._pins(b)
        pins = tuple(dict.fromkeys([*cmp_pins, *locks, *port.probes]))
    placement, normal = io.source(b, pins, air)
    prefix, _, _ = normal.partition("test ")
    script = prefix + "".join(
        (f"program {port.encode(plan.writes[i])}\n" if i in plan.writes else f"observe {drive}\n")
        for i, (drive, _) in enumerate(plan.vectors)
    )
    option = dict(
        format="minechip/observed-rom-1",
        mode=mode,
        cellBits=port.bits,
        width=port.width,
        cells=[list(p) for p in port.points],
        inspectionSha256=sha256(placement.encode("ascii")).hexdigest(),
        controlsSha256=sha256(script.encode("ascii")).hexdigest(),
        certificateSha256=b.details["certificate_sha256"],
    )
    config = dict(**io.settings(b, mode != "read", limit), romProbe=option)
    return b, bounds, air, pins, (placement, script), config


def frame(port, contents, drive, held):
    """Require fixed geometry, all registered pin values and exactly the declared configuration."""
    b = port.fixture
    states, levels = port.image(contents, drive, held)
    require(states.keys() == b.blocks.keys(), "missing or displaced ROM block")
    states = {p: meter.normal(raw) for p, raw in states.items()}
    compare = {p for p, raw in b.blocks.items() if raw.partition("[")[0] == "comparator"}
    require(
        levels.keys() == compare and all(type(v) is int and 0 <= v <= 15 for v in levels.values()),
        "incomplete ROM strength image",
    )
    for p, raw in b.blocks.items():
        kind, props = anvil._parse(meter.normal(raw))
        actual, values = anvil._parse(states[p])
        mutable = {"powered", "lit", "locked"}
        if kind == "iron_trapdoor":
            mutable = mutable | {"open"}
        elif kind.endswith("_wall"):
            mutable = mutable | {"up", "north", "south", "east", "west"}
        require(
            kind == actual
            and all(values.get(key) == val for key, val in props.items() if key not in mutable),
            f"ROM material or orientation changed at {p}",
        )
    for points, word, field in ((b.inputs, drive, "powered"), (b.outputs, held, "lit")):
        require(
            all(
                anvil._parse(states[p])[1][field] == ("true" if bit == "1" else "false")
                for p, bit in zip(points, word, strict=True)
            ),
            "ROM boundary state mismatch",
        )
    for point, value in zip(port.points, port.encode(contents), strict=True):
        kind, attrs = anvil._parse(states[point])
        if port.bits == 1:
            require(
                attrs["powered"] == ("true" if value == "1" else "false"),
                "configuration lever differs from program",
            )
        else:
            require(kind == "barrel" and attrs["open"] == "false", "invalid ROM inventory barrel")
    return states, levels
