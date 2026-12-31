"""Separately costed CAP receiver variant. Never used as a direct W3 control.

This is a different interface. An external controller settles the read bus,
opens CAP, holds the data, then closes CAP. Any upstream hazard is retained
in the direct report. No phase speed or real Java acceptance is inferred.
"""

from __future__ import annotations

from dataclasses import asdict
from graphlib import TopologicalSorter
from pathlib import Path

from rededa import logic, redproof, rtl
from rededa.pnr import signal_strength as ss
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import require

from . import byte_lab_vectors as v, lab_io as io
from .extract import _capture
from .geometry import REAR
from .proof import _entry


class Receiver:
    """A full word CAP pin and one genuine side-locked FF per terminal."""

    def __init__(self, board):
        self.board = board
        self.base = {p: s for p, s in board.blocks.items() if p not in board.outputs}
        self.added = {}
        self.origin = board.sockets[0]
        self.outputs = []
        self.late = []
        if board.side == "A":
            levels, ends, centers, d, root = (
                range(1),
                tuple(range(0, 128, 4)),
                tuple(range(2, 123, 8)),
                1,
                62,
            )
            source = tuple(self.point(u, 0, 0) for u in ends)
        else:
            levels, ends, centers, d, root = range(0, 32, 4), (-4, 0, 4, 8), (-2, 6), 9, 2
            source = tuple(self.point(u, h, 0) for h in levels for u in (0, 2, 4, 6))
            for h in levels:
                for path in (
                    ((0, 0), (0, 2), (-4, 2), (-4, 8)),
                    ((2, 0), (2, 4), (0, 4), (0, 8)),
                    ((4, 0), (4, 8)),
                    ((6, 0), (6, 2), (8, 2), (8, 8)),
                ):
                    for a, b in zip(path, path[1:]):
                        self.line(a, b, h)
        require(tuple(board.sockets) == source, "read sockets are not the reviewed bit order")
        self.put(root, -2, d, "cyan_concrete")
        self.enable = self.put(root, -3, d, "lever[face=ceiling,facing=north]")
        self.line((root, d), (centers[0], d), -2)
        self.line((root, d), (centers[-1], d), -2)
        for u in centers:
            for h in range(-2, max(levels), 2):
                self.put(u, h + 1, d, "redstone_torch")
                self.put(u, h + 2, d, "cyan_concrete")
        for h in levels:
            for bit, u in enumerate(ends):
                side = 1 if bit % 2 == 0 else -1
                self.diode(u + side, h, d, -side, 0)
                self.late.append(self.diode(u, h, d, 0, 1))
                self.outputs.append(self.put(u, h, d + 1, "redstone_lamp"))
        self.blocks = self.base | self.added
        self.inputs = (*board.inputs, self.enable)
        require(
            len(self.inputs) == v.PINS + 1 and len(self.outputs) == v.WIDTH,
            "changed byte interface beyond a single CAP",
        )

    def point(self, u, h, d):
        x, y, z = self.origin
        return (x + u, y + h, z + d) if self.board.side == "A" else (x - d, y + h, z + u)

    def put(self, u, h, d, raw):
        p = self.point(u, h, d)
        require(p not in self.base and p not in self.added, f"receiver collision at {p}")
        self.added[p] = raw
        return p

    def diode(self, u, h, d, a, b):
        self.put(u, h - 1, d, "glass")
        direction = (a, b) if self.board.side == "A" else (-b, a)
        return self.put(u, h, d, f"repeater[delay=1,facing={REAR[direction]}]")

    def line(self, a, b, h):
        x, z = a
        dx, dz = b[0] - x, b[1] - z
        n = abs(dx) + abs(dz)
        require(n >= 2 and not n % 2 and not dx * dz, "unaligned binary branch")
        du, dd = dx // n, dz // n
        for j in range(1, n, 2):
            self.diode(x + j * du, h, z + j * dd, du, dd)
            self.put(x + (j + 1) * du, h, z + (j + 1) * dd, "cyan_concrete")


def extract(receiver):
    board = receiver.board

    def layout(blocks):
        return ss._Layout(
            [(*p, "cyan_concrete" if p in receiver.outputs else raw) for p, raw in blocks.items()]
        )

    view, prior = layout(receiver.blocks), layout(receiver.base)
    sockets = set(board.sockets)
    for p, driver in zip(board.sockets, board.drivers, strict=True):
        require(
            set(view.drivers(p)) == set(prior.drivers(p)) == {driver}, "backdrive into read port"
        )
    # Every addition that can couple to the old plane must preserve actual
    # voxel orientation, support, override and lock contacts.
    for p in receiver.base:
        nearby = {ss._add(p, d) for d in ss._DIRECTIONS}
        if not nearby.intersection(receiver.added):
            continue
        kind = prior.at(p)[0]
        if kind == "solid":
            require(
                set(view.drivers(p)) == set(prior.drivers(p)), "new side drive on old conductor"
            )
        elif kind in ss._DIODES | {"lever", "torch"}:
            require(view.equation(p) == prior.equation(p), "new reader interferes with old cell")
    captures = [_capture(view, lamp) for lamp in receiver.outputs]
    locks = dict(captures)
    require(len(locks) == v.WIDTH and list(locks) == receiver.late, "wrong isolated capture order")
    eq = {}
    pending = list(locks)
    while pending:
        p = pending.pop()
        if p in eq:
            continue
        require(p in receiver.added or p in sockets, "receiver reached an unproved old contact")
        if p in sockets or p == receiver.enable:
            eq[p] = ("source", (), -1, 0)
            continue
        kind, src, arg, delay = eq[p] = locks[p] if p in locks else view.equation(p)
        require(
            kind in {"lock", "repeater", "torch", "max"} and (kind == "lock" or len(src) == 1),
            "unexpected receiver logic or fan-in",
        )
        pending.extend(src)
    supports = {ss._add(p, ss._DOWN) for p in eq if view.at(p)[0] in ss._DIODES}
    require(
        set(receiver.added) == (set(eq) - sockets) | supports | set(receiver.outputs),
        "unconnected receiver fixture",
    )
    order = tuple(TopologicalSorter({p: item[1] for p, item in eq.items()}).static_order())
    support = {}
    delays = {}
    for p in order:
        _, src, _, delay = eq[p]
        support[p] = set().union(*(support[q] for q in src)) if src else {p}
        delays[p] = delay + max((delays[q] for q in src), default=0)
    for p, (_, parents, _, _) in zip(board.sockets, locks.values(), strict=True):
        data, gate = parents
        require(
            support[data] == {p} and support[gate] == {receiver.enable},
            "coupled data, address or CAP",
        )
    return eq, order, locks, delays


