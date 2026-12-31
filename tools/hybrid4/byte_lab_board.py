"""Physical W3 1R1W and 4-bit voltage 1R1W fixtures on identical public roles.

Both bare masters terminate in a 1 RT restoring diode and a strong socket.
The only display loads are one lamp per bit directly beyond these sockets.
No reference value is materialized in the world.
"""

from __future__ import annotations

from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

from rededa import logic, redproof, rtl
from rededa.verify import levels
from rededa.export import anvil
from rededa.pnr import near_bank, near_bank_lvs
from rededa.synth import cluster_logic
from rededa.verify.hex import _number
from tools.weave3_micro.meter import digest, require
from tools.weave3_micro.model import Fixture

from . import bank_guard, banked_binary, banked_voltage, banked_voltage_check as check
from . import banked_voltage_clock as strobe, byte_lab_vectors as v, cold, lab_io as io
from . import meter


def _lamps(blocks, sockets, step):
    """Require one driven, unobstructed terminal with no second active neighbor."""
    dx, _, dz = step
    outputs = []
    for x, y, z in sockets:
        light = (x + dx, y, z + dz)
        driver = (x - dx, y, z - dz)
        kind, attrs = anvil._parse(blocks.get(driver, "air"))
        require(
            kind == "repeater"
            and int(attrs.get("delay", "1")) == 1
            and attrs.get("facing", "north") == ("north" if dz else "east"),
            "asymmetric or missing one-tick output isolator",
        )
        require(
            (x, y, z) in blocks and light not in blocks and light not in outputs,
            "missing socket or occupied output",
        )
        for ax, ay, az in ((0, 1, 0), (0, -1, 0), (1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1)):
            neighbor = (light[0] + ax, y + ay, light[2] + az)
            if neighbor != (x, y, z):
                require(neighbor not in blocks, "lamp has an unintended neighbor")
        outputs.append(light)
    require(len(outputs) == v.WIDTH, "incomplete lamp load")
    return outputs


def _render_table(blocks):
    static = {}
    devices = []
    for p, raw in blocks.items():
        kind, props = anvil._parse(raw)
        if kind == "repeater":
            pair = tuple(
                meter.normal(
                    anvil._state(
                        kind,
                        dict(
                            props, powered=str(bool(i & 1)).lower(), locked=str(bool(i & 2)).lower()
                        ),
                    )
                )
                for i in range(4)
            )
        elif kind in {
            "lever",
            "comparator",
            "redstone_torch",
            "redstone_wall_torch",
            "redstone_lamp",
        }:
            field = "powered" if kind in {"lever", "comparator"} else "lit"
            pair = tuple(
                meter.normal(anvil._state(kind, dict(props, **{field: bit})))
                for bit in ("false", "true")
            )
        else:
            require(
                kind not in {"redstone_wire", "observer", "copper_bulb", "powered_rail"},
                "unexpected active material on memory board",
            )
            static[p] = meter.normal(raw)
            continue
        devices.append((p, pair))
    return static, devices


def _sample(e, cell):
    p = cell.retained
    while e.eq[p][0] == "max" and len(e.eq[p][1]) == 1:
        (p,) = e.eq[p][1]
    require(
        p in cell.loop and e.eq[p][0] == "compare" and len(e.eq[p][1]) == 1,
        "no real, unrecovered voltage state at the feedback edge",
    )
    return p


