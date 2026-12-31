"""Extract a mixed compute, gated array and copper design from its voxels.

Only the external pin and state correspondence are supplied by the caller.
The physical lock, one-shot, enable cone, stored value and all delays are
rediscovered. In particular a row or a write strobe need not be one-hot.
The same graph is used for arbitrary-state proofs and for read-before-write.
"""

from __future__ import annotations

from collections import Counter
from graphlib import CycleError, TopologicalSorter

from .. import lvs
from ..lvs import expect, shift

_GUARD = 12
_HOLD = 3
_WIDTH = 4


def _cut(e):
    """Recognize storage, leave the real unlock cones connected and cut only Q."""
    deps = e.inputs_by_device
    expect(not e.sample_pins, "BANK.CAPTURE", None, "unbound temporary storage")
    owned = set()
    for r in e.reg.values():
        if r.get("storage") == "locked_repeater":
            # A local word cut has one slave and a proved, delayed return.
            # Disconnect its data input, not the physical feedback receiver.
            owned.add(r["slave"])
            deps[r["slave"]] = ()
            continue
        owned.update((r["master"], r["slave"]))
        # Match the optional high-level tap of a native folded return. Both
        # endpoints must see the physical slave, even while D is changing.
        if not r.get("column_height"):
            continue
        cap = shift(r["tap"], lvs.DOWN if r.get("wall_height") else lvs.SIDE["north"])
        if e.kind(shift(cap, lvs.UP)) in lvs.TORCH:
            q, slave = r["q"], r["slave"]
            deps[slave] = ()
            deps[q] = (slave,)
            e.delay[q] -= e.delay[slave]
            r.update(q=slave, receiver=q)
    reads = {q: read for read, q in e.bulb_reads.items()}
    expect(len(reads) == len(e.bulb_reads), "BANK.READ", None, "multiple primary bulb readers")
    for q, name in e.qpins.items():
        if name in e.reg:
            continue
        if q in reads:
            source = e.power(q)
            expect(
                len(source) == 1 and source[0] in e.subtract,
                "BANK.TOGGLE",
                q,
                "copper storage needs one isolated subtractor",
            )
            gate = source[0]
            expect(
                e.driven[q] == [gate] and e.delay[gate] == 1,
                "BANK.TOGGLE",
                q,
                "direct one-RT copper driver required",
            )
            e.reg[name] = dict(
                storage="copper_bulb", q=q, read=reads[q], gate=gate, mask=e.subtract[gate]
            )
            e.delay[q] = 0
        else:
            expect(
                e.kind(q) == "repeater" and q in e.locks and q not in owned,
                "BANK.CELL",
                q,
                "no unique side-locked storage repeater",
            )
            expect(
                len(deps[q]) == 1 and e.delay[q] == 1,
                "BANK.DATA",
                q,
                "single-data one-RT cell required",
            )
            e.reg[name] = dict(
                storage="locked_repeater", q=q, slave=q, d=deps[q][0], lock=e.locks[q]
            )
            owned.add(q)
        deps[q] = ()
    expect(set(e.reg) == set(e.qpins.values()), "BANK.COUNT", None, "unbound state")
    expect(
        len({r["q"] for r in e.reg.values()}) == len(e.reg),
        "BANK.ALIAS",
        None,
        "two states share a storage cut",
    )
    expect(
        set(e.locks) == owned,
        "BANK.LOCK",
        next(iter(owned ^ set(e.locks)), None),
        "unexpected side lock or missing storage",
    )
    if e.toggle_copies:
        from .toggle_copy import qualify

        qualify(e)
    doors = {r["tap"] for r in e.reg.values() if "tap" in r}
    doors.update(link["source"] for link in e.toggle_copies.values())
    doors.update(link["source"] for link in getattr(e, "clock_walls", {}).values())
    doors.update(link["source"] for link in getattr(e, "external_links", {}).values())
    for kind, sites in (
        ("observer", e.observers),
        (lvs.TRAP, doors),
        (lvs.BULB, {b for b, _ in e.rec.values()} | set(reads)),
        (lvs.RAIL, e.rails),
        (lvs.WALL, e.wall_uses),
    ):
        actual = {p for p, k in e.kinds.items() if k == kind}
        expect(
            actual == sites, "BANK.ORPHAN", next(iter(actual ^ sites), None), f"unrecognized {kind}"
        )
    if e.oscillator:
        e.clock_source()
    try:
        e.order = tuple(TopologicalSorter(deps).static_order())
    except CycleError as problem:
        raise lvs.RuleError("BANK.LOOP", problem.args[1][0], "combinational loop") from problem
    expect(len(e.order) == len(deps), "BANK.OPEN", None, "unmodeled edge receiver")


