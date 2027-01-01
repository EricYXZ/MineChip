"""Prove every actually installed W3 mask, D pin, read tap and partial bus."""

from __future__ import annotations

from rededa.pnr import near_bank_lvs
from rededa.verify import lvs
from tools.weave3_micro.meter import require

from . import async_decode
from .array_obligations_core import Cubes, Witness, clock_witness, collector, selector, window_witness
from .mem_proof import _match
from .short_bank_proof import _arm


def _logic(g, op, incoming):
    require(incoming and op in ("repeater", "torch"), "unexpected nonbinary receiver")
    value = incoming[0] if len(incoming) == 1 else g.make("OR", *incoming)
    return -value if op == "torch" else value


def _choice(g, grant, new, old):
    return g.make("OR", g.make("AND", grant, new), g.make("AND", -grant, old))


def extract(board, core):
    """Trace the actual retimed master. No stored activity, graph or Q values enter the proof."""
    view = async_decode.inspect(board.master)
    e, spec = view.e, view.master.spec
    require(e.b == core and view.inputs == tuple(board.inputs) and view.outputs == tuple(board.drivers)
            and view.q == tuple(board.probes) and set(view.q) == e.locks.keys()
            and len(view.q) == len(set(e.locks.values())) == board.depth * board.width
            and len(spec.rows) == board.depth and spec.width == board.width
            and board.q == {divmod(i, board.width): p for i, p in enumerate(view.q)},
            "released binary material or pin association differs from LVS")
    wave = near_bank_lvs._Clock(e)
    require(len(wave.pulses) == 1 and set(wave.edges) == {r["open_rt"] for r in e.reg.values()}
            and len(set(wave.edges)) == 1 and all(r["close_rt"] - r["open_rt"] == 4
                                                 for r in e.reg.values()),
            "skew or incorrect aperture on the write contacts")
    pulse, = wave.pulses
    eq = {p: ("torch" if e.kind(p) in lvs.TORCH else e.kind(p),
              tuple(e.inputs_by_device[p]), -1, e.delay.get(p, 0)) for p in e.order}
    timing = {p: eq[p] for p in sorted({*wave.raw, pulse})}
    clock, description = clock_witness(timing, {pulse}, view.inputs[-1])
    return view, eq, set(wave.raw), pulse, clock, description


def build(view, eq, raw, pulse, *, fault=False):
    """Use one free active/idle strobe at the proved pulse cut, never assumed open."""
    e, spec = view.e, view.master.spec
    n, width, rows = spec.addr_bits, spec.width, spec.rows
    bits = len(view.q)
    pins = tuple(view.inputs[:-1]) + (pulse,)
    ports = [f"pin{i}" for i in range(len(pins))]
    state = [f"q{i}" for i in range(bits)]
    witness = Witness(ports, state)
    ref, net = witness.ref, witness.net
    refpins = dict(zip(pins, ref.inputs.values(), strict=True))
    actual = dict(zip(pins, witness.phy["inputs"].values(), strict=True))
    actual.update(zip(view.q, witness.phy["state"].values(), strict=True))
    for p in e.order:
        if p in raw or p in actual:
            continue
        op, parents, _, _ = eq[p]
        actual[p] = _logic(net, op, [actual[q] for q in parents])
    data, wa, ra = pins[:width], pins[width:width+n], pins[width+n:width+2*n]
    enable = pins[width+2*n:-1]
    require(len(enable) == spec.groups and width % len(enable) == 0
            and view.address == ra and set(view.q).isdisjoint(pins) and len(set(pins)) == len(pins),
            "wrong write groups or physical read address order")
    cubes = Cubes(witness, eq, refpins, actual)
    selected = [{} for _ in data]
    current = [[] for _ in data]
    leaves = [{} for _ in data]
    post = dict(actual)
    positions = []
    for index, q in enumerate(view.q):
        row, j = divmod(index, width)
        point = e.reg[e.qpins[q]]
        d, lock = point["d"], point["lock"]
        require(e.kind(q) == "repeater" and e.delay[q] == 1 and e.pin(q) == (d,)
                and e.locks[q] == lock and point["source"] == pulse,
                "incomplete physical write cut")
        suppress, gate = _arm(e, q)
        complement, = (p for p in e.pin(gate) if p != suppress)
        en = enable[j // (width // len(enable))]
        code = rows[row]
        cubes.bind(d, {data[j]: True}, True, "data_distribution")
        cubes.bind(suppress, selector(ra, code), False, "read_decode")
        cubes.bind(lock, {**selector(wa, code), en: True, pulse: True}, False, "write_decode")
        old = ref.state_bits[state[index]]
        read = _match(ref, [refpins[p] for p in ra], code)
        write = ref.make("AND", _match(ref, [refpins[p] for p in wa], code),
                         refpins[en], refpins[pulse])
        payload = refpins[data[j]]
        nxt = _choice(ref, write, payload, old)
        ref.next_bits[state[index]] = nxt
        d_pin = actual[d]
        if fault and index == 0:
            # A fault on the single D receiver, conditional on the real
            # physical lock. It cannot affect the next bit or public bus.
            d_pin = _choice(net, actual[lock], -d_pin, d_pin)
            witness.fault = dict(kind="invert_while_locked", receiver=q, site=d, guard=lock)
        post[q] = _choice(net, actual[lock], actual[q], d_pin)
        witness.phy["next"][state[index]] = post[q]
        selected[j][row] = (ref.make("AND", old, read),)
        current[j].append(ref.make("AND", nxt, read))
        leaves[j][gate] = row
        witness.tap("physical_q", q, old, actual[q])
        witness.tap("write_data", d, payload, d_pin)
        witness.tap("inhibit", lock, -write, actual[lock])
        witness.tap("q_complement", complement, -old, actual[complement])
        witness.tap("suppress", suppress, -read, actual[suppress])
        witness.tap("sense", gate, selected[j][row][0], actual[gate])
        positions.append((code, j, q, d, lock, suppress, gate))

    # One further independent evaluation of the actual combinational
    # receiver path after the state update, including write/read aliases.
    for p in view.order:
        if p in view.q or p in view.address:
            continue
        op, drivers, _, _ = eq[p]
        post[p] = _logic(net, op, [post[q] for q in drivers])
    joins = []
    for j, outlet in enumerate(view.outputs):
        joins.extend(collector(witness, eq, actual, outlet, leaves[j], selected[j], binary=True))
        prior = ref.make("OR", *(word[0] for word in selected[j].values()))
        witness.tap("before", outlet, prior, actual[outlet], public=True)
        witness.tap("after", outlet, ref.make("OR", *current[j]), post[outlet], public=True)
    require(not (actual.keys() - witness.sites - set(pins)),
            "unproved active device in binary array")
    return witness, dict(cells=positions, merges=joins)


def windows(view, eq, pulse, leading):
    spec = view.master.spec
    n = spec.addr_bits
    wa = view.inputs[spec.width:spec.width+n]
    enables = view.inputs[spec.width+2*n:-1]
    targets = []
    for i, q in enumerate(view.q):
        r, j = divmod(i, spec.width)
        reg = view.e.reg[view.e.qpins[q]]
        controls = selector(wa, spec.rows[r])
        controls[enables[j // (spec.width // spec.groups)]] = True
        targets.append((reg["lock"], "inhibit", controls, False, (reg["open_rt"],)))
    return window_witness(eq, pulse, (*wa, *enables), leading, targets)
