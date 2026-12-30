"""Matched isolated, unidirectional level links for the Java microbench.

An input is a single lever behind an isolating repeater.  The launch contract
is one transition at most per vector, initially low.  A pulse receiver is not
a filter for an arbitrary combinational cone.  The vertical case travels down
only, just like a clocked register return.  Its top and bottom contacts are
held fixed when replacing the observer stack by a braced wall.
"""

from __future__ import annotations

from tempfile import TemporaryDirectory

from rededa import lvs, redproof
from rededa.gold import Reference
from rededa.pnr import wallgrid
from rededa.verify import fast_trunk, fastline
from rededa.verify.levels import rail_sources
from rededa.verify.ticks import Device, Network

from .model import Fixture, check_pair

LANES = 8
SPAN = 69
DROP = 48
BASE = 72
SOLID = "cyan_concrete"
GLASS = "gray_stained_glass"
ISOLATOR = "repeater[facing=west,delay=1]"
READER = "comparator[facing=west,mode=compare]"


def _vectors(cycles):
    # Includes independent activity on adjacent lanes, all-lane simultaneous
    # transitions, alternating edges, and explicit high AND low hold intervals.
    words = (0, 255, 255, 0, 0, 85, 170, 85, 170, 128, 64, 32, 16, 8, 4, 2, 1, 0)
    stream = (f"{words[i % len(words)]:08b}" for i in range(cycles))
    return [(v, v) for v in stream]


def _lane(blocks, z, vertical, fast):
    """Emit one stripe, including the same lever, lamp and launch diode on A/B."""
    y = BASE + DROP if vertical else BASE

    def put(x, h, lane, raw):
        q = x, h, lane
        if q in blocks:
            raise ValueError(f"overlapping signal or support at {q}")
        blocks[q] = raw
        return q

    def diode(x, h, lane, raw=ISOLATOR):
        put(x, h - 1, lane, GLASS)
        put(x, h, lane, raw)

    pin = put(-2, y, z, "lever[face=wall,facing=west]")
    put(-1, y, z, SOLID)
    diode(0, y, z)
    if not vertical:
        if fast:
            # Six identical capped sections.  Neither an open rail end nor
            # an observer pulse is exposed as a general-purpose fanout point.
            for root in range(1, SPAN - 3, 11):
                put(root, y, z, SOLID)
                for x in range(root + 1, root + 10):
                    put(x, y - 1, z, GLASS)
                    put(x, y, z, "powered_rail[shape=east_west]")
                put(root + 10, y, z, "observer[facing=west]")
            put(SPAN - 2, y, z, lvs.BULB)
            diode(SPAN - 1, y, z, READER)
        else:
            for x in range(1, SPAN, 2):
                put(x, y, z, SOLID)
                diode(x + 1, y, z)
        return pin, put(SPAN, y, z, lvs.LAMP)

    put(1, y, z, SOLID)
    if fast:
        # The four-armed junction abuts the old conducting cap to the north.
        # Its south brace balances that arm. The top post faces the actuator.
        put(1, y + 1, z, "iron_trapdoor[half=bottom,facing=north]")
        for h in range(BASE + 2, y + 2):
            put(0, h, z + 1, GLASS)
            put(2, h, z + 1, GLASS)
            extra = ""
            if h == y:
                put(1, h, z + 2, GLASS)
                extra = "north=low,south=low,"
            put(1, h, z + 1, f"{lvs.WALL}[{extra}east=low,west=low,up=false]")
        put(1, BASE + 1, z + 1, "observer[facing=up]")
    else:
        put(1, y, z + 1, "iron_trapdoor[half=bottom,facing=south]")
        for h in range(BASE + 1, y):
            put(1, h, z + 1, "observer[facing=up]")
    put(1, BASE, z + 1, lvs.BULB)
    diode(2, BASE, z + 1, READER)
    return pin, put(3, BASE, z + 1, lvs.LAMP)


