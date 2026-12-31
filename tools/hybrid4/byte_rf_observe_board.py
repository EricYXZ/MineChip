"""The quoted asynchronous pair, its physical observation points and exact drives.

The selected macro has one enable, one independent read and no capture pin.
A missing address is not a storage cell. Raw drivers are audited independently
of their adjacent lamps. Neither a clocked receiver nor a timing score is
available in this protocol.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from types import SimpleNamespace

from rededa.verify.hex import _number
from tools.weave3_micro.meter import require
from tools.weave3_micro.model import Fixture

from . import banked_voltage_clock as strobe, byte_lab_board as common
from . import byte_rf_gt as gt, byte_rf_lvs as lvs, byte_rf_quote as quote
from . import byte_rf_tiles as tiles, cold, lab_io as io
from .byte_lab_vectors import bits

HALF_GT = 512


@dataclass(frozen=True)
class Phase:
    data: int
    write_code: int
    read_code: int
    we: int
    rising: bool
    words: tuple
    write_slot: int | None
    read_slot: int | None

    @property
    def wa(self):
        # The inherited observer looks up the prior word even on an inhibited
        # gate. No new slot is allocated for a hole in the address space.
        return 0 if self.write_slot is None else self.write_slot

    @property
    def mask(self):
        # This is an audit count in bytes, never a second physical WE.
        return 15 if self.we and self.write_slot is not None else 0

    def enabled(self, row, lane):
        return bool(self.rising and self.we and row is not None and row == self.write_slot)

    @property
    def drive(self):
        return (
            bits(self.data, 32)
            + bits(self.write_code, 5)
            + bits(self.read_code, 5)
            + bits(self.we, 1)
            + str(int(self.rising))
        )

    @property
    def lamps(self):
        return bits(self.words[self.read_slot] if self.read_slot is not None else 0, 32)

    @property
    def pins(self):
        return self.drive, self.lamps


def contract(s):
    require(
        s.decision() == "mirror_1r1w"
        and s.width == 32
        and s.depth == 31
        and s.read_bits == (5,)
        and s.write_bits == 5
        and s.groups == 1
        and s.write_codes == s.read_codes[0]
        and set(s.write_codes) == set(range(1, 32)),
        "not the qualified 31-word independent-address interface",
    )


def workload(s, operations):
    """Recompute state from public little-endian wires independently of GT._plan."""
    contract(s)
    require(
        len(operations) == 127 and io.sha(operations) == io.sha(gt.operations(s)),
        "substituted or incomplete matched schedule",
    )
    slot = {code: i for i, code in enumerate(s.write_codes)}
    words = (0,) * s.depth
    rows = [Phase(0, 0, 0, 0, False, words, None, None)]
    for data, wa, ra, we in operations:
        w, r = slot.get(wa), slot.get(ra)
        low = Phase(data, wa, ra, we, False, words, w, r)
        if we and w is not None:
            words = (*words[:w], data, *words[w + 1 :])
        high = Phase(data, wa, ra, we, True, words, w, r)
        require(
            len(low.drive) == len(high.drive) == 44 and low.drive[:-1] == high.drive[:-1],
            "pulse changed control or data pins",
        )
        rows.extend((low, high))
    park = Phase(0, 0, 0, 0, False, words, None, None)
    rows.extend((park, park))
    require(
        len(rows) == 257
        and all(set(bits_) == {"0", "1"} for bits_ in zip(*(r.lamps for r in rows), strict=True))
        and sum(bool(r.rising and r.mask) for r in rows) == 2 * s.depth
        and any(r.rising and r.we and r.write_slot is None for r in rows)
        and {r.read_code for r in rows} == set(range(32)),
        "missing operation coverage",
    )
    return tuple(rows)


def _electrodes(e):
    """Observe every physical mask, real analog splice and conversion boundary."""
    points = {}
    for (r, j), c in e.cells.items():
        roles = dict(
            din=e.write_drive[r, j],
            write=c.write,
            feedback=c.feedback,
            q=c.junction,
            retained=c.retained,
            read=e.read_drive[r, j],
            write_gate=e.masks[r, j]["write"],
            feedback_gate=e.masks[r, j]["feedback"],
            sense_gate=e.masks[r, j]["read"],
            word=e.taps[j, "word", r],
        )
        for role, p in roles.items():
            points[j, role, r] = p
    for j in range(e.spec.lanes):
        points[j, "bus"] = e.junctions[j]
        points[j, "packed"] = e.taps["packed", "d", j]
        for k in range(4):
            points[j, "output", k] = e.outputs[4 * j + k]
            points[j, "weight", k] = e.taps["weight", "d", 4 * j + k]
        for weight in (8, 4, 2):
            for role in ("correction", "threshold", "residual"):
                points[j, role, weight] = e.taps[j, role, weight]
    require(
        len(points) == len(set(points.values())) == e.spec.lanes * (10 * e.spec.depth + 19)
        and set(points.values()) <= e.eq.keys(),
        "incomplete or aliased physical electrode",
    )
    return points


class Board(common.Board):
    """A non-scoring fixture. The emitted material must equal the replayed quote."""

    def __init__(self, side, spec, receipt):
        contract(spec)
        require(side in ("A", "B"), "unknown comparison side")
        self.spec = spec
        self.side, self.width, self.depth = side, spec.width, spec.depth
        self.lock_drivers, self.electrodes = {}, {}
        if side == "A":
            a = quote.prepare_control(spec)
            self.extractor = a.e
            self.sockets = list(a.master.outputs.values())
            self.blocks, self.inputs, self.drivers = dict(a.e.b), list(a.inputs), list(a.outputs)
            self.q = {divmod(i, spec.width): p for i, p in enumerate(a.q)}
            self.arm = self.probes = list(a.q)
            self.lock_drivers = dict(a.e.locks)
            step = (0, 0, 1)
            require(
                set(self.probes) == self.lock_drivers.keys()
                and self.drivers == [(x, y, z - 1) for x, y, z in self.sockets],
                "uncovered W3 latch or different driver",
            )
            t = receipt["binary_timing"]
            self.delay_rt = max(
                t["write_rt"] + t["read_rt"] + 6, t["address_read_rt"], t["setup_rt"]
            )
        else:
            raw = tiles.build(spec, pitch=6)
            e = self.bank = lvs.Bank(raw)
            c = self.clocked = tiles.attach(raw)
            self.control = strobe.validate(c, [e])
            self.sockets, self.inputs, self.blocks = list(c.outputs), list(c.inputs), dict(c.blocks)
            self.drivers = [(x + 1, y, z) for x, y, z in self.sockets]
            step = (-1, 0, 0)
            self.union, self.q = e.eq, dict(e.sample)
            self.electrodes = _electrodes(e)
            self.arm = [cell.write for cell in e.cells.values()]
            self.probes = []
            for key, cell in sorted(e.cells.items()):
                ring = sorted(p for p in cell.loop if e.eq[p][0] in ("compare", "subtract"))
                require(len(ring) == 4 and self.q[key] in ring, "nonphysical nibble probe")
                self.probes.extend(ring)
            opened, inhibit, closed = e.metrics["aperture_rt"]
            self.channels = [
                SimpleNamespace(open_rt=opened, inhibit_rt=inhibit, close_rt=closed)
                for _ in range(spec.lanes)
            ]
            self.delay_rt = max(
                e.metrics["conservative_settle_rt"] + 3,
                receipt["voltage_timing"]["clock_to_read_rt"],
            )
        self.material = quote.material(self.blocks, self.sockets, self.inputs, step)
        require(self.material == receipt["material"][side], "fixture differs from quoted material")
        self.outputs = common._lamps(self.blocks, self.sockets, step)
        self.blocks.update(dict.fromkeys(self.outputs, "redstone_lamp"))
        self.static, self.devices = common._render_table(self.blocks)
        self.comparators, self.locks = cold._pins(self)
        require(
            len(self.probes) == len(set(self.probes)) == spec.state_bits
            and set(self.probes) <= set(self.comparators + self.locks)
            and len(self.inputs) == len(set(self.inputs)) == 44
            and len(self.outputs) == 32
            and len(self.q) == len(set(self.q.values()))
            and len(self.q) * (4 if side == "B" else 1) == spec.state_bits,
            "aliased or unmonitored contact",
        )
        self.details = dict(
            technology=side,
            width=spec.width,
            depth=spec.depth,
            groups=spec.groups,
            delay_rt=self.delay_rt,
            physical_q=len(self.q),
            scored=False,
            material_sha256=self.material["layout_sha256"],
        )
        self.fixture = Fixture(
            self.blocks,
            self.inputs,
            self.outputs,
            [],
            HALF_GT,
            self.details,
            group=1,
            late=sorted(self.arm),
        )

    @lru_cache(maxsize=2)
    def values(self, phase):
        if self.side == "A":
            return super().values(phase)
        e = self.bank
        values = e.levels(phase.data, phase.write_code, phase.read_code, phase.we, 0, phase.words)
        for p, dev in self.control.items():
            if p == self.inputs[-1]:
                n = 15 * int(phase.rising)
            elif dev.kind == "wire":
                n = max(values[q] for q in dev.rear)
            else:
                n = _number(dev.kind, [values[q] for q in dev.rear], -1)
            require(values.setdefault(p, n) == n, "one-shot conflicts with quiescent core")
        require(values[self.clocked.pulse] == 0, "one-shot still active")
        for (r, j), cell in e.cells.items():
            require(
                all(values[p] == phase.words[r] >> (4 * j) & 15 for p in cell.loop),
                "unstable retained nibble",
            )
        for p, q, bit in zip(self.outputs, self.drivers, phase.lamps, strict=True):
            require(
                values[q] == 15 * int(bit), "native ADC differs from independently selected word"
            )
            values[p] = values[q]
        return values

    def timed_probes(self, phases):
        raise ValueError("a diagnostic cannot supply a timing trial")
