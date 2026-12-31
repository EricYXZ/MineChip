"""One real 4-bit feedback ring with two simultaneous, independently masked reads.

These are local decoded grants, not two whole address decoders. In particular
the read ports stay live during WE. This is not the M2 write-data bypass.
Two complete 0..15 read observations are required without any second Q.
"""

from __future__ import annotations

from dataclasses import asdict
from graphlib import TopologicalSorter
from itertools import product
from pathlib import Path

from rededa import logic, redproof, rtl
from rededa.pnr import signal_strength as ss
from rededa.synth import cluster_logic
from rededa.verify.hex import _number
from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import digest, require

from . import lab_io as io, mem_extract, retained_edge, retained_ring
from .bridge import Bridge
from .geometry import BASE, E, N, S, W
from .mem_proof import _mask
from .proof import _entry, _blast, _tap_ports


def build():
    station = retained_edge.station()
    t = Bridge(4, variant=5)
    t.stage = "storage"
    for (x, y, z), raw in station.blocks.items():
        t.put(x, z, raw, y - BASE)
    t.dx = 3
    t.pack(0, 0, "data")
    t.dx = 0
    t.stage = "write"
    for key, x, z, direction in (("clock", -10, 2, E), ("enable", -6, -2, S), ("match", -6, 6, N)):
        t.block(x, z, -6)
        t.pins[key] = t.put(x, z, "lever[face=ceiling,facing=north]", -7)
        t.rise(x, z, -6, 2)
        t.wire(x, z, direction, 4, -4, bit=True, end=False)
    t.stage = "sense"
    for i, (x, z) in enumerate(((4, -2), (5, -3))):
        t.block(x, z)
        t.pin(("inhibit", i), x, z)
    t.diode(4, -1, S, delay=1)
    t.diode(4, 0, E, sub=True)
    t.diode(4, -3, W, delay=1)
    t.diode(3, -3, N, sub=True)
    t.outputs = [t.block(5, 0), t.block(3, -4)]
    t.inputs = [t.pins["data", j] for j in range(4)] + [
        t.pins[k] for k in ("match", "enable", "clock", ("inhibit", 0), ("inhibit", 1))
    ]
    return t