class Board:
    width = v.WIDTH
    depth = v.DEPTH

    def __init__(self, side):
        require(side in ("A", "B"), "unknown byte-array technology")
        self.side = side
        self.lock_drivers = {}
        self.electrodes = {}
        self.q = {}
        self.arm = []
        if side == "A":
            self._binary()
        else:
            self._voltage()
        self.blocks.update(dict.fromkeys(self.outputs, "redstone_lamp"))
        self.static, self.devices = _render_table(self.blocks)
        self.comparators, self.locks = cold._pins(self)
        require(
            len(set(self.probes)) == len(self.probes) == v.WIDTH * v.DEPTH
            and set(self.probes) <= set(self.comparators + self.locks),
            "timed probes must be unique and pre-bound to the full cold observation",
        )
        require(
            len(self.inputs) == v.PINS
            and len(set(self.inputs)) == v.PINS
            and set(self.inputs).isdisjoint(self.outputs),
            "wrong matched port count",
        )
        require(self.delay_rt * 2 + 4 <= v.HALF_GT, "insufficient registered half-cycle")
        self.details = dict(
            technology=side,
            width=v.WIDTH,
            depth=v.DEPTH,
            groups=v.GROUPS,
            delay_rt=self.delay_rt,
            core_sha256=self.core_hash,
            load="strong terminal plus adjacent lamp",
            initial_q="zero",
            physical_q=len(self.q),
            electrodes=len(self.electrodes),
        )
        self.fixture = Fixture(
            self.blocks,
            self.inputs,
            self.outputs,
            [],
            v.HALF_GT,
            self.details,
            group=1,
            late=sorted(self.arm),
        )

    def _binary(self):
        self.master = m = near_bank.make(
            range(v.DEPTH), v.WIDTH, v.GROUPS, south_read=True, south_data=True
        )
        self.extractor, electrical = near_bank_lvs._probe(m)
        e = self.extractor
        self.physical = electrical
        interface = banked_binary.port_map(m, e)
        self.inputs = list(interface.inputs)
        self.sockets = list(m.outputs.values())
        self.blocks = e.b.copy()
        self.core_hash = io.sha([[*p, b] for p, b in sorted(self.blocks.items())])
        self.outputs = _lamps(self.blocks, self.sockets, (0, 0, 1))
        self.drivers = list(interface.outputs)
        require(
            self.drivers == [(x, y, z - 1) for x, y, z in self.sockets],
            "foreign conductive return driver",
        )
        self.probes = list(interface.q)
        self.q = {divmod(i, v.WIDTH): p for i, p in enumerate(self.probes)}
        self.lock_drivers = dict(e.locks)
        require(
            set(self.q.values()) == self.lock_drivers.keys(),
            "missing native return lock or unobserved additional latch",
        )
        self.arm = list(self.probes)
        self.metrics = bank_guard.metrics(m, (e, electrical))
        r = self.metrics
        self.delay_rt = max(r["write_rt"] + r["read_rt"] + 6, r["address_read_rt"], r["setup_rt"])

    def _voltage(self):
        self.raw = b = banked_voltage.build(v.WIDTH, aligned=True)
        self.channels = check.extract(b)
        self.metrics = check.characterize(b, self.channels)
        self.clocked = c = strobe.attach(b)
        self.control = strobe.validate(c, self.channels)
        self.blocks = c.blocks.copy()
        self.inputs = list(c.inputs)
        self.sockets = list(c.outputs)
        self.outputs = _lamps(self.blocks, self.sockets, (-1, 0, 0))
        self.drivers = [(x + 1, y, z) for x, y, z in self.sockets]
        self.core_hash = io.sha([[*p, s] for p, s in sorted(self.blocks.items())])
        self.probes = []
        self.union = {}
        for j, e in enumerate(self.channels):
            for p, eq in e.eq.items():
                require(self.union.setdefault(p, eq) == eq, "mixed-strength contact disagreement")
            for key, p in e.taps.items():
                fields = key if isinstance(key, tuple) else (key,)
                self.electrodes[j, *fields] = p
            for i, p in enumerate(e.outputs):
                self.electrodes[j, "output", i] = p
            for r, cell in enumerate(e.cells):
                sample = self.q[r, j] = _sample(e, cell)
                measured = sorted(p for p in cell.loop if e.eq[p][0] in {"compare", "subtract"})
                require(
                    len(measured) == 4 and cell.feedback in measured and sample in measured,
                    "not a four-comparator physical feedback ring",
                )
                self.probes.extend(measured)
                self.arm.append(cell.write)
        require(
            len(self.q) == len(set(self.q.values())) == v.DEPTH * v.LANES
            and len(self.electrodes) == len(set(self.electrodes.values())) == 784,
            "missing physical voltage electrode or associated ring",
        )
        self.delay_rt = max(e.settle_rt for e in self.channels) + 7

    @lru_cache(maxsize=2)
    def values(self, phase):
        """Re-derive all quiescent device values from the electrical cuts."""
        if self.side == "A":
            e = self.extractor
            inputs = {
                e.inputs[p]: int(bit) for p, bit in zip(self.inputs, phase.drive, strict=True)
            }
            saved = {e.qpins[p]: phase.words[r] >> j & 1 for (r, j), p in self.q.items()}
            raw = levels.settled(e, inputs, saved)
            levels.passive_levels(e, raw)
            values = {p: 15 * int(bit) for p, bit in raw.items()}
            require(
                all(values[p] for p in self.lock_drivers.values()), "write window did not close"
            )
        else:
            values = {}
            for p, dev in self.control.items():
                if p == self.inputs[-1]:
                    values[p] = 15 * int(phase.rising)
                elif dev.kind == "wire":
                    values[p] = max(values[q] for q in dev.rear)
                else:
                    values[p] = _number(dev.kind, [values[q] for q in dev.rear], -1)
            require(values[self.clocked.pulse] == 0, "one-shot still enabled")
            for j, e in enumerate(self.channels):
                pins = [
                    int(c)
                    for c in phase.drive[4 * j : 4 * j + 4] + phase.drive[v.WIDTH : v.WIDTH + 6]
                ]
                pins.extend((phase.mask >> (j // 2) & 1, 0))
                words = [word >> (4 * j) & 15 for word in phase.words]
                for p, level in e.levels(pins, words).items():
                    require(
                        values.setdefault(p, level) == level, "shared control changed between lanes"
                    )
                for r, cell in enumerate(e.cells):
                    require(
                        all(values[p] == words[r] for p in cell.loop),
                        "Q is not circulating at the actual written strength",
                    )
        for p, q, bit in zip(self.outputs, self.drivers, phase.lamps, strict=True):
            require(values[q] == 15 * int(bit), "read wire differs from the addressed word")
            values[p] = values[q]
        return values

    def image(self, phase):
        values = self.values(phase)
        states = self.static.copy()
        for p, variants in self.devices:
            flag = int(bool(values[p]))
            if p in self.lock_drivers:
                flag += 2 * int(bool(values[self.lock_drivers[p]]))
            states[p] = variants[flag]
        return states, {p: values[p] for p in self.comparators}

    def timed_probes(self, phases):
        if self.side == "A":
            return [phase.q.translate(str.maketrans("1", "f")) for phase in phases]
        # The three unary comparators and the feedback subtractor each
        # carry the retained level after the clock pulse closes.
        return [
            "".join(
                format(phase.words[r] >> (4 * j) & 15, "x") * 4
                for j in range(v.LANES)
                for r in range(v.DEPTH)
            )
            for phase in phases
        ]


def _binary_miter(board):
    """Asynchronous old-word read and rising-edge byte update over 256 free Q."""
    e = board.extractor
    graph = board.physical.graph
    g = rtl.Graph()
    g.clock = e.clock
    terminals = [e.inputs[p] for p in board.inputs]
    require(
        terminals[-1] == g.clock and set(terminals[:-1]) == set(graph["inputs"]),
        "source clock or data contact binding changed",
    )
    g.inputs = {name: g.make("IN", name) for name in terminals[:-1]}
    state = [e.qpins[p] for p in board.probes]
    g.state_bits = {name: g.make("IN", name) for name in state}
    require(len(g.state_bits) == v.WIDTH * v.DEPTH, "shared logical storage bit")
    g.initial_state = {}
    op = logic.Logic(g, "ripple")
    data = list(g.inputs.values())
    wa, ra, mask = data[v.WIDTH : v.WIDTH + 3], data[v.WIDTH + 3 : v.WIDTH + 6], data[-v.GROUPS :]

    def match(address, r):
        return g.make("AND", *(q if (r >> i) & 1 else -q for i, q in enumerate(address)))

    terms = [[] for _ in range(v.WIDTH)]
    nxt = {}
    enable = {}
    for i, k in enumerate(state):
        row, bit = divmod(i, v.WIDTH)
        stored = g.state_bits[k]
        active = g.make("AND", match(wa, row), mask[bit // 8])
        nxt[k] = op.choose(active, (data[bit],), (stored,))[0]
        terms[bit].append(g.make("AND", match(ra, row), stored))
        enable[f"aperture{i}"] = active
    g.next_bits = nxt
    g.outputs = {k: g.make("OR", *terms[j]) for j, k in enumerate(board.master.outputs)}
    require(
        g.outputs.keys() == graph["outputs"].keys() and not g.outputs.keys() & enable.keys(),
        "unmatched read output",
    )
    g.outputs.update(enable)
    physical = dict(
        graph,
        outputs={
            **graph["outputs"],
            **{f"aperture{i}": graph["write_enable"][k] for i, k in enumerate(state)},
        },
    )
    return cluster_logic._reference(g), physical


def prove_binary(board, folder, *, replay):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    reference, physical = _binary_miter(board)
    io.freeze(folder / "reference.json", asdict(reference), replay)
    io.freeze(folder / "physical.json", physical, replay)
    if not replay:
        report = redproof.prove(reference, physical, folder, timeout_ms=180_000, lemmas=True)
        require(report["status"] == "PROVED", "independent two-address byte miter failed")
    solved = redproof.replay(reference, physical, folder, timeout_ms=180_000)
    expected = 2 * v.WIDTH * v.DEPTH + v.WIDTH
    require(
        solved["status"] == "PROVED"
        and solved["checked_bits"] == expected
        and solved["state_bits"] == v.DEPTH * v.WIDTH
        and solved["data_bits"] == v.PINS - 1
        and not solved["undef_sources"],
        "incomplete open-state byte proof",
    )
    result = dict(
        status="PROVED",
        checked_bits=expected,
        core_sha256=board.core_hash,
        metrics=board.metrics,
        miter_sha256=solved["miter_sha256"],
        hashes={
            p: digest(folder / p)
            for p in ("reference.json", "physical.json", "redproof.json", "redproof.trace")
        },
    )
    return io.freeze(folder / "summary.json", result, replay)


def identity(board):
    return dict(
        **io.identity(board.fixture),
        slots=sorted(board.q.items()),
        electrodes=sorted(board.electrodes.items()),
        sockets=board.sockets,
        outputs=board.outputs,
        inputs=board.inputs,
        late=board.fixture.late,
        probes=board.probes,
    )


def verify_images(board, phases):
    """Check the complete physical image and independent payloads on both interfaces."""
    for phase, wanted in zip(phases, board.timed_probes(phases), strict=True):
        states, observed = board.image(phase)
        require(
            states.keys() == board.blocks.keys() and set(observed) == set(board.comparators),
            "partial sampled board",
        )
        for p, value in zip(board.probes, wanted, strict=True):
            if p in observed:
                actual = observed[p]
            else:
                actual = 15 * int(anvil._parse(states[p])[1]["powered"] == "true")
            require(actual == int(value, 16), "wrong physical probe order or amplitude")
    return len(phases)