class _Clock:
    """Trace raw phases and each potential gated opening independently of data."""

    def __init__(self, e):
        clk = next((p for p, name in e.inputs.items() if name == e.clock), None)
        expect(clk is not None, "BANK.CLOCK", None, "one STEP input required")
        self.raw = {clk: 1}
        self.time = {clk: 0}
        self.source = {}
        self.idle = {}
        self.pulses = set()
        self.used = set()
        self.gates = {r["gate"] for r in e.reg.values() if "gate" in r}
        for p in e.order:
            fan = e.inputs_by_device[p]
            clock = [v for v in fan if v in self.time]
            if not clock:
                continue
            self.used.update(clock)
            inv = e.kind(p) in lvs.TORCH
            expect(
                inv or e.kind(p) == "repeater" or p in e.rec or p in self.gates,
                "BANK.DEVICE",
                p,
                "unsupported clock load",
            )
            if clock[0] in self.raw:
                expect(
                    len(clock) == len(fan) and all(v in self.raw for v in clock),
                    "BANK.MIX",
                    p,
                    "raw clock mixed with data or pulse",
                )
                if len(clock) == 1:
                    v = clock[0]
                    self.raw[p] = self.raw[v] * (-1 if inv else 1)
                    self.time[p] = self.time[v] + e.delay[p]
                    continue
                expect(
                    len(clock) == 2 and e.kind(p) in lvs.TORCH,
                    "BANK.PULSE",
                    p,
                    "expected an isolated two-arm edge detector",
                )
                neg, pos = sorted((self.raw[v], self.time[v]) for v in clock)
                expect(
                    (neg[0], pos[0]) == (-1, 1) and pos[1] - neg[1] == _WIDTH,
                    "BANK.WIDTH",
                    p,
                    "expected a four-RT positive-edge aperture",
                )
                self.pulses.add(p)
                self.time[p] = neg[1] + e.delay[p]
                self.source[p] = p
                self.idle[p] = False
            else:
                expect(len(clock) == 1, "BANK.FORK", p, "pulse reconvergence")
                v = clock[0]
                expect(
                    e.delay[p] < _WIDTH and p not in e.rec,
                    "BANK.FILTER",
                    p,
                    "unrestored or filtered write pulse",
                )
                if p in self.gates:
                    expect(
                        fan[0] == v and not self.idle[v],
                        "BANK.MASK",
                        p,
                        "toggle pulse must enter the rear of the subtractor",
                    )
                    self.idle[p] = False
                else:
                    # A high clock-off branch dominates a passive OR for every
                    # possible value of every non-clock pin. Nothing can open
                    # a lock from data movement between consecutive writes.
                    expect(
                        len(fan) == 1 or self.idle[v],
                        "BANK.ISOLATE",
                        p,
                        "data can reach a write gate during idle",
                    )
                    self.idle[p] = self.idle[v] ^ inv
                self.source[p] = self.source[v]
                self.time[p] = self.time[v] + e.delay[p]
        expect(self.pulses, "BANK.PULSE", clk, "no physical positive-edge one-shot")
        if e.oscillator:
            root = tuple(e.oscillator["root"])
            expect(self.raw.get(root) == 1, "BANK.ROOT", root, "invalid oscillator phase")
            self.origin = self.time[root]
        else:
            self.origin = 0
        self._sinks(e)
        e.clocks = self.raw | {v: -1 if idle else 1 for v, idle in self.idle.items()}

    def _sinks(self, e):
        expected = set()
        self.edges = []
        for r in e.reg.values():
            if "master" in r:
                for role, sign in (("master", 1), ("slave", -1)):
                    drive = e.locks[r[role]]
                    expect(
                        self.raw.get(drive) == sign,
                        "FF.PHASE",
                        drive,
                        f"incorrect {role} lock polarity",
                    )
                    expected.add(drive)
                    r[role + "_rt"] = self.time[drive]
                    self.edges.append(self.time[drive])
            else:
                bulb = "gate" in r
                drive = r["gate" if bulb else "lock"]
                expect(
                    self.idle.get(drive) is (not bulb),
                    "BANK.PHASE",
                    drive,
                    "wrong polarity, unclocked gate or write path open at rest",
                )
                expected.add(drive)
                r.update(
                    source=self.source[drive],
                    open_rt=self.time[drive],
                    close_rt=self.time[drive] + _WIDTH,
                )
                if bulb:
                    r["gate_rt"] = self.time[drive]
                self.edges.append(self.time[drive])
            data = r.get("d", r.get("mask"))
            expect(data not in self.time, "BANK.DATA", data, "clock drives stored data")
        actual = self.time.keys() - self.used
        expect(
            actual == expected,
            "BANK.LEAK",
            next(iter(expected ^ actual), None),
            "unbound terminal clock load or shared write gate",
        )


