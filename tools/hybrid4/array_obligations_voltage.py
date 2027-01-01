"""Open-state, per-slice voltage proof through the measured physical read tree.

Unlike an isolated conversion proof, no free grant or ADC input substitutes
for the row decoder, the drive side of a mask or any part of the collector.
Each slice is traced from the full material, including both wings when present.
"""

from __future__ import annotations

from dataclasses import dataclass
from graphlib import TopologicalSorter
from types import SimpleNamespace

from rededa import logic
from rededa.pnr import signal_strength as ss
from tools.weave3_micro.meter import require

from . import banked_voltage_check, banked_voltage_clock, byte_rf_lvs, byte_rf_observe_board
from .array_obligations_core import Cubes, Witness, clock_witness, collector, selector, window_witness
from .mem_proof import _join, _mask, _match
from .proof import _blast, _positive


@dataclass
class Lane:
    index: int
    codes: tuple
    pins: tuple
    cells: tuple
    outlets: tuple
    eq: dict
    order: tuple
    probes: dict
    samples: tuple


def _slice(b, e, j, mirrored):
    if mirrored:
        codes = tuple(e.spec.write_codes)
        pins = (*e.data[4*j:4*j+4], *e.wa, *e.ra, e.we, e.clock)
        outlets = tuple(e.outputs[4*j:4*j+4])
        cells = tuple(e.cells[r, j] for r in range(b.depth))
        probes = {(role, r): e.taps[j, role, r] for r in range(b.depth) for role in ("read", "word")}
        probes["bus"] = e.junctions[j]
        probes["packed"] = e.source[j]
        for k in range(4):
            probes["weight", "d", k] = e.taps["weight", "d", 4 * j + k]
        for weight in (8, 4, 2):
            for role in ("threshold", "correction", "residual"):
                probes[role, weight] = e.taps[j, role, weight]
    else:
        codes = tuple(range(b.depth))
        pins, outlets, cells = e.inputs, e.outputs, tuple(e.cells)
        probes = dict(e.taps)
        probes["packed"] = b.raw.probes["packed", "d", j]

    cone = set()
    for q in outlets:
        visited, roots = byte_rf_lvs._back(e.eq, q, {probes["bus"]})
        require(roots == {probes["bus"]} and not (set(pins) | set(e.cuts)).intersection(visited),
                "a nonlocal source enters the ADC")
        cone.update(byte_rf_lvs._back(e.eq, q, set())[0])
    eq = {p: e.eq[p] for p in sorted(cone)}
    require({p for p, v in eq.items() if v[0] == "lever"} == set(pins)
            and set(probes.values()) <= cone
            and {p for p in eq if p in e.cuts} == {c.feedback for c in cells},
            "a slice contains a foreign source, state or diagnostic tap")
    deps = {p: v[1] for p, v in eq.items()}
    samples = []
    for r, cell in enumerate(cells):
        require(cell.loop <= cone and deps[cell.feedback][0] == cell.retained,
                "wrong feedback edge")
        deps[cell.feedback] = deps[cell.feedback][1:]
        node = cell.retained
        while eq[node][0] == "max" and len(eq[node][1]) == 1:
            node, = eq[node][1]
        require(node in cell.loop and eq[node][0] == "compare" and b.q[r, j] == node,
                "timed Q does not read the actual retention loop")
        samples.append(node)
        byte_rf_lvs._assert_plateau(eq, eq[cell.write][1][0], {probes["packed"]})
    return Lane(j, codes, pins, cells, outlets, eq,
                tuple(TopologicalSorter(deps).static_order()), probes, tuple(samples))