class Cell:
    def __init__(self, t):
        self.b = t.blocks
        self.inputs = tuple(t.inputs)
        self.outputs = tuple(t.outputs)
        view = ss._Layout([(*p, s) for p, s in self.b.items()])
        require(
            len(set(self.inputs)) == len(self.inputs) == 9
            and view.controls == set(self.inputs)
            and len(set(self.outputs)) == len(self.outputs) == 2,
            "wrong dual read port count",
        )
        self.eq = {}
        pending = list(self.outputs)
        while pending:
            p = pending.pop()
            if p in self.eq:
                continue
            op, parents, arg, _ = self.eq[p] = view.equation(p)
            require(op not in {"compare", "subtract"} or arg < 0, "overridden comparator read")
            pending.extend(parents)
        for p in self.b.keys() - self.eq.keys():
            upper = ss._add(p, ss._UP)
            attached = upper in view.controls and ss._add(upper, view.at(upper)[1]) == p
            require(
                view.at(p)[0] in {"glass", "solid"}
                and upper in self.eq
                and (view.at(upper)[0] in ss._DIODES or attached),
                "orphan or unobservable interface",
            )
        self.deps = {p: w[1] for p, w in self.eq.items()}
        loops = list(mem_extract.components(self.deps))
        require(len(loops) == 1, "dual read changed physical state multiplicity")
        self.c = c = mem_extract.latch(self.eq, loops[0])
        require(
            sum(self.eq[p][0] in {"compare", "subtract"} for p in c.loop) == 4,
            "wrong native retention depth",
        )
        self.deps[c.feedback] = self.deps[c.feedback][1:]
        self.order = tuple(TopologicalSorter(self.deps).static_order())
        data, wgate = self.eq[c.write][1]
        fgate = self.eq[c.feedback][1][1]
        cut = {p: (k, self.deps[p], arg, d) for p, (k, _, arg, d) in self.eq.items()}
        low, high = mem_extract._phase_distance(cut, self.order, self.inputs[6])
        require(
            low[wgate] + 1 == low[fgate] == high[fgate] == high[wgate] - 1,
            "invalid one-shot aperture",
        )
        self.window = (low[wgate], low[fgate], high[wgate])
        self.taps = {
            "din": data,
            "feedback": c.feedback,
            "write": c.write,
            "q": c.junction,
            "retained": c.retained,
            "inhibit_write": wgate,
            "inhibit_feedback": fgate,
        }
        sources = set()
        for i, q in enumerate(self.outputs):
            inputs = self.eq[q][1]
            require(self.eq[q][0] == "max" and len(inputs) == 1, "incomplete read bus")
            sensor = inputs[0]
            op, parents, _, _ = self.eq[sensor]
            require(
                op == "subtract"
                and len(parents) == 2
                and parents[0] in c.loop
                and self.eq[parents[1]][0] == "repeater",
                "illegal read terminal",
            )
            sources.add(parents[0])
            self.taps["sense", i] = sensor
            self.taps["read", i] = q
            self.taps["inhibit_read", i] = parents[1]
        require(len(sources) == 2, "unverified shared connection to the stored value")
        self.digest = io.sha(
            [self.inputs, self.outputs, sorted(self.b.items()), sorted(self.eq.items())]
        )

    def levels(self, data, old, match, enable, clock, left, right):
        drive = [(data >> i) & 1 for i in range(4)] + [match, enable, clock, left, right]
        values = dict(zip(self.inputs, (15 * x for x in drive), strict=True))
        for p in self.order:
            if p in values:
                continue
            op, _, arg, _ = self.eq[p]
            rows = [values[q] for q in self.deps[p]]
            if p == self.c.feedback:
                rows.insert(0, old)
            values[p] = _number(op, rows, arg)
        after = data if match and enable and clock else old
        require(
            values[self.c.junction] == values[self.c.retained] == after
            and tuple(values[q] for q in self.outputs)
            == (0 if left else after, 0 if right else after),
            "state or concurrent read function changed",
        )
        return values

    def devices(self, values, *, reverse):
        mapping = {}
        for p in sorted(self.eq, reverse=reverse):
            op, src, _, delay = self.eq[p]
            k = {"lever": "source", "constant": "source", "max": "wire"}.get(op, op)
            side = k in ("compare", "subtract")
            mapping[p] = Device(
                k,
                src[:1] if side else src,
                src[1:] if side else (),
                max(1, delay),
                values[p],
                prioritize=retained_ring._priority(self.b, p),
            )
        return mapping


def miter(cell):
    names = tuple(f"p{i}" for i in range(9))
    q = tuple(f"q{i}" for i in range(4))
    ref = rtl.Graph()
    ref.clock = "settled_phase"
    ref.inputs = {k: ref.make("IN", k) for k in names}
    ref.state_bits = {k: ref.make("IN", k) for k in q}
    ref.initial_state = dict.fromkeys(q, 0)
    op = logic.Logic(ref, "ripple")
    pins = tuple(ref.inputs.values())
    old = tuple(ref.state_bits.values())
    selected = ref.make("AND", *pins[4:7])
    stored = op.choose(selected, pins[:4], old)
    ref.next_bits = dict(zip(q, stored, strict=True))
    expected = {
        "din": pins[:4],
        "write": _mask(ref, pins[:4], selected),
        "feedback": _mask(ref, old, -selected),
        "q": stored,
        "retained": stored,
        "inhibit_write": (-selected,) * 4,
        "inhibit_feedback": (selected,) * 4,
    }
    for i, mask in enumerate(pins[7:]):
        expected["inhibit_read", i] = (mask,) * 4
        expected["read", i] = expected["sense", i] = _mask(ref, stored, -mask)
        expected["before", i] = _mask(ref, old, -mask)
    ref.outputs = _tap_ports(expected)
    net = rtl.Graph()
    math = logic.Logic(net, "ripple")
    physical = _entry(net, "IN", names)
    initial = _entry(net, "STATE", q)

    def solve(before):
        values = {p: (x,) * 4 for p, x in zip(cell.inputs, physical.values(), strict=True)}
        if before:
            values[cell.inputs[6]] = (-1,) * 4
        for p in cell.order:
            if p in values:
                continue
            kind, _, arg, _ = cell.eq[p]
            rows = [values[q] for q in cell.deps[p]]
            if p == cell.c.feedback:
                rows.insert(0, tuple(initial.values()))
            values[p] = _blast(net, math, kind, rows, arg)
        return values

    after = solve(False)
    prior = solve(True)
    actual = {k: after[p] for k, p in cell.taps.items()}
    for i, p in enumerate(cell.outputs):
        actual["before", i] = prior[p]
    require(expected.keys() == actual.keys(), "missing local test boundary")
    live = dict(
        inputs=physical,
        state=initial,
        next=dict(zip(q, after[cell.c.retained], strict=True)),
        nodes=net.nodes,
        outputs=_tap_ports(actual),
        clock=ref.clock,
        initial_state=dict.fromkeys(q, 0),
    )
    return cluster_logic._reference(ref), live, 4 + 4 * len(expected)