def clock_paths(layout, blocks=None):
    """Inspect lock arrivals from STEP before CTS. This is not a timing verdict."""
    e = lvs.Extractor(layout, blocks)
    e.trace_devices()
    _cut(e)
    _Clock(e)
    return e.reg


def _timing(e, wave):
    """Separate Q-launch paths from clock paths even after a gated OR.

    Including the downstream suffix in the late and early data arrivals at
    the lock enforces setup before *each* gate's local pulse, and hold after
    its closing edge. No memory is assumed to be inactive in this analysis.
    """
    skew = max(wave.edges) - min(wave.edges)
    expect(skew == 0, "CLK.SKEW", None, f"capture spread {skew} RT")
    launch = wave.edges[0]
    states = {r["q"]: r for r in e.reg.values()}
    early, late, prev = {}, {}, {}
    for p in e.order:
        if p in wave.raw or p in wave.pulses:
            continue
        delta = e.delay.get(p, 0)
        if p in states:
            r = states[p]
            early[p] = launch + delta
            late[p] = r.get("close_rt", launch) + delta
        elif p in e.inputs or e.kind(p) in (lvs.TIE,"composter","redstone_block"):
            late[p] = 0
        else:
            fan = e.inputs_by_device[p]
            parent = max((v for v in fan if v in late), key=late.get, default=None)
            if parent is not None:
                late[p] = late[parent] + delta
                prev[p] = parent
            first = min((early[v] for v in fan if v in early), default=None)
            if first is not None:
                early[p] = first + delta
    margins = []
    worst = 0
    for r in e.reg.values():
        if "master" in r:
            expect(
                r["master_rt"] + 2 > r["slave_rt"],
                "FF.HOLD_FALL",
                r["slave"],
                "race across master and slave",
            )
            d = r["d"]
            hold = early[d] - launch if d in early else None
            expect(hold is None or hold > 0, "FF.HOLD_RISE", d, "feedback overtakes master")
            worst = max(worst, late[d] - launch + 2)
        else:
            endpoints = [r["gate"]] if "gate" in r else [r["d"], r["lock"]]
            hold = min((early[q] - r["close_rt"] for q in endpoints if q in early), default=None)
            if hold is not None:
                margins.append(hold)
                expect(
                    hold >= _HOLD,
                    "BANK.HOLD",
                    r["q"],
                    f"only {hold} RT between closure and new data, need {_HOLD}",
                )
            for q in endpoints:
                if q in late:
                    worst = max(worst, late[q] - launch + int(q == r.get("d")))
        r["hold_rt"] = hold
    copies = [link["relay"] for link in e.toggle_copies.values()]
    readout = max(late[v] for v in (*e.outputs.values(), *states, *copies)) - wave.origin
    # Restore conservative final physical settling times for manual tests.
    e.arr, e.prev = late, prev
    for p, t in wave.time.items():
        last = t + (_WIDTH if p in wave.source else 0)
        if e.arr.get(p, -1) < last:
            e.arr[p] = last
            e.prev.pop(p, None)
    end = max(e.arr, key=e.arr.get)
    e.critical = []
    while end is not None:
        e.critical.append([*end, e.kind(end)])
        end = prev.get(end)
    e.critical.reverse()
    insertion = launch - wave.origin
    tree = dict(
        insertion_rt=insertion,
        skew_rt=skew,
        sinks=len(wave.edges),
        devices=len(wave.time),
        source=e.osc_stats,
        min_bank_hold_rt=min(margins, default=None),
        bank_pulses=[
            dict(position=p, open_rt=wave.time[p] - wave.origin, width_rt=_WIDTH)
            for p in sorted(wave.pulses)
        ],
    )
    if getattr(e, "clock_walls", None):
        tree["clock_walls"] = [
            dict(**link, reader=reader, arrival_rt=wave.time[reader] - wave.origin)
            for reader, link in sorted(e.clock_walls.items())
        ]
    if e.oscillator:
        minimum = max(36, worst + _GUARD, readout + _GUARD, 2 * (insertion + 6))
        tree.update(
            feedback_rt=worst,
            readout_rt=readout,
            guard_rt=_GUARD,
            min_half_rt=(minimum + 1) // 2,
            setup_slack_rt=e.osc_stats["half_rt"] * 2 - worst,
        )
    return tree


