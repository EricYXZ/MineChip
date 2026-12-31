"""Independent extraction of a mixed four-bit program socket.

Only proposed pin, row and aperture coordinates cross the placement boundary.
The actual reference levels, row controls, bus topology, comparator contacts
and ADC logic come from the placed blocks (or a saved-world readback).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter

from ..pnr import signal_strength as ss
from . import lvs
from .hex import _number


def _check(ok, pos, why):
    lvs.expect(ok, "HEX.ROM", pos, why)


def _point(p):
    _check(
        isinstance(p, (list, tuple)) and len(p) == 3 and all(type(v) is int for v in p),
        None,
        "bad physical ROM coordinate",
    )
    return tuple(p)


def _one(items, q):
    items = tuple(items)
    _check(len(items) == 1, q, "expected exactly one physical lead")
    return items[0]


@dataclass(frozen=True)
class Cell:
    select: tuple
    mask: tuple
    ref: tuple
    hi: tuple
    lo: tuple
    sense: tuple
    digit: int


@dataclass(frozen=True)
class Channel:
    bits: tuple
    rows: tuple
    bus: tuple
    adc: tuple
    out: tuple


@lru_cache(maxsize=2048)
def _parse(raw):
    kind, props = lvs.parse(raw)
    if lvs.conductor(kind):
        return "solid", None, 0
    if lvs.glass(kind):
        return "glass", None, 0
    if kind in {"redstone_block", "composter", "air", "lever"} | lvs.DIODES | lvs.TORCH:
        return ss._parse(raw)
    if kind == "observer":
        return "observer", lvs.FACING.get(props.get("facing", "south")), 0
    return kind, None, 0


class _View(ss._Layout):
    def __init__(self, blocks):
        self.cells = blocks

    def at(self, p):
        return _parse(self.cells.get(p, "air"))


def _canonical(value):
    """Independent inverse of the two-reference voltage representation."""
    if value <= 6 or value == 8:
        return value, 0
    if value == 7:
        return 8, 1
    return 15, 15 - value


def _single(view, p, mode):
    op, src, arg, delay = view.equation(p)
    _check(op == mode and delay == 1 and arg < 0, p, "wrong diode transfer or rear override")
    return src


def _cell(view, row, expected):
    select, mask, hi, lo = (_point(row[k]) for k in ("select", "mask", "hi", "lo"))
    _check(
        select == expected and lvs.parse(view.cells.get(select, "air"))[0] == "redstone_torch",
        select,
        "missing or transposed word-select torch",
    )
    _check(view.at(ss._add(select, ss._DOWN))[0] == "solid", select, "unsupported decoder")
    pins = _single(view, mask, "subtract")
    _check(
        len(pins) == 2
        and pins[0] == ss._add(select, ss._UP)
        and view.equation(pins[0])[:2] == ("max", (select,)),
        mask,
        "nonexclusive row selection",
    )
    ref = pins[1]
    sources = _single(view, ref, "subtract")
    _check(len(sources) == 2 and sources[0] == hi, ref, "incorrect high reference")
    sense = sources[1]
    _check(_single(view, sense, "compare") == (lo,), sense, "incorrect low reference")
    a, _, high = view.at(hi)
    b, _, low = view.at(lo)
    delta = high - low
    _check(
        a in ("composter", "power")
        and b == "composter"
        and 0 <= delta <= 15
        and (high, low) == _canonical(delta),
        hi,
        "noncanonical nibble or unsafe reference",
    )
    return Cell(select, mask, ref, hi, lo, sense, 15 - delta)


class Socket:
    def __init__(self, info, blocks, partial):
        self.partial = partial
        self.view = _View(blocks)
        self.info = info
        self.depth = 1 << len(info["address_z"])
        self.width = len(info["data_z"])
        doc = info["hex"]
        _check(
            doc["format"] == "minechip/hex-program-1" and doc["channels"],
            None,
            "missing or unsupported mixed socket",
        )
        self.channels = []
        self.bit_columns = set()
        self.selects = set()
        self.contacts = set()
        self.output_bits = {}
        words = [0] * self.depth
        x, y = info["x"], info["y"]
        self.direct_bus = None
        for raw in doc["channels"]:
            bits = tuple(raw["bits"])
            _check(
                len(bits) == 4
                and all(type(i) is int and 0 <= i < self.width for i in bits)
                and bits == tuple(range(bits[0], bits[0] + 4))
                and not bits[0] % 4
                and self.bit_columns.isdisjoint(bits)
                and len(raw["rows"]) == self.depth,
                None,
                "incomplete or overlapping ROM channel",
            )
            self.bit_columns.update(bits)
            z = info["data_z"][bits[0]] + 2
            bus = _point(raw["bus"])
            direct = bus == (x - 2 * self.depth, y + 6, z)
            _check(
                (direct or bus == (x - 2 * (self.depth + 1), y + 6, z))
                and self.view.at(bus)[0] == "solid"
                and self.direct_bus in (None, direct),
                bus,
                "displaced bus endpoint",
            )
            self.direct_bus = direct
            cells = []
            for i, row in enumerate(raw["rows"]):
                expected = (x - 2 * (i + 1), y + 5, z + (-2 if not i % 2 else 2))
                cell = _cell(self.view, row, expected)
                cells.append(cell)
                self.selects.add(cell.select)
                _check(
                    cell.hi != cell.lo and not self.contacts.intersection((cell.hi, cell.lo)),
                    cell.hi,
                    "two physical programming contacts coincide",
                )
                self.contacts.update((cell.hi, cell.lo))
                words[i] |= cell.digit << bits[0]
            adc, out = (), ()
            if not partial:
                adc = tuple(map(_point, raw["adc"]))
                out = tuple(map(_point, raw["out"]))
                _check(
                    len(adc) == len(set(adc)) == 3
                    and len(out) == len(set(out)) == 4
                    and not self.output_bits.keys() & set(out),
                    bus,
                    "aliased or missing ADC pins",
                )
                self.output_bits.update(zip(out, bits, strict=True))
            self.channels.append(Channel(bits, tuple(cells), bus, adc, out))
        self.channels = tuple(self.channels)
        _check(
            self.bit_columns == set(range(4 * (self.width // 4))),
            None,
            "unmapped full ROM digit or non-tail binary column",
        )
        self.words = tuple(words)
        self._trace()
        self._banks()
        if not partial:
            depths = {len(chain) for chain in self.restore_chains.values()}
            lengths = {x - c.out[0][0] + 2 for c in self.channels}
            _check(
                len(depths) == len(lengths) == 1, None, "inconsistent physical receiver profiles"
            )
            profile = "compact" if depths == {1} else "balanced"
            if self.direct_bus:
                _check(depths == {1}, None, "wrong direct receiver restoration depth")
                profile = "balanced22"
                for channel in self.channels:
                    self._direct_receiver(channel)
            _check(doc.get("receiver", "compact") == profile, None, "wrong receiver profile")
            if "size" in info:
                _check(info["size"][0] in lengths, None, "incorrect physical socket span")

    def _trace(self):
        nodes = {}
        pending = [q for c in self.channels for q in ((c.bus,) if self.partial else c.out)]
        fanout = defaultdict(set)
        while pending:
            p = pending.pop()
            if p in nodes:
                continue
            if p in self.selects:
                eq = ("select", (), -1, 0)
            elif lvs.parse(self.view.cells.get(p, "air"))[0] == lvs.TIE:
                _check(not list(self.view.drivers(p)), p, "energized cold bus termination")
                eq = ("constant", (), 0, 0)
            else:
                eq = self.view.equation(p)
            kind, parents, arg, _ = nodes[p] = eq
            _check(
                kind in ("constant", "select", "max", "repeater", "compare", "subtract", "torch"),
                p,
                "foreign input to analog cone",
            )
            if kind == "constant":
                _check(
                    lvs.parse(self.view.cells[p])[0] in (lvs.TIE, "composter", "redstone_block"),
                    p,
                    "unsupported analog reference",
                )
            if kind in ("compare", "subtract"):
                _check(arg < 0, p, "disallowed through-block reference")
            if kind == "max":
                _check(0 < len(parents) <= 3, p, "unconnected or overdriven bus")
            for q in parents:
                fanout[q].add(p)
            pending.extend(parents)
        _check(self.contacts | self.selects <= nodes.keys(), None, "unread programming contact")
        self.eq = nodes
        self.fanout = fanout
        try:
            self.order = tuple(
                TopologicalSorter({p: v[1] for p, v in nodes.items()}).static_order()
            )
        except CycleError as problem:
            raise lvs.RuleError("HEX.ROM", problem.args[1][0], "cyclic analog cone") from problem
        self.devices = {
            p
            for p, (kind, *_) in nodes.items()
            if kind not in ("select", "max") and lvs.parse(self.view.cells[p])[0] != lvs.TIE
        }
        self.arcs = {}
        self.arr = {}
        for p in self.order:
            kind, parents, _, delay = nodes[p]
            self.arr[p] = delay + max((self.arr[q] for q in parents), default=0)
            if p not in self.devices:
                continue

            def active(q):
                return nodes[q][1] if nodes[q][0] == "max" else (q,)

            rear = active(parents[0]) if parents else ()
            side = tuple(r for q in parents[1:] for r in active(q))
            self.arcs[p] = (rear, side)
        for channel in self.channels:
            for row in channel.rows:
                for q, dest in (
                    (row.hi, row.ref),
                    (row.lo, row.sense),
                    (row.sense, row.ref),
                    (row.ref, row.mask),
                ):
                    _check(fanout[q] == {dest}, q, "programming cell has an unintended load")

    def _banks(self):
        self.collectors = {}
        self.adc_sites = {}
        self.restore_chains = {}
        self.points = {}
        for channel in self.channels:
            j = channel.bits[0] // 4
            cells = {c.mask: i for i, c in enumerate(channel.rows)}
            seen = set()
            found = []
            todo = [channel.bus]
            while todo:
                p = todo.pop()
                _check(p not in seen, p, "repeated or recursive strength route")
                seen.add(p)
                if p in cells:
                    found.append(cells[p])
                    continue
                kind, parents, arg, _ = self.eq[p]
                _check(
                    kind == "max"
                    or (kind == "compare" and len(parents) == 1)
                    or (
                        kind == "constant"
                        and arg == 0
                        and lvs.parse(self.view.cells[p])[0] == lvs.TIE
                    ),
                    p,
                    "unexpected driver or arithmetic in ROM bus",
                )
                todo.extend(parents)
            _check(
                sorted(found) == list(range(self.depth)), channel.bus, "wrong contributing row set"
            )
            previous = None
            for i, cell in enumerate(channel.rows):
                junction = _one(self.fanout[cell.mask], cell.mask)
                op, parents, _, _ = self.eq[junction]
                _check(op == "max" and len(parents) == 2, junction, "broken row merge")
                through = _one((q for q in parents if q != cell.mask), junction)
                op, inputs, _, _ = self.eq[through]
                _check(op == "compare" and len(inputs) == 1, through, "unrestored row transfer")
                if previous is None:
                    _check(
                        lvs.parse(self.view.cells[inputs[0]])[0] == lvs.TIE,
                        through,
                        "missing cold strength source",
                    )
                else:
                    _check(inputs == (previous,), through, "out-of-order or bypassed row")
                for role, q in (
                    ("select", cell.select),
                    ("hi", cell.hi),
                    ("lo", cell.lo),
                    ("sense", cell.sense),
                    ("reference", cell.ref),
                    ("mask", cell.mask),
                    ("prior", through),
                    ("merge", junction),
                ):
                    self.points[j, i, role] = q
                previous = junction
            if self.direct_bus:
                _check(channel.bus == previous, channel.bus, "bypassed final word merge")
            else:
                end = _one(self.eq[channel.bus][1], channel.bus)
                _check(self.eq[end][:2] == ("compare", (previous,)), end, "disconnected bus tail")
            self.points[j, "bus"] = channel.bus
            self.collectors[channel.bus] = frozenset(seen)
            if not self.partial:
                self._adc(channel)

    def _adc(self, channel):
        j = channel.bits[0] // 4
        for k, p in zip((8, 4, 2), channel.adc, strict=True):
            _check(
                p in self.eq and self.eq[p][0] == "subtract" and len(self.eq[p][1]) == 2,
                p,
                "missing analog residue",
            )
            side = self.eq[p][1][1]
            q = side
            while self.eq[q][0] in ("compare", "max") and len(self.eq[q][1]) == 1:
                (q,) = self.eq[q][1]
            _check(
                self.eq[q][0] == "subtract" and len(self.eq[q][1]) == 2,
                q,
                "missing weighted correction",
            )
            restore = self.eq[q][1][1]
            _check(
                self.eq[restore][0] == "repeater",
                restore,
                "invalid threshold restoration",
            )
            # A balanced digitizer can delay the restored polarity through
            # several buffers. Trace the entire private leg to the raw
            # threshold, without treating any intermediate bit as an input.
            next_load, threshold = q, restore
            relays = []
            while self.eq[threshold][0] in ("repeater", "max"):
                kind, sources, _, delay = self.eq[threshold]
                _check(
                    len(sources) == 1
                    and self.fanout[threshold] == {next_load}
                    and delay == int(kind == "repeater"),
                    threshold,
                    "branched, retimed or mixed restoration leg",
                )
                if kind == "repeater":
                    relays.append(threshold)
                next_load, threshold = threshold, sources[0]
            _check(
                self.eq[threshold][0] in ("compare", "subtract")
                and len(self.eq[threshold][1]) == 2
                and self.fanout[threshold] == {next_load},
                threshold,
                "missing raw digitizer threshold",
            )
            self.restore_chains[j, k] = tuple(reversed(relays))
            self.points[j, k, "residue"] = p
            self.points[j, k, "threshold"] = threshold
            self.points[j, k, "correction"] = q
            self.points[j, k, "restore"] = relays[-1]
            for n, contact in enumerate(self.restore_chains[j, k][1:], 1):
                self.points[j, k, "restore", n] = contact
        for bit, p in enumerate(channel.out):
            _check(
                p in self.eq and self.eq[p][0] == "repeater" and self.eq[p][3] == 1,
                p,
                "digitizer does not restore through a one-RT diode",
            )
            _check(
                p[0] == channel.out[0][0] < channel.bus[0]
                and p[1] == channel.bus[1]
                and p[2] == self.info["data_z"][channel.bits[bit]],
                p,
                "displaced or permuted physical output rail",
            )
            self.points[j, bit, "output"] = p
        pending = list(channel.out)
        domain = set()
        while pending:
            p = pending.pop()
            if p in domain or p == channel.bus:
                continue
            domain.add(p)
            kind, parents, _, _ = self.eq[p]
            _check(kind != "select" and p not in self.contacts, p, "cross-channel decoder drive")
            pending.extend(parents)
        _check(
            set(channel.adc) <= domain and any(channel.bus in self.eq[p][1] for p in domain),
            channel.bus,
            "digitizer bypasses actual bus",
        )
        _check(
            all(domain.isdisjoint(other) for other in self.adc_sites.values()),
            channel.bus,
            "two digitizers share internal circuitry",
        )
        self.adc_sites[channel.bus] = frozenset(domain)

    def _direct_receiver(self, channel):
        """Check two physical voltage readers at the final word junction.

        Both paths of every residue must arrive together. Measure from the
        true final collector and ignore only level references with no path
        from it. The two first readers are distinct proof endpoints.
        """
        bus = channel.bus
        j = channel.bits[0] // 4
        peers = sorted(self.fanout[bus])
        _check(
            len(peers) == 2
            and all(self.eq[q][:2] == ("compare", (bus,)) for q in peers)
            and all(q in self.adc_sites[bus] for q in peers)
            and bus[0] - channel.out[0][0] + 1 == 22,
            bus,
            "invalid direct receiver span or branched ADC entry",
        )
        for i, q in enumerate(peers):
            self.points[j, i, "entry"] = q
        arrival = {bus: 0}
        for p in self.order:
            if p not in self.adc_sites[bus]:
                continue
            op, pins, _, delay = self.eq[p]
            _check(delay == int(op not in ("max", "constant")), p, "retimed ADC branch")
            times = [arrival[q] for q in pins if q in arrival]
            if p in channel.adc:
                _check(len(times) == 2 and times[0] == times[1], p,
                       "unequal main and correction paths")
            if times:
                arrival[p] = max(times) + delay
        _check(
            [arrival.get(p) for p in channel.adc] == [7, 14, 21]
            and all(p in arrival for p in channel.out),
            bus, "wrong measured ADC transfer time",
        )

    def adc_sweep(self):
        """Exercise every analog level even for a blank or constant ROM."""
        for channel in self.channels:
            bus = channel.bus
            order = [p for p in self.order if p in self.adc_sites[bus]]
            j = channel.bits[0] // 4
            for value in range(16):
                levels = {bus: value}
                for p in order:
                    op, src, arg, _ = self.eq[p]
                    levels[p] = _number(op, [levels[q] for q in src], arg)
                for k in (2, 4, 8):
                    _check(
                        levels[self.points[j, k, "residue"]] == value % k
                        and levels[self.points[j, k, "threshold"]] == max(0, k - value % (2 * k))
                        and all(
                            levels[p] == (0 if value & k else 15) for p in self.restore_chains[j, k]
                        )
                        and levels[self.points[j, k, "correction"]] == value & k,
                        bus,
                        "incorrect ADC amplitude",
                    )
                _check(
                    [levels[p] for p in channel.out] == [15 * (value >> i & 1) for i in range(4)],
                    bus,
                    "wrong digitizer output",
                )
                yield bytes(levels[p] for p in order)

    def isolate(self, e):
        """Only restored outputs may leave. Also test absent high-reference contacts."""
        internal = self.devices - self.output_bits.keys()
        for p, pins in e.inputs_by_device.items():
            if p not in self.devices:
                _check(
                    not internal.intersection(pins), p, "a raw ROM strength feeds external logic"
                )
        for c in self.channels:
            for cell in c.rows:
                for source, reader in ((cell.hi, cell.ref), (cell.lo, cell.sense)):
                    for d in lvs.DIRECTIONS:
                        q = lvs.shift(source, d)
                        if q == reader:
                            continue
                        kind = e.kind(q)
                        _check(
                            kind not in {lvs.BULB, lvs.TRAP, lvs.LAMP, lvs.RAIL, "observer"},
                            q,
                            "a programming reference can drive an external mechanism",
                        )
                        if kind in lvs.DIODES:
                            back = e.dirs[q]
                            _check(
                                lvs.shift(q, back) != source
                                and not (
                                    kind == "comparator"
                                    and not d[1]
                                    and d[0] * back[0] + d[2] * back[2] == 0
                                ),
                                q,
                                "adjacent reference bypasses its exclusive reader",
                            )
                        if lvs.conductor(kind) and not d[1]:
                            beyond = lvs.shift(q, d)
                            _check(
                                e.kind(beyond) != "comparator"
                                or lvs.shift(beyond, e.dirs[beyond]) != q,
                                beyond,
                                "a later composter can override another comparator",
                            )

    def stats(self):
        return dict(
            format="minechip/hex-program-lvs-1",
            channels=len(self.channels),
            binary_tail=self.width - len(self.bit_columns),
            contacts=len(self.contacts),
            masks=len(self.selects),
            devices=len(self.devices),
            depth=self.depth,
            adc_bits=len(self.output_bits),
            max_select_to_output_rt=max((self.arr[p] for p in self.output_bits), default=0),
        )

    def levels(self, select_levels):
        """Return all physical voltages for an arbitrary binary selection at each real torch."""
        values = {}
        for p in self.order:
            op, parents, arg, _ = self.eq[p]
            if op == "select":
                v = select_levels[p]
                _check(v in (0, 1, 15), p, "row selection must be a binary level")
                values[p] = 15 * int(bool(v))
            else:
                values[p] = _number(op, [values[q] for q in parents], arg)
        return values


def inspect(layout, blocks=None, *, partial=False):
    """Extract from the whole layout or a program_rom header plus an explicit block map."""
    info = layout.get("program_rom", layout)
    if blocks is None:
        blocks = layout["blocks"]
    if not isinstance(blocks, Mapping):
        blocks = lvs.layout_blocks({"blocks": blocks})
    socket = Socket(info, blocks, partial)
    if not partial:
        for _ in socket.adc_sweep():
            pass
    return socket


def certify(layout, folder, *, blocks=None, replay=False):
    from .hybrid_rom_proof import verify

    socket = inspect(layout, blocks)
    phase = None
    if socket.info["hex"].get("receiver") in ("balanced", "balanced22") and (
        layout.get("registers") or socket.info.get("direct") or socket.info.get("address_q")
    ):
        from .hybrid_timing import address_phase

        phase = address_phase(layout, socket.view.cells)
    return verify(socket, folder, replay=replay, phase=phase)