def transitions(cell, reverse):
    """All old/new magnitudes, mask pairs, pulse enable and match, with both event orders."""
    counter = 0
    rejected = []
    first = None
    for data, old in product(range(16), repeat=2):
        for match, enable, left, right in product(range(2), repeat=4):
            before = cell.levels(data, old, match, enable, 0, left, right)
            candidate = cell.levels(data, old, match, enable, 1, left, right)
            target = data if match and enable else old
            expected = cell.levels(data, target, match, enable, 0, left, right)
            watched = {cell.c.junction, cell.c.retained, *cell.outputs}
            moves = {p: [] for p in watched}

            class Watch:
                pulse_nodes = frozenset()

                def changed_at(self, net, p, value):
                    if p in watched:
                        moves[p].append((net.now, value))

            devices = cell.devices(before, reverse=reverse)
            net = Network(devices, monitor=Watch(), trace_limit=2)
            source = cell.inputs[6]
            final = net.run([(1, source, 15), (9, source, 0)], 2 * (cell.window[-1] + 18))
            require(
                not final["pending"] and not final["warning_counts"], "unstable dual read fixture"
            )
            require(net.values == expected, "post-pulse word or control differs")
            for p in sorted(watched):
                transitions = [expected[p]] if before[p] != expected[p] else []
                require(candidate[p] == expected[p], "open and closed steady read mismatch")
                if [v for _, v in moves[p]] != transitions:
                    bad = dict(
                        input=[data, old, match, enable, left, right],
                        site=p,
                        expected=transitions,
                        actual=moves[p],
                    )
                    rejected.append(bad)
                    if first is None:
                        first = bad
            counter += 1
    return dict(
        reverse=reverse, cases=counter, first=first, invalid=len(rejected), failures=rejected
    )


def run(folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        board = build()
        e = Cell(board)
        gold, physical, bits = miter(e)
        io.freeze(
            folder / "contacts.json",
            dict(
                inputs=e.inputs,
                outputs=e.outputs,
                blocks=sorted(e.b.items()),
                equations=sorted(e.eq.items()),
                probes=sorted(e.taps.items(), key=lambda x: repr(x[0])),
            ),
            replay,
        )
        io.freeze(folder / "physical.json", physical, replay)
        io.freeze(folder / "reference.json", asdict(gold), replay)
        if not replay:
            check = redproof.prove(gold, physical, folder, timeout_ms=30_000, lemmas=True)
            require(check["status"] == "PROVED", "simultaneous dual read not proved")
        check = redproof.replay(gold, physical, folder, timeout_ms=30_000)
        require(
            check["status"] == "PROVED"
            and check["checked_bits"] == bits
            and check["state_bits"] == 4
            and check["data_bits"] == 9,
            "duplicate state or missing terminal",
        )
        sweeps = []
        for reverse in (False, True):
            row = transitions(e, reverse)
            io.freeze(folder / f"order-{int(reverse)}.json", row, replay)
            sweeps.append({k: v for k, v in row.items() if k != "failures"})
        summary = dict(
            format="minechip/single-copy-dual-sense-1",
            status="REJECT" if any(r["invalid"] for r in sweeps) else "SCREENED",
            admission="DEFER",
            scored=False,
            scope="single row, full-swing independent local grants",
            native_rings=1,
            free_state_bits=4,
            read_masks=2,
            write_masks=1,
            blocks=len(e.b),
            contacts_sha256=e.digest,
            checked_bits=bits,
            orders=sweeps,
            hashes={
                k: digest(folder / k)
                for k in (
                    "contacts.json",
                    "physical.json",
                    "reference.json",
                    "redproof.json",
                    "redproof.trace",
                    "order-0.json",
                    "order-1.json",
                )
            },
        )
        return io.freeze(folder / "result.json", summary, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failed.json", dict(reason=io.public(exc), hashes=io.hashes(folder)), False
            )
        raise