def _presets(e):
    initial = e.layout.get("initial_state", {})
    idle = e.layout.get("idle_state", dict.fromkeys(e.reg, 0))
    expect(
        isinstance(initial, dict)
        and initial.keys() <= e.reg.keys()
        and all(type(v) is int and v in (0, 1) for v in initial.values())
        and isinstance(idle, dict)
        and idle.keys() == e.reg.keys()
        and all(type(v) is int and v == initial.get(k, 0) for k, v in idle.items()),
        "FF.INIT",
        None,
        "inconsistent initial state",
    )
    for name, r in e.reg.items():
        value = "true" if idle[name] else "false"
        if "slave" in r:
            expect(
                e.prop(r["slave"], "powered", "false") == value,
                "FF.INIT",
                r["slave"],
                "incorrect initial stored bit",
            )
        if "master" in r or "gate" in r or "receiver" in r:
            q = r["q"] if "gate" in r else e.rec[r.get("receiver", r["q"])][0]
            expect(
                e.prop(q, "lit", "false") == value and e.prop(q, "powered", "false") == "false",
                "FF.INIT",
                q,
                "incorrect initial bulb state",
            )
    return initial.copy()


def _netlist(e, wave, tree):
    states = {r["q"]: name for name, r in e.reg.items()}
    nodes, positions, ids = {}, {}, {}

    def alloc(pos, op, *pins):
        index = len(nodes) + 1
        nodes[index] = [op, list(pins)]
        positions[index] = pos
        return index

    if e.hybrid_rom:
        from ..verify.hybrid_levels import Lower
        mixed=Lower(e.hybrid_rom,alloc)
    for p in e.order:
        if p in wave.raw:
            continue
        if e.hybrid_rom and p in e.hybrid_rom.devices:
            ids[p]=mixed.node(p,ids)
            continue
        if p in wave.pulses:
            # The verified one-shot is active for this synchronous update.
            ids[p] = alloc(p, "TRUE")
            continue
        args = [ids[q] for q in e.inputs_by_device[p]]
        if p in states:
            op = "STATE"
        elif p in e.inputs:
            op = "IN"
        elif p in e.subtract:
            rear, side = args
            args = [alloc(p, "OR", alloc(p, "NOT", rear), side)]
            op = "NOT"
        elif e.kind(p) == lvs.TIE:
            op = "FALSE"
        elif e.kind(p) in lvs.TORCH:
            if len(args) > 1:
                args = [alloc(shift(p, e.dirs[p]), "OR", *args)]
            op = "NOT"
        else:
            op = "OR" if len(args) > 1 else "BUF"
        ids[p] = alloc(p, op, *args)

    enables = {}

    def next_bit(name, r):
        if "master" in r:
            return ids[r["d"]]
        q = r["q"]
        old = ids[q]
        if "gate" in r:
            # An isolated pulse toggles a bulb exactly once.
            power = ids[r["gate"]]
            enables[name] = power
            kept = alloc(q, "NOT", alloc(q, "OR", alloc(q, "NOT", old), power))
            set_bit = alloc(q, "NOT", alloc(q, "OR", old, alloc(q, "NOT", power)))
        else:
            lock = ids[r["lock"]]
            enables[name] = alloc(q, "NOT", lock)
            kept = alloc(q, "NOT", alloc(q, "OR", alloc(q, "NOT", old), enables[name]))
            set_bit = alloc(q, "NOT", alloc(q, "OR", alloc(q, "NOT", ids[r["d"]]), lock))
        return alloc(q, "OR", kept, set_bit)

    graph = dict(
        nodes=nodes,
        positions=positions,
        clock=e.clock,
        inputs={name: ids[p] for p, name in e.inputs.items() if name != e.clock},
        outputs={name: ids[p] for name, p in e.outputs.items()},
        state={name: ids[r["q"]] for name, r in e.reg.items()},
        next={name: next_bit(name, r) for name, r in e.reg.items()},
        write_enable=enables,
    )
    if e.rail_links:
        graph["rail_paths"] = e.rail_links
    if e.toggle_copies:
        graph["toggle_copies"] = e.toggle_copies
    e.write_enable = enables
    initial = _presets(e)
    if "initial_state" in e.layout:
        graph["initial_state"] = initial
    rt = max(e.arr.values())
    stats = dict(
        delay_rt=rt,
        critical_path=e.critical,
        cts=tree,
        devices=len(e.order),
        max_dust=0,
        settle_gt=rt * 2 + 4,
        materials=dict(Counter(e.kinds.values())),
        blocks=len(e.b),
        clocked_bits=len(e.reg),
        edge_receivers=len(e.rec),
        rail_blocks=len(e.rails),
        clock_paths=e.reg,
        clock_skew_rt=tree["skew_rt"],
    )
    return lvs.Result(graph, stats, tuple(nodes), e.inputs_by_device, ids)


