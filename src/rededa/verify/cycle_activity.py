"""Forecast Java 26.4 block writes and neighbor callbacks on actual Weave voxels.

This is a workload model, not a second simulator. The GT event engine supplies
all transitions. A block's control state (a repeater's side lock, a bulb's
power bit) can change even when its visible output stays fixed.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from . import lvs
from .levels import passive_levels, settled
from .preview import devices_for
from .ticks import Network

# Callback multiplicities observed with the Java 26.4 Meter on the supported
# dust-free fabric. A torch broadcasts around itself and its neighbors. A
# comparator notifies both its own and the output block's neighborhood.
_CALLS = {
    "source": 18,
    "repeater": 6,
    "torch": 42,
    "observer": 6,
    "rail": 24,
    "compare": 12,
    "subtract": 12,
    "bulb": 6,
}
_PATTERNS = (0xFF, 0x00, 0x55, 0xAA, 0x33, 0xCC, 0x69, 0x96)
_ENABLE = {"enable", "en", "ce", "run", "we", "write", "load", "valid", "start"}
_RESET = {"rst", "reset", "clear", "clr", "reset_n", "rst_n", "rstn", "resetn"}


def _stimulus(names, index):
    pattern = _PATTERNS[index % len(_PATTERNS)]
    for j, name in enumerate(names):
        k = name.lower()
        if k in _RESET:
            value = int((index == 0) != k.endswith("n"))
        elif k in _ENABLE:
            value = int(index % 8 != 1)
        else:
            # Rotate the mask for the next byte, so a wide bus is not just
            # eight copies of one correlated low word.
            value = (pattern >> ((j + j // 8) % 8)) & 1
        yield name, value


class _Meter:
    pulse_nodes = frozenset()

    def __init__(self, e, devices, start, stop):
        self.start, self.stop = start, stop
        self.by_gt = Counter()
        self.totals = Counter()
        self.calls = 0
        self.lock_sinks = Counter(e.locks.values())
        self.bulbs = defaultdict(list)
        self.bulb_power = {}
        self.bulb_reads = {}
        self.clock = (
            tuple(e.oscillator["root"])
            if e.oscillator
            else next((p for p, name in e.inputs.items() if name == e.clock), None)
        )
        self.edges = 0
        for p, device in devices.items():
            if device.kind != "bulb":
                continue
            for q in device.rear:
                self.bulbs[q].append(p)
            self.bulb_power[p] = device.powered
            readers = 0
            for delta in lvs.SIDE.values():
                neighbor = lvs.shift(p, delta)
                if lvs.conductor(e.kind(neighbor)):
                    neighbor = lvs.shift(neighbor, delta)
                readers += int(e.kind(neighbor) == "comparator")
            self.bulb_reads[p] = readers

    def _write(self, gt, k, n=1, extra=0):
        self.by_gt[gt] += n
        self.totals[k] += n
        self.calls += n * _CALLS.get(k, 0) + extra

    def changed_at(self, net, p, value):
        gt = net.now
        active = self.start <= gt < self.stop
        if active:
            kind = net.devices[p].kind
            if kind != "bulb":
                self._write(gt, kind)
            if p in self.lock_sinks:
                self._write(gt, "repeater", self.lock_sinks[p])
            if p == self.clock and value:
                self.edges += 1
        if p in self.bulbs:
            for bulb in self.bulbs[p]:
                powered = any(net.values[q] for q in net.devices[bulb].rear)
                if powered != self.bulb_power[bulb]:
                    self.bulb_power[bulb] = powered
                    if active:
                        # One BlockState write changes both POWERED and LIT
                        # on a rise. A fall clears only POWERED.
                        self._write(gt, "bulb", extra=self.bulb_reads[bulb])

    def report(self, edges):
        counts = self.totals
        return dict(
            cycles=edges,
            profile_gt=self.stop - self.start,
            clock_edges=self.edges,
            state_changes=counts.total() / edges,
            neighbor_calls=self.calls / edges,
            rail_updates=counts["rail"] / edges,
            # Weave LVS currently rejects redstone_wire, so a dust-free
            # layout has neither wire changes nor calls targeting dust.
            dust_updates=0,
            dust_neighbor_calls=0,
            block_entity_updates=(counts["compare"] + counts["subtract"]) / edges,
            peak_per_gt=max(self.by_gt.values(), default=0),
            input_changes=counts["source"] / edges,
            repeater_changes=counts["repeater"] / edges,
            torch_changes=counts["torch"] / edges,
            observer_changes=counts["observer"] / edges,
            bulb_changes=counts["bulb"] / edges,
        )


def _profile(layout, blocks, physical, period_gt, edges, planned=None):
    if (
        type(period_gt) is not int
        or period_gt < 1
        or type(edges) is not int
        or not 1 <= edges <= 256
    ):
        raise ValueError("cycle activity requires a positive period and 1..256 cycles")
    e = lvs.Extractor(layout, blocks)
    checked = e.extract()
    if checked.graph != physical.graph or checked.stats["delay_rt"] != physical.stats["delay_rt"]:
        raise ValueError("activity forecast does not match the extracted design")
    if layout.get("memories") or layout.get("sram"):
        from .memory_ticks import bind

        bind(e, checked.stats)
    idle = layout.get("idle_state") or layout.get("initial_state") or planned or {}
    values = settled(e, {}, idle)
    passive_levels(e, values)
    devices = devices_for(e, values)
    pins = {name: p for p, name in e.inputs.items() if name != e.clock}
    names = sorted(pins)
    drives = []
    if e.oscillator:
        period_gt = e.oscillator["period_gt"]
        # A running ring requires held primary data. Prime it once and
        # discard two complete warm-up periods including the RUN edge.
        for name, value in _stimulus(names, 2):
            if value:
                drives.append((0, pins[name], 15))
        run = checked.stats["settle_gt"] + 8
        drives.append((run, e.ctl, 15))
        start = run + 2 * period_gt
        step = period_gt
    else:
        start = 0
        # Java's manual test vector wait applies separately to data setup,
        # rising STEP and falling STEP. Always measure the complete cycle.
        step = period_gt * (3 if e.clock else 1)
        clock = tuple(layout["inputs"][e.clock]) if e.clock else None
        previous = {}
        for i in range(edges):
            for name, value in _stimulus(names, i):
                if previous.get(name, 0) != value:
                    drives.append((i * step, pins[name], 15 * value))
                    previous[name] = value
            if clock:
                drives.extend(
                    [((3 * i + 1) * period_gt, clock, 15), ((3 * i + 2) * period_gt, clock, 0)]
                )
    stop = start + edges * step
    meter = _Meter(e, devices, start, stop)
    # The physical check above is independent of the simulation. Release its
    # reverse maps before allocating a second copy of the fanout on large dies.
    clock, oscillator = bool(e.clock), bool(e.oscillator)
    entities = checked.stats["materials"].get("comparator", 0)
    del e, checked, values
    network = Network(devices, monitor=meter, trace_limit=2, event_limit=10_000_000)
    trace = network.run(drives, stop - 1)
    if clock and meter.edges != edges:
        raise ValueError(f"cycle activity observed {meter.edges} of {edges} real clock edges")
    result = meter.report(edges)
    if "ticket_objective" in layout:
        from ..pnr.chunk_fit import loaded
        ticket = layout["ticket_objective"]
        chunks = loaded(blocks, layout["pads"], deck=ticket["deck"])
        if chunks != ticket["chunks"]:
            raise ValueError("wallclock ticket count disagrees with physical occupancy")
    else:
        chunks = len({(x // 16, z // 16) for x, _, z in blocks})
    result.update(
        period_gt=step,
        window_gt=period_gt,
        chunks=chunks,
        block_entities=entities,
        pending=trace["pending"],
        stimulus_count=1 if oscillator else edges,
        oscillator=int(oscillator),
        burnout_count=trace["warning_counts"].get("TORCH_BURNOUT", 0),
    )
    return result


def predict(chip, physical, period_gt, *, edges=8):
    """Forecast a candidate directly from Chip/Geometry with no filesystem I/O."""
    # During search presets have been elaborated onto the physical plan,
    # but the persistent copies are only written once a winner is selected.
    circuit = getattr(getattr(chip, "plan", None), "c", None)
    planned = getattr(circuit, "initial_state", None)
    return _profile(vars(chip), chip.blocks, physical, period_gt, edges, planned)


def predict_layout(layout, physical, period_gt, *, edges=8):
    """Replay the same deterministic workload from an existing layout.json."""
    if layout.get("format") != "weave/2":
        raise ValueError("cycle activity requires a physical Weave layout")
    return _profile(layout, lvs.layout_blocks(layout), physical, period_gt, edges)