def _miter(receiver, eq, order, locks):
    inputs = [f"d{i}" for i in range(v.WIDTH)] + ["cap"]
    states = [f"prior{i}" for i in range(v.WIDTH)]
    ref = rtl.Graph()
    ref.clock = "settled_receiver"
    ref.inputs = {k: ref.make("IN", k) for k in inputs}
    ref.state_bits = {k: ref.make("IN", k) for k in states}
    ref.initial_state = dict.fromkeys(states, 0)
    logic_ref = logic.Logic(ref, "ripple")
    pin = ref.inputs["cap"]
    ref.next_bits = {
        k: logic_ref.choose(pin, (ref.inputs[f"d{i}"],), (ref.state_bits[k],))[0]
        for i, k in enumerate(states)
    }
    ref.outputs = {}
    net = rtl.Graph()
    actual = _entry(net, "IN", inputs)
    held = _entry(net, "STATE", states)
    values = dict(zip((*receiver.board.sockets, receiver.enable), actual.values(), strict=True))
    op = logic.Logic(net, "ripple")
    after = {}
    ports = {}
    indices = {p: i for i, p in enumerate(locks)}
    for p in order:
        if p in values:
            continue
        kind, src, _, _ = eq[p]
        w = [values[q] for q in src]
        if p in locks:
            j = indices[p]
            k = states[j]
            d, lock = w
            values[p] = after[k] = op.mux(lock, held[k], d)
            for name, a, b in (
                ("pre", ref.inputs[f"d{j}"], d),
                ("inhibit", -pin, lock),
                ("lamp", ref.next_bits[k], values[p]),
            ):
                ref.outputs[name + str(j)] = a
                ports[name + str(j)] = b
        else:
            values[p] = -w[0] if kind == "torch" else w[0]
    return cluster_logic._reference(ref), dict(
        clock=ref.clock,
        nodes=net.nodes,
        inputs=actual,
        outputs=ports,
        state=held,
        next=after,
        initial_state=dict.fromkeys(states, 0),
    )


def certify(board, folder, *, replay):
    receiver = Receiver(board)
    eq, order, locks, delays = extract(receiver)
    f = Path(folder)
    if not replay:
        f.mkdir(parents=True, exist_ok=False)
    gold, physical = _miter(receiver, eq, order, locks)
    io.freeze(
        f / "geometry.json",
        dict(
            blocks=[[*q, raw] for q, raw in sorted(receiver.blocks.items())],
            inputs=receiver.inputs,
            outputs=receiver.outputs,
            late=sorted([*board.arm, *receiver.late]),
        ),
        replay,
    )
    io.freeze(f / "reference.json", asdict(gold), replay)
    io.freeze(f / "physical.json", physical, replay)
    if not replay:
        solved = redproof.prove(gold, physical, f, timeout_ms=60_000, lemmas=True)
        require(solved["status"] == "PROVED", "CAP receiver failed native proof")
    verified = redproof.replay(gold, physical, f, timeout_ms=60_000)
    require(
        verified["status"] == "PROVED"
        and verified["checked_bits"] == 4 * v.WIDTH
        and verified["state_bits"] == v.WIDTH
        and verified["data_bits"] == v.WIDTH + 1,
        "incomplete receiver or missing independent Q",
    )
    opening = [delays[parents[1]] for _, parents, _, _ in locks.values()]
    setup = [delays[parents[0]] for _, parents, _, _ in locks.values()]
    report = dict(
        format="minechip/byte-capture-boundary-1",
        status="PROVED",
        admission="DEFER",
        scored=False,
        side=board.side,
        interface="separate_registered_read",
        core_sha256=board.core_hash,
        coverage="receiver boundary only",
        read_lock_count=len(locks),
        bare_blocks=len(receiver.base),
        lamp_load_blocks=len(receiver.outputs),
        total_blocks=len(receiver.blocks),
        increment_over_direct=len(receiver.blocks) - len(board.blocks),
        added_input_bits=1,
        added_state_bits=v.WIDTH,
        settled_endpoint_bits=verified["checked_bits"],
        aperture_delays_rt=opening,
        skew_rt=max(opening) - min(opening),
        data_delays_rt=setup,
        max_d_to_q_rt=max(setup) + 1,
        max_cap_to_q_rt=max(opening) + 1,
        assumptions=[
            "data stable before CAP and until all locks close",
            "independent previous read state",
            "no reuse of direct timing",
        ],
        hashes=io.hashes(f)
        if not replay
        else {k: value for k, value in io.hashes(f).items() if k != "result.json"},
    )
    return io.freeze(f / "result.json", report, replay)