def extract(e):
    """Entry after the standard Extractor has indexed and traced every device."""
    _cut(e)
    wave = _Clock(e)
    if getattr(e, "clock_walls", None):
        from ..verify.clock_wall import qualify

        qualify(e, wave)
    tree = _timing(e, wave)
    if e.rail_links:
        from ..verify.fast_trunk import qualify

        qualify(e)
    return _netlist(e, wave, tree)


def _probe(master):
    """Cut at real conductive sockets without a package or an IO delay."""
    pins = {}
    blocks = master.blocks.copy()
    low = min(p[2] for p in blocks)
    high = max(p[2] for p in blocks)
    for name, socket in master.inputs.items():
        expect(socket[2] in {low, high}, "BANK.PIN", socket, "socket not on an external face")
        face = "north" if socket[2] == low else "south"
        p = shift(socket, lvs.SIDE[face])
        expect(p not in blocks, "BANK.PIN", p, "input face blocked")
        pins[name] = p
        blocks[p] = f"lever[face=wall,facing={face}]"
    layout = dict(inputs=pins, clock=master.clock, outputs={}, registers=master.registers)
    e = lvs.Extractor(layout, blocks)
    e.trace_devices()
    for name, p in master.outputs.items():
        expect(
            lvs.conductor(e.kind(p)) and len(e.driven[p]) == 1,
            "BANK.OUTPUT",
            p,
            "one strong output driver required",
        )
        e.outputs[name] = e.driven[p][0]
    return e, extract(e)


def _measure(master, e, result):
    def distances(targets):
        spans = {v: (0, 0) for v in targets}
        for p in reversed(e.order):
            if p in spans:
                lo, hi = spans[p]
                lo += e.delay[p]
                hi += e.delay[p]
                for q in e.inputs_by_device[p]:
                    minimum, maximum = spans.get(q, (lo, hi))
                    spans[q] = min(lo, minimum), max(hi, maximum)
        return spans

    read = distances(e.outputs.values())
    data = distances(r["d"] for r in e.reg.values() if "d" in r)
    control = distances(r.get("gate", r.get("lock")) for r in e.reg.values())
    timing = {}
    for p, name in e.inputs.items():
        if name == master.clock:
            continue
        paths = [
            (label, table[p])
            for label, table in (("data", data), ("control", control), ("read", read))
            if p in table
        ]
        expect(len(paths) == 1, "BANK.SOCKET", p, "ambiguous or disconnected input")
        [(kind, (lo, hi))] = paths
        metric = dict(position=master.inputs[name], kind=kind, min_rt=lo, max_rt=hi)
        if kind != "read":
            metric.update(
                setup_rt=hi + _GUARD + int(kind == "data"), hold_rt=max(0, _WIDTH + _HOLD - lo)
            )
        timing[name] = metric
    q = [read[r["q"]] for r in e.reg.values()]
    return dict(
        inputs=timing,
        outputs=master.outputs.copy(),
        clock=master.inputs[master.clock],
        clock_delay_rt=result.stats["cts"]["insertion_rt"],
        width_rt=_WIDTH,
        q_read_min_rt=min(v[0] for v in q),
        q_read_max_rt=max(v[1] for v in q),
    )


def interface(master):
    """Measure the bare contacts. All setup and hold figures are relative to A.

    A is the common physical opening, not the arrival at the upstream clock
    socket. An input with setup S, hold H must be stable on [A-S, A+H].
    A read path terminates at the strong driver of the output contact.
    """
    return _measure(master, *_probe(master))