class _Links(lvs.Extractor):
    """Recover event receivers without assuming an FF behind the test input."""

    def __init__(self, board):
        # The event receiver walker allows an isolated launch diode.  Its
        # complete backward cone is verified against the lever below.
        layout = dict(format="minechip/event-layout-1", event_links=True,
                      inputs={f"d{i}": q for i, q in enumerate(board.inputs)},
                      outputs={f"q{i}": q for i, q in enumerate(board.outputs)})
        super().__init__(layout, board.blocks)
        self.doors = set()
        self.wall_sources = {}

    def decode_receiver(self, reader):
        bulb = lvs.shift(reader, self.dirs[reader])
        self.require(bulb, lvs.BULB)
        sensor = lvs.shift(bulb, lvs.UP)
        if self.kind(sensor) != "observer":
            return super().decode_receiver(reader)
        check = lvs.expect
        check(self.power(bulb) == (sensor,) and self.dirs[reader] == lvs.SIDE["west"],
              "LINK.RECEIVER", bulb, "unisolated receiver")
        self.rec[reader] = bulb, sensor
        count = 0
        q = sensor
        while self.kind(q) == "observer":
            check(self.facing(q) == lvs.UP and q not in self.observers,
                  "LINK.OBSERVER", q, "reversed or shared observer")
            self.observers.add(q)
            count += 1
            q = lvs.shift(q, lvs.UP)
        if self.kind(q) == lvs.WALL:
            check(count == 1, "LINK.SENSE", sensor, "expected a single bottom observer")
            door, cap, height = wallgrid.recover(self, q)
            for j in range(height):
                wall = lvs.shift(q, lvs.UP, j)
                self.wall_sources[wall] = door if j == height - 1 else lvs.shift(wall, lvs.UP)
        else:
            self.require(q, lvs.TRAP)
            door, cap = q, lvs.shift(q, lvs.SIDE["north"])
            check(self.facing(door) == lvs.SIDE["south"], "LINK.DOOR", door, "bad actuator")
        self.doors.add(door)
        launch = lvs.shift(cap, lvs.SIDE["west"])
        check(lvs.conductor(self.kind(cap)) and self.power(door) == (launch,)
              and self.driven[cap] == [launch] and cap[1] - bulb[1] == DROP,
              "LINK.CAP", cap, "incorrect drop or ambiguous drive")
        self.inputs_by_device[reader] = (launch,)
        self.delay[reader] = count + 1

    def recover(self):
        self.trace_devices()
        check = lvs.expect
        check(not self.locks and not self.subtract, "LINK.SIDE", None, "unexpected side input")
        for q, kind in self.kinds.items():
            check(all(self.prop(q, k, "false") == "false"
                      for k in ("powered", "lit", "open", "locked", "waterlogged")),
                  "LINK.PHASE", q, "link must start in a dry low state")
            if kind == "repeater":
                check(self.delay[q] == 1 and self.dirs[q] == lvs.SIDE["west"],
                      "LINK.LAUNCH", q, "expected an aligned 1 RT diode")
            if kind == lvs.WALL:
                check(self.prop(q, "up") == "false", "LINK.POST", q, "post starts high")
            if q in self.inputs_by_device and q not in self.inputs:
                check(len(self.inputs_by_device[q]) == 1, "LINK.MERGE", q, "non-unary source")
        for kind, used in (("observer", self.observers), (lvs.RAIL, self.rails),
                           (lvs.BULB, {v[0] for v in self.rec.values()}),
                           (lvs.TRAP, self.doors), (lvs.WALL, self.wall_uses)):
            check({q for q, k in self.kinds.items() if k == kind} == used,
                  "LINK.ORPHAN", None, f"unaccounted {kind}")
        for line in self.rail_links.values():
            fast_trunk._separation(self, line)
        for reader in self.rec:
            launch, = self.inputs_by_device[reader]
            self.require(launch, "repeater")
            check(self.inputs_by_device[launch][0] in self.inputs, "LINK.GLITCH", launch,
                  "only a direct isolated primary input may launch an edge")
        self.timing()
        return self.netlist()