def extract(board, core):
    mirrored = hasattr(board, "bank")
    if mirrored:
        byte_rf_observe_board.contract(board.spec)
        b = board.bank
        bank = byte_rf_lvs.Bank(SimpleNamespace(
            spec=board.spec, inputs=b.inputs, outputs=b.outputs, probes=b.taps, blocks=b.b,
        ))
        channels = [bank]
        electrodes = byte_rf_observe_board._electrodes(bank)
    else:
        require(board.depth == 8 and board.width == 32, "unqualified byte geometry")
        channels = banked_voltage_check.extract(board.raw)
        electrodes = {}
        for j, channel in enumerate(channels):
            for key, q in channel.taps.items():
                tag = key if isinstance(key, tuple) else (key,)
                electrodes[j, *tag] = q
            for k, q in enumerate(channel.outputs):
                electrodes[j, "output", k] = q
    installed = board.clocked
    require(installed.blocks == core and list(installed.inputs) == list(board.inputs)
            and list(installed.outputs) == list(board.sockets),
            "the installed core differs from the clocked fixture")
    control = banked_voltage_clock.validate(installed, channels)
    layout = ss._Layout([(*p, raw) for p, raw in sorted(core.items())])
    clock, description = clock_witness(
        {p: layout.equation(p) for p in sorted(control)}, {installed.pulse}, board.inputs[-1],
    )
    lanes, claims, samples, rings = [], set(), set(), set()
    n = (board.depth - 1).bit_length()
    for j in range(board.width // 4):
        e = channels[0 if mirrored else j]
        lane = _slice(board, e, j, mirrored)
        require(lane.pins == (*board.inputs[4*j:4*j+4],
                              *board.inputs[board.width:board.width+2*n],
                              board.inputs[board.width+2*n+(0 if mirrored else j//2)],
                              installed.pulse) and lane.outlets == tuple(board.sockets[4*j:4*j+4]),
                "mismatched data, address, write group or output order")
        for cell in lane.cells:
            require(rings.isdisjoint(cell.loop), "two retained cuts share a physical path")
            rings.update(cell.loop)
            samples.update(p for p in cell.loop if e.eq[p][0] in {"compare", "subtract"})
        claims.update(lane.eq)
        lanes.append(lane)
    timed = []
    ordered = sorted((r, lane.index, cell) for lane in lanes for r, cell in enumerate(lane.cells))
    if not mirrored:
        ordered.sort(key=lambda row: (row[1], row[0]))
    for _, j, cell in ordered:
        timed.extend(sorted(p for p in cell.loop if lanes[j].eq[p][0] in {"compare", "subtract"}))
    require(board.electrodes == electrodes and timed == list(board.probes)
            and set(board.probes) == samples and len(board.probes) == len(samples) == board.depth * board.width
            and len(board.q) * 4 == len(samples)
            and claims == set().union(*(e.eq.keys() for e in channels)),
            "unproved or misidentified retained electrode or lane")
    return lanes, clock, description


def _lower(witness, lane, pulse, fault):
    g = witness.net
    math = logic.Logic(g, "ripple")
    cut = {c.feedback: r for r, c in enumerate(lane.cells)}
    state = list(witness.phy["state"].values())
    by_pin = dict(zip(lane.pins, witness.phy["inputs"].values(), strict=True))
    by_pin[lane.pins[-1]] = pulse
    values = {q: (value,) * 4 for q, value in by_pin.items()}
    altered = None
    for p in lane.order:
        if p in values:
            continue
        op, parents, arg, _ = lane.eq[p]
        if p in cut:
            k = 4 * cut[p]
            inputs = [tuple(state[k:k+4]), values[parents[1]]]
        else:
            inputs = [values[q] for q in parents]
        if fault and p == lane.probes["read", 0]:
            # Only this physical subtractor's side pin is damaged. A zero
            # rear level hides weakening its disabled mask from 15 to 14.
            require(op == "subtract" and len(inputs) == 2, "missing injected read electrode")
            gate = inputs[1]
            altered = (g.make("AND", gate[0], g.make("OR", *inputs[0])), *gate[1:])
            inputs[1] = altered
            witness.fault = dict(kind="weaken_unselected_at_zero", receiver=p, site=parents[1],
                                 rear=parents[0])
        values[p] = _blast(g, math, op, inputs, arg)
    return values, altered


class Wiring:
    """Prove actual serial transport from each real conversion or branching point."""

    def __init__(self, proof, lane, levels):
        self.eq, self.levels, self.proof = lane.eq, levels, proof
        self.marked = {}

    def check(self, point, word, role):
        if point in self.marked:
            require(self.marked[point] == word, "different semantic values share the same wire")
        else:
            self.marked[point] = word
            self.proof.tap(role, point, word, self.levels[point])

    def line(self, start, end, word, role, *, asserted=None):
        path = []
        p = end
        while p != start:
            op, drivers, arg, _ = self.eq[p]
            permitted = op == "max" or (op == "compare" and arg < 0)
            if asserted is not None:
                permitted |= op in ("torch", "repeater")
            require(permitted and len(drivers) == 1 and p not in path,
                    "nonlinear, crossed or missing conversion wire")
            path.append(p)
            p, = drivers
        for p in reversed(path):
            op = self.eq[p][0]
            if op in ("torch", "repeater"):
                if op == "torch":
                    asserted = -asserted
                word = (asserted,) * 4
            self.check(p, word, role)
        return word

    def fixed(self, p, level):
        op, drivers, strength, _ = self.eq[p]
        require(op == "constant" and not drivers and strength == level, "changed physical reference")
        self.check(p, tuple(logic.const(level, 4)), "reference")

    def sub(self, p):
        op, drivers, override, _ = self.eq[p]
        require(op == "subtract" and len(drivers) == 2 and override < 0,
                "missing physical two-input subtractor")
        return drivers


def _dac(wires, lane, payload):
    points = lane.probes
    packed = points["packed"]
    wires.check(packed, payload, "packed")
    p = packed
    while wires.eq[p][0] in ("max", "compare") and len(wires.eq[p][1]) == 1:
        q, = wires.eq[p][1]
        wires.check(q, payload, "dac_transfer")
        p = q
    for k in (3, 2, 1, 0):
        rear, side = wires.sub(p)
        require(side == points["weight", "d", k], "DAC mask is not attached to its summing stage")
        fixed, drive = wires.sub(side)
        wires.fixed(fixed, 1 << k)
        wires.line(lane.pins[k], drive, (payload[k],) * 4, "input", asserted=payload[k])
        mask = tuple(-payload[k] if i == k else -1 for i in range(4))
        wires.check(side, mask, "disabled_weight")
        wires.check(p, tuple(v if i <= k else 1 for i, v in enumerate(payload)), "dac_partial")
        p = rear
    wires.fixed(p, 15)


def _adc(wires, lane, bus):
    points = lane.probes
    prior_point, previous = points["bus"], bus
    for i in (3, 2, 1):
        k = 1 << i
        probe, restored, residue = (points[tag, k] for tag in ("threshold", "correction", "residual"))
        trigger = _positive(wires.proof.ref, logic.const(k, 4), previous)
        correction = tuple(bus[i] if i == j else -1 for j in range(4))
        remainder = bus[:i] + (-1,) * (4 - i)
        const, sense = wires.sub(probe)
        wires.fixed(const, k)
        wires.line(prior_point, sense, previous, "adc_sense")
        wires.check(probe, trigger, "adc_threshold")
        const, inhibit = wires.sub(restored)
        wires.fixed(const, k)
        word = wires.line(probe, inhibit, trigger, "adc_restore", asserted=-bus[i])
        require(word == (-bus[i],) * 4, "no binary threshold restoration before correction")
        wires.check(restored, correction, "adc_correction")
        rear, side = wires.sub(residue)
        wires.line(prior_point, rear, previous, "adc_main")
        wires.line(restored, side, correction, "adc_weight")
        wires.check(residue, remainder, "adc_residue")
        prior_point, previous = residue, remainder
    for i, outlet in enumerate(lane.outlets):
        p = points["correction", 1 << i] if i else prior_point
        strength = tuple(bus[i] if i == j else -1 for j in range(4))
        word = wires.line(p, outlet, strength, "restored_output", asserted=bus[i])
        require(word == (bus[i],) * 4, "inverted or unbuffered ADC bit")


def build(lane, *, fault=False):
    """One real nibble with every contributing state and control left free."""
    rows = len(lane.codes)
    n = (len(lane.pins) - 6) // 2
    state = [f"q{k}" for k in range(rows * 4)]
    names = [f"i{k}" for k in range(len(lane.pins))]
    proof = Witness(names, state)
    ref = proof.ref
    math = logic.Logic(ref, "ripple")
    old = tuple(ref.state_bits.values())
    pins = dict(zip(lane.pins, ref.inputs.values(), strict=True))
    payload = tuple(pins[p] for p in lane.pins[:4])
    wa, ra = lane.pins[4:4+n], lane.pins[4+n:-2]
    we, pulse = lane.pins[-2:]
    now, corrupt = _lower(proof, lane, proof.phy["inputs"][names[-1]], fault)
    prior, _ = _lower(proof, lane, -1, fault)
    wires = Wiring(proof, lane, now)
    cubes = Cubes(proof, lane.eq, pins, now)
    _dac(wires, lane, payload)
    selected, leaves = {}, {}
    before = []
    positions = []
    for r, code in enumerate(lane.codes):
        cell = lane.cells[r]
        data, wg = wires.sub(cell.write)
        retained, fg = wires.sub(cell.feedback)
        word = lane.probes["word", r]
        gate = lane.probes["read", r]
        read_pin, rg = wires.sub(gate)
        require(read_pin in cell.loop and retained == cell.retained,
                "the read or retention cut has been displaced")
        writing = {**selector(wa, code), we: True, pulse: True}
        cubes.bind(wg, writing, False, "write_decode")
        cubes.bind(fg, writing, True, "feedback_decode")
        cubes.bind(word, writing, True, "word_decode")
        cubes.bind(rg, selector(ra, code), False, "read_decode")
        wires.line(lane.probes["packed"], data, payload, "data_distribution")
        read = _match(ref, [pins[p] for p in ra], code)
        write = ref.make("AND", pins[we], pins[pulse], _match(ref, [pins[p] for p in wa], code))
        previous = old[4*r:4*r+4]
        after = tuple(math.choose(write, payload, previous))
        held = _mask(ref, previous, -write)
        selected[r] = _mask(ref, after, read)
        leaves[gate] = r
        before.append(_mask(ref, previous, read))
        for tag, p, expected in (
            ("data_in", data, payload), ("write_gate", wg, (-write,) * 4),
            ("feedback_gate", fg, (write,) * 4), ("word", word, (write,) * 4),
            ("write", cell.write, _mask(ref, payload, write)),
            ("feedback", cell.feedback, held), ("junction", cell.junction, after),
            ("retained", cell.retained, after), ("read", gate, selected[r]),
        ):
            proof.tap(tag, p, expected, now[p])
        proof.tap("read_gate", rg, (-read,) * 4, corrupt if fault and r == 0 else now[rg])
        proof.tap("previous_read", gate, before[-1], prior[gate])
        for p in sorted(cell.loop):
            if p != cell.feedback:
                proof.tap("ring", p, after, now[p])
        for k, identifier in enumerate(state[4*r:4*r+4]):
            ref.next_bits[identifier] = after[k]
            proof.phy["next"][identifier] = now[lane.samples[r]][k]
        positions.append((code, lane.samples[r], cell.junction, cell.write, cell.feedback,
                          gate, sorted(cell.loop)))
    merges = collector(proof, lane.eq, now, lane.probes["bus"], leaves, selected, binary=False)
    read_word = _join(ref, selected.values())
    prior_word = _join(ref, before)
    _adc(wires, lane, read_word)
    for i, p in enumerate(lane.outlets):
        proof.tap("before", p, (prior_word[i],) * 4, prior[p], public=True)
        proof.tap("after", p, (read_word[i],) * 4, now[p], public=True)
    require(not (lane.eq.keys() - proof.sites - set(lane.pins)),
            "unproved analog element, storage contact or control arm")
    return proof, dict(lane=lane.index, cells=positions, merges=merges, pins=lane.pins)


def windows(board, lanes, leading):
    n = (board.depth - 1).bit_length()
    controls = tuple(board.inputs[board.width:board.width+n]) + tuple(board.inputs[board.width+2*n:-1])
    pulse = board.clocked.pulse
    eq, targets, times = {}, [], set()
    for lane in lanes:
        channel = board.channels[lane.index]
        a, b, c = [leading + t for t in (channel.open_rt, channel.inhibit_rt, channel.close_rt)]
        require(a + 1 == b == c - 1, "unsafe capture and retention overlap")
        times.add((a, b, c))
        for p, item in lane.eq.items():
            require(eq.setdefault(p, item) == item, "inconsistent shared control equation")
        for r, cell in enumerate(lane.cells):
            condition = selector(lane.pins[4:4+n], lane.codes[r])
            condition[lane.pins[-2]] = True
            write = eq[cell.write][1][1]
            feedback = eq[cell.feedback][1][1]
            targets.extend(((write, "write_gate", condition, False, (a, c)),
                            (feedback, "feedback_gate", condition, True, (b,))))
    require(len(times) == 1, "inter-slice write skew")
    return window_witness(eq, pulse, controls, leading, targets)