def _preflight(e, delay):
    """Check pulses and held levels in the extracted GT network before Java."""
    step = 2 * delay + 4
    if e.rail_links:
        fastline.guard(e, step, SPAN)
    devices = {}
    for q, k in e.kinds.items():
        if k == "lever":
            devices[q] = Device("source")
        elif k in ("repeater", lvs.LAMP):
            devices[q] = Device("lamp" if k == lvs.LAMP else k, e.pin(q))
        elif k == "observer":
            devices[q] = Device(k, (lvs.shift(q, e.facing(q)),))
        elif k == "comparator":
            devices[q] = Device("compare", (e.rec[q][0],))
        elif k == lvs.RAIL:
            devices[q] = Device("rail", rail_sources(e, q))
        elif k == lvs.WALL:
            devices[q] = Device("wall", (e.wall_sources[q],))
        elif k in (lvs.BULB, lvs.TRAP):
            devices[q] = Device("bulb" if k == lvs.BULB else "trapdoor", e.power(q))
    watched = {i: e.pin(q)[0] for i, q in enumerate(e.outputs.values())}
    drive = (1, 1, 0, 0, 1, 0, 1, 0)
    edges = [(i * step + 1, q, 15 * v) for i, v in enumerate(drive) for q in e.inputs]
    result = Network(devices, probes=watched).run(edges, len(drive) * step + 8)
    if result["warning_counts"]:
        raise ValueError(f"invalid level transport {result['warning_counts']}")
    samples = result["samples"]
    expected = [(i * step + 1 + 2 * delay, 15 * v) for i, v in enumerate(drive)
                if v != (drive[i - 1] if i else 0)]
    for i in watched:
        actual = [(b["gt"], b["signals"][i]) for a, b in zip(samples, samples[1:])
                  if a["signals"][i] != b["signals"][i]]
        if actual != expected:
            raise ValueError(f"incorrect restored level edges on lane {i}: {actual}")
    return dict(status="PASS", tested_interval_gt=step, transitions_per_lane=len(expected))


def audit(board):
    """Rebuild the physical graph and prove the identity contract for all input words."""
    e = _Links(board)
    result = e.recover()
    delay = result.stats["delay_rt"]
    if any(e.arr[q] != delay for q in board.outputs):
        raise ValueError("unbalanced link")
    inputs = {f"d{i}": i + 2 for i in range(LANES)}
    outputs = {f"q{i}": i + 2 for i in range(LANES)}
    gold = Reference(inputs, outputs, {}, {}, None, [], "", "parallel identity", {})
    with TemporaryDirectory() as tmp:
        report = redproof.prove(gold, result.graph, tmp)
        if report["status"] != "PROVED":
            raise ValueError(f"link equivalence failed: {report}")
        redproof.replay(gold, result.graph, tmp)
    return dict(
        delay_rt=delay, lvs="PASS", preflight=_preflight(e, delay),
        materials=result.stats["materials"], monotone_outputs=True,
        redproof={key: report[key] for key in (
            "status", "checked_bits", "physical_graph_sha256", "miter_sha256",
            "reference_sha256", "evidence_sha256",
        )},
    )


def _board(vertical, fast, cycles):
    blocks = {}
    pins = [_lane(blocks, 4 * i, vertical, fast) for i in range(LANES)]
    inputs, outputs = map(list, zip(*pins, strict=True))
    board = Fixture(blocks, inputs, outputs, _vectors(cycles), 0, {})
    board.details.update(audit(board))
    board.period_gt = 2 * board.details["delay_rt"] + 20
    board.details.update(
        link=("braced_wall" if fast else "observer_column") if vertical
        else ("protected_rail" if fast else "repeater_chain"),
        lanes=LANES, span=DROP if vertical else SPAN, direction="down" if vertical else "east",
        launch="isolated lever, initially low, at most one edge per vector",
        restored="copper bulb and comparator" if vertical or fast else "repeater",
        min_edge_spacing_gt=2 * board.details["delay_rt"] + 4,
    )
    return board


def pairs(cycles: int) -> dict[str, tuple[Fixture, Fixture]]:
    if type(cycles) is not int or cycles < 1:
        raise ValueError("expected a positive cycle count")
    return {name: check_pair(tuple(_board(vertical, fast, cycles) for fast in (False, True)), cycles)
            for name, vertical in (("rail", False), ("wall", True))}
