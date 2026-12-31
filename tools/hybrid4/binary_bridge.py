"""Weave 3 two-aperture binary reference for the hybrid domain bridge."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from rededa import logic, lvs, rtl
from tools.weave3_micro.meter import require

from .geometry import BASE, E, N, S, W, Tiles


@dataclass
class Bridge:
    width: int
    blocks: dict
    inputs: list
    outputs: list
    late: list
    probes: dict
    span: int = 0


class _Grid(Tiles):
    """Stack eight-bit rows. Both strobes have a matched binary fanout tree."""

    def __init__(self, width, columns, subtract, span=0, *, mux="sender"):
        super().__init__()
        require(
            width in (8, 16, 32) and columns in (8, 16) and width % columns == 0,
            "unsupported bridge grid",
        )
        self.width = width
        self.columns = columns
        self.rows = width // columns
        self.subtract = subtract
        require(
            type(span) is int and span >= 0 and span % 2 == 0, "span must be an even block count"
        )
        self.span = span
        require(
            mux in ("sender", "receiver") and (subtract or mux == "sender"),
            "unsupported switch placement",
        )
        self.pre_mux = span if mux == "receiver" else 0
        self.post_mux = span - self.pre_mux
        self.mid = 3 * (columns - 1)
        self.root = 2 * (columns.bit_length() - 2)
        self.contacts = {}
        self.lights = {}

    def _pin(self, key, x, z, h):
        self.block(x, z, h)
        self.pins[key] = self.put(x, z, "lever[face=ceiling,facing=north]", h - 1)

    def _tower(self, key, x, z, h):
        distance = self.pre_mux if key == "sel" else 0
        self._pin(key, x, z - distance, h)
        if distance:
            self.wire(x, z - distance, S, distance, h, bit=True)
        if self.rows > 1:
            self.rise(x, z, h, 8 * (self.rows - 1))

    def _tree(self, x, n, z, h, extra, *, root=False):
        # Absorb the vertical skew in the first horizontal arms. Every
        # repeater already belongs to a shortest physical branch.
        mid = x + 3 * (n - 1)
        base = z + 2 * (n.bit_length() - 2)
        if not root:
            self.block(mid, base, h)
        for s in (-1, 1):
            end = mid + 3 * (n // 2) * s
            self.wire(mid, base, (s, 0), abs(end - mid), h, bit=True, extra=extra)
            if n == 2:
                self.rise(end, z, h, 2)
                for d in (-1, 1):
                    self.diode(end + d, z, (d, 0), h + 2, delay=1)
            else:
                self.diode(end, base - 1, N, h, delay=1)
                self._tree(end - 3 * (n // 2 - 1), n // 2, z, h, 0)

    def _select(self):
        z = (-8 if self.subtract else -9) - self.post_mux
        extent = 1 if self.subtract else 2
        origin = self.mid + int(not self.subtract)
        for s, end in ((-1, -extent), (1, 2 * self.mid + extent)):
            self.wire(origin, z, (s, 0), abs(end - origin), -2, bit=True)
        for k in range(self.columns):
            x = 6 * k
            self.bend_up(x - extent, z, S, -2)
            self.bend_up(x - extent, z + 1, S, -1)
            self.wire(x + extent, z, S, 2, -2, bit=True)
            self.rise(x + extent, z + 2, -2, 2)
            for s in (-1, 1):
                self.diode(x + s * extent, z + 3, S, delay=1)

    def _mux(self, i, x):
        z = -4 - self.post_mux
        if self.subtract:
            for s, key in ((-1, "a"), (1, "i")):
                self.block(x + 2 * s, z - self.pre_mux)
                self.pin((key, i), x + 2 * s, z - self.pre_mux, side=N)
                if self.pre_mux:
                    self.wire(x + 2 * s, z - self.pre_mux, S, self.pre_mux, bit=True)
                self.diode(x + s, z, (-s, 0), sub=True)
            self.wire(x - 2, z, S, 4 + self.post_mux, bit=True, end=False)
        else:
            for s, key in ((-1, "a"), (1, "i")):
                a = x + 2 * s
                self._pin((key, i), a, z - 1, -2)
                self.rise(a, z - 1, -2, 2)
                self.put(a, z, "redstone_wall_torch[facing=south]")
                self.diode(x + s, z, (-s, 0), delay=1)
            self.wire(x - 2, z - 1, S, 2, -2, bit=True)
            self.bend_up(x - 2, z + 1, S, -2)
            self.bend_up(x - 2, z + 2, S, -1)
            if self.span:
                self.wire(x - 2, z + 3, S, self.span, bit=True)
        self.block(x, z)
        self.wire(x, z, S, 2, bit=True)
        self.wire(x, z + 2, E, 2, bit=True)
        if self.post_mux:
            self.wire(x + 2, z + 2, S, self.post_mux, bit=True)
        self.diode(x + 2, -1, S, delay=1)

    def _bit(self, i, x):
        self._mux(i, x)
        for s, key in ((-1, "x"), (1, "t")):
            a = x + 2 * s
            self.contacts[key, i] = self.diode(a, 0, S, delay=1)
            self.block(a, 1)
            self.rise(a, 1, 0, 2)
            self.diode(x + s, 1, (-s, 0), 2, delay=1)
        # Two inverted contacts merge in the central conductor.
        self.block(x, 1, 2)
        self.rise(x, 1, 2, 2)
        self.rise(x + 2, 1, 2, 2)
        self.wire(x, 1, W, 2, 4, bit=True)
        self.diode(x, 0, N, 4, delay=1)
        for s, key in ((1, "w"), (-1, "y")):
            a = x + 2 * s
            self.wire(a, 1, S, 2, 4, bit=True)
            self.contacts[key, i] = self.diode(a, 4, S, 4, delay=1)
            self.lights[key, i] = self.put(a, 5, lvs.LAMP, 4)

    def _reduce(self, j):
        x = self.mid
        if not j:
            self.block(x, -1, 4)
        for s in (-1, 1):
            a = x + s * x
            self.block(a, -1, 4)
            self.wire(a, -1, (-s, 0), x, 4, bit=True, end=False)
        if j + 1 < self.rows:
            self.rise(x, -1, 4, 8)
            return
        self.rise(x, -1, 4, 4)
        self.wire(x, -1, N, 4, 8, bit=True, end=False)
        z = self.root + 4
        self.rise(x, z, 2, 6)
        self.wire(x, z, E, 2, 8, bit=True)
        target = self.columns * 3 // 2 + self.columns.bit_length() - 1
        extra = target - 5 - (z + 6) // 2
        self.wire(x + 2, z, N, z + 5, 8, bit=True, extra=extra)
        self.diode(x + 1, -5, W, 8, delay=1)
        self.contacts["branch"] = self.diode(x, -5, N, 8, delay=1)
        self.lights["branch"] = self.put(x, -6, lvs.LAMP, 8)

    def build(self):
        self.y = BASE
        self._tower("sample", self.mid, self.root, -2)
        self._tower("commit", self.mid, self.root + 4, 2)
        self._tower(
            "sel",
            self.mid + int(not self.subtract),
            (-8 if self.subtract else -9) - self.post_mux,
            -2,
        )
        for j in range(self.rows):
            self.y = BASE + 8 * j
            self._select()
            for z, h in ((0, -2), (4, 2)):
                self._tree(0, self.columns, z, h, 4 * (self.rows - j - 1), root=True)
            for k in range(self.columns):
                self._bit(j * self.columns + k, 6 * k)
            self._reduce(j)

        def keys(n):
            return [(role, i) for role in n for i in range(self.width)]

        inputs = [self.pins[k] for k in [*keys("ai"), "sel", "sample", "commit"]]
        terminals = [*keys("wy"), "branch"]
        outputs = [self.lights[k] for k in terminals]
        late = [self.contacts[k] for k in [*keys("xt"), *terminals]]
        return Bridge(self.width, self.blocks, inputs, outputs, late, self.contacts, self.span)


def build(width, span=0, *, mux="sender"):
    """The historical sender drive and the lower-activity receiver drive share the same clocks."""
    return _Grid(width, 8, True, span, mux=mux).build()


def _names(width):
    pins = [f"{bus}{i}" for bus in "ai" for i in range(width)]
    outputs = [f"{bus}{i}" for bus in "wy" for i in range(width)] + ["branch"]
    return pins + ["sel", "sample", "commit"], outputs


@dataclass
class _Trace:
    network: object
    front: list
    back: list
    masks: list
    leads: list
    arrivals: tuple


def _trace(board):
    """Infer the X/T split solely by tracing W and Y backwards to the input locks."""
    w = board.width
    ni, no = _names(w)
    require(
        len(set(board.inputs)) == len(board.inputs) == len(ni)
        and len(set(board.outputs)) == len(board.outputs) == len(no),
        "aliased bridge pins",
    )
    ports = dict(
        inputs=dict(zip(ni, board.inputs, strict=True)),
        outputs=dict(zip(no, board.outputs, strict=True)),
    )
    e = lvs.Extractor(ports, dict(sorted(board.blocks.items())))
    lamps = {p for p, k in e.kinds.items() if k == lvs.LAMP}
    require(lamps == set(board.outputs), "undeclared lamp")
    require(
        all(
            k in lvs.TORCH | lvs.DIODES | {"lever", lvs.LAMP}
            or lvs.glass(k)
            or (lvs.conductor(k) and k != lvs.TIE)
            for k in e.kinds.values()
        ),
        "non-binary bridge primitive",
    )
    require(
        all(
            e.prop(p, "powered", "false") == "false"
            and e.prop(p, "locked", "false") == "false"
            and (k != lvs.LAMP or e.prop(p, "lit", "false") == "false")
            and (k not in lvs.TORCH or e.prop(p, "lit", "true") == "true")
            for p, k in e.kinds.items()
        ),
        "preloaded binary bridge",
    )
    e.trace_devices()
    e.timing()
    pins = e.inputs_by_device
    require(
        all(k != "comparator" or p in e.subtract for p, k in e.kinds.items()),
        "unqualified comparator",
    )
    require(
        len(e.locks) == 4 * w + 1
        and all(e.kind(p) == "repeater" and e.delay[p] == 1 and len(pins[p]) == 1 for p in e.locks),
        "damaged bridge latch",
    )
    require(
        all(len(pins[p]) == 1 and pins[p][0] in e.locks for p in board.outputs),
        "missing isolated lamp lock",
    )
    back = [pins[p][0] for p in board.outputs]
    first = set(e.locks) - set(back)
    require(len(set(back)) == 2 * w + 1 and len(first) == 2 * w, "aliased output states")
    support, upstream = {}, {}
    for p in e.order:
        support[p] = {p} if p in e.inputs else set().union(*(support[q] for q in pins[p]))
        upstream[p] = {p} if p in first else set().union(*(upstream[q] for q in pins[p]))
    x, t, masks = [], [], []
    for i in range(w):
        take, combine = upstream[back[i]], upstream[back[w + i]]
        require(len(take) == 1 and len(combine) == 2 and take < combine, "wrong read cones")
        (a,) = combine - take
        (b,) = take
        x.append(a)
        t.append(b)
        expected = [board.inputs[i], board.inputs[w + i]]
        sel = board.inputs[-3]
        require(
            support[a] == {expected[0]} and support[b] == {*expected, sel},
            "wrong sampled operand or selector",
        )
        gate = pins[b][0]
        while len(pins[gate]) == 1:
            require(e.kind(gate) == "repeater" and gate not in e.locks, "dropped input mask")
            gate = pins[gate][0]
        require(e.kind(gate) == "repeater" and len(pins[gate]) == 2, "missing two-arm selector")
        arms = pins[gate]
        for pin in expected:
            matches = [q for q in arms if support[q] == {pin, sel}]
            require(len(matches) == 1, "masked leg not individually observable")
            masks.append(matches[0])
    front = x + t
    require(set(front) == first == upstream[back[-1]], "unreachable branch or first stage")
    require(board.late == front + back, "wrong cold-install storage inventory")
    trees = set()
    arrivals = []
    for group, root in zip((front, back), board.inputs[-2:], strict=True):
        delays = set()
        for q in group:
            p = e.locks[q]
            delays.add(e.arr[p] + e.delay[q])
            parity = 0
            while p != root:
                require(
                    p not in e.locks
                    and e.kind(p) in lvs.TORCH | {"repeater"}
                    and len(pins[p]) == 1,
                    "aliased strobe or data-clock crosstalk",
                )
                trees.add(p)
                parity ^= int(e.kind(p) in lvs.TORCH)
                p = pins[p][0]
            require(parity == 1, "wrong control polarity")
        require(len(delays) == 1, "unbalanced sampling tree")
        arrivals.append(delays.pop())
        trees.add(root)
    require(
        not any(q in trees for p in e.order if p not in trees for q in pins[p]),
        "clock enters a data path",
    )
    seen = set(trees)
    todo = list(board.outputs)
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo.extend(pins[p])
    require(seen == set(e.order), "unused active device")
    extent = set(seen)
    for p in seen:
        k = e.kind(p)
        if k == "lever":
            face = e.prop(p, "face", "wall")
            mount = {"floor": lvs.DOWN, "ceiling": lvs.UP, "wall": tuple(-d for d in e.facing(p))}
            extent.add(lvs.shift(p, mount[face]))
        elif k in lvs.TORCH | lvs.DIODES:
            extent.add(lvs.shift(p, e.dirs[p]))
            if k in lvs.DIODES:
                extent.add(lvs.shift(p, lvs.DOWN))
    require(extent == board.blocks.keys(), "hidden bridge backing")
    return _Trace(e, front, back, masks, [pins[q][0] for q in front + back], tuple(arrivals))


def sample_locks(board):
    return _trace(board).front


def commit_locks(board):
    return _trace(board).back


def _corridor(board, t):
    """Infer real pitch and direction from the A/I levers and actual sample bank.

    Follow every driver, landing and glass support. No unobserved detour,
    tuning repeater, second driver or side lock can count towards the span.
    """
    e = t.network
    paths = []
    contacts = set()

    def depth(source, q):
        return sum((u - v) * d for u, v, d in zip(source, q, e.dirs[q], strict=True))

    def follow(first, back):
        end = first
        for _ in range(board.span // 2):
            p = lvs.shift(end, back)
            ahead = lvs.shift(p, back)
            support = lvs.shift(p, lvs.DOWN)
            require(
                lvs.conductor(e.kind(end))
                and lvs.conductor(e.kind(ahead))
                and e.driven[end] == [p]
                and e.kind(p) == "repeater"
                and e.delay[p] == 1
                and e.dirs[p] == back
                and p not in e.locks
                and e.kind(support) == "glass"
                and len(e.driven[ahead]) == 1,
                "damaged straight binary corridor",
            )
            require(contacts.isdisjoint((p, support, end)), "overlapping binary tracks")
            contacts.update((p, support, end))
            end = ahead
        paths.append([list(end), list(first)])
        return end

    arms = {depth(p, t.front[i // 2]) for i, p in enumerate(t.masks)}
    require(arms in ({4}, {4 + board.span}), "physical corridor disagrees with selector placement")
    receiving = bool(board.span and arms == {4})
    for i, q in enumerate(t.front):
        source = board.inputs[i]
        back = e.dirs[q]
        require(
            depth(source, q) - 5 == board.span and board.span >= 0 and board.span % 2 == 0,
            "physical corridor disagrees with span",
        )
        offset = 4 if receiving else (1 if not e.subtract and i < board.width else 2)
        start = follow(lvs.shift(q, back, offset), back)
        if receiving:
            require(e.driven[start] == [source], "missing direct binary launch")
    extra = {}
    if receiving:
        # A single physical copy of sel accompanies A and I. The high-fanout
        # selector tree and the MUX sit entirely at the receiving end.
        back = e.dirs[t.front[0]]
        lever = board.inputs[-3]
        launch = lvs.shift(lever, lvs.UP)
        target = lvs.shift(launch, back, -board.span)
        require(
            depth(launch, t.front[0]) == board.span + 8
            and follow(target, back) == launch
            and e.driven[launch] == [lever],
            "detached selection corridor",
        )
        extra = dict(mux="receiver", data_tracks=2 * board.width, control_tracks=1)
    require(len(contacts) * 2 == 3 * len(paths) * board.span, "incomplete transported words")
    return dict(
        **extra,
        span=board.span,
        tracks=len(paths),
        corridor_rt=board.span // 2,
        corridor_blocks=len(contacts),
        corridor_endpoints=paths,
    )


def extract(board):
    t = _trace(board)
    e = t.network
    physical = e.netlist()
    graph, ids = physical.graph, physical.ids
    nodes = graph["nodes"]
    states, updates = {}, {}
    for i, (q, d) in enumerate(zip(t.front + t.back, t.leads, strict=True)):
        key = f"old{i}"
        old = states[key] = len(nodes) + 1
        nodes[old] = ["STATE", []]
        graph["positions"][old] = q
        held = updates[key] = ids[q]
        gate = ids[e.locks[q]]
        nodes[held] = ["MUX", [ids[d], old, gate]]
        graph["outputs"].update({f"data{i}": ids[d], f"held{i}": held, f"closed{i}": gate})
    for i, p in enumerate(t.masks):
        graph["outputs"][f"leg{i}"] = ids[p]
    graph.update(
        state=states, next=updates, clock="settled_phase", initial_state=dict.fromkeys(states, 0)
    )
    live = t.leads[: 2 * board.width]
    return graph, dict(
        lvs="PASS",
        delay_rt=max(e.arr[p] for p in board.outputs),
        **_corridor(board, t),
        setup_rt=max(e.arr[p] for p in live),
        sample_rt=t.arrivals[0],
        capture_rt=t.arrivals[1],
        sample_skew_rt=0,
        capture_skew_rt=0,
        sample_locks=len(t.front),
        commit_locks=len(t.back),
        masks=len(t.masks),
        binary_subtractors=len(e.subtract),
        materials=physical.stats["materials"],
        physical_nodes=len(nodes),
        encoding="binary",
    )


def _reference(width):
    from rededa.synth.cluster_logic import _reference as lower

    ni, no = _names(width)
    g = rtl.Graph()
    g.inputs = {key: g.make("IN", key) for key in ni}
    keys = [f"old{i}" for i in range(4 * width + 1)]
    g.state_bits = {key: g.make("IN", key) for key in keys}
    g.initial_state = dict.fromkeys(keys, 0)
    g.clock = "settled_phase"
    pins = list(g.inputs.values())
    a, imm = pins[:width], pins[width : 2 * width]
    sel, sample, commit = pins[-3:]
    op = logic.Logic(g, "ripple")
    prior = list(g.state_bits.values())
    mux = op.choose(sel, imm, a)
    first = a + list(mux)
    front = op.choose(sample, first, prior[: 2 * width])
    x, t = front[:width], front[width:]
    result = [g.make("AND", u, v) for u, v in zip(x, t, strict=True)]
    second = list(t) + result + [g.make("OR", *result)]
    back = op.choose(commit, second, prior[2 * width :])
    g.outputs = dict(zip(no, back, strict=True))
    for i, (data, held) in enumerate(zip(first + second, front + back, strict=True)):
        g.outputs.update(
            {
                f"data{i}": data,
                f"held{i}": held,
                f"closed{i}": -sample if i < 2 * width else -commit,
            }
        )
    for i, (u, v) in enumerate(zip(a, imm, strict=True)):
        g.outputs[f"leg{2 * i}"] = g.make("AND", u, -sel)
        g.outputs[f"leg{2 * i + 1}"] = g.make("AND", v, sel)
    g.next_bits = dict(zip(keys, front + back, strict=True))
    return lower(g)


def _words(width, drive, held, front):
    require(
        len(drive) == 2 * width + 3
        and len(held) == 2 * width + 1
        and len(front) == 2 * width
        and set(drive + held + front) <= {"0", "1"},
        "invalid binary bridge image",
    )
    a, imm = drive[:width], drive[width : 2 * width]
    sel, sample, commit = drive[-3:]
    first = a + (imm if sel == "1" else a)
    x, t = front[:width], front[width:]
    y = "".join(str(int(u == "1" and v == "1")) for u, v in zip(x, t, strict=True))
    second = t + y + str(int("1" in y))
    require(sample == "0" or first == front, "unexpected open first-register word")
    require(commit == "0" or second == held, "unexpected open output word")
    return first + second


def _levels(board, trace, drive, held, front):
    live = _words(board.width, drive, held, front)
    e = trace.network
    values = dict(zip(board.inputs, map(int, drive), strict=True))
    values.update(zip(trace.front + trace.back, map(int, front + held), strict=True))
    for p in e.order:
        if p in values:
            continue
        pins = e.inputs_by_device[p]
        if p in e.subtract:
            values[p] = int(values[pins[0]] and not values[pins[1]])
        else:
            values[p] = int(e.kind(p) in lvs.TORCH) ^ any(values[q] for q in pins)
    require("".join(str(values[p]) for p in trace.leads) == live, "wrong settled data contact")
    require("".join(str(values[p]) for p in board.outputs) == held, "incorrect actual lamps")
    for group, strobe in zip((trace.front, trace.back), drive[-2:], strict=True):
        require(all(values[e.locks[p]] == (strobe == "0") for p in group), "wrong sampling gate")
    return values


def imager(board):
    from rededa.export import anvil
    from .binary import _state

    trace = _trace(board)
    e = trace.network

    def image(drive, held, front):
        values = _levels(board, trace, drive, held, front)
        result = {}
        for p, raw in board.blocks.items():
            if p in e.subtract:
                kind, attrs = anvil._parse(raw)
                attrs["powered"] = str(bool(values[p])).lower()
                result[p] = anvil._state(kind, attrs)
            else:
                result[p] = _state(raw, values.get(p, 0), p in e.locks and values[e.locks[p]])
        return result, {p: 15 * values[p] for p in e.subtract}

    return image


def probes(board):
    t = _trace(board)

    def expect(drive, held, front):
        _words(board.width, drive, held, front)
        return (front + held).replace("1", "f")

    return t.front + t.back, expect


class _Activity:
    """Observe real chain edges and control fanout, independent of lamp correctness."""

    weights = dict(lever=18, repeater=6, torch=42, powered=12, level=6, lock=6)

    def __init__(self, board, trace, rows, lo, hi):
        e = trace.network
        self.kinds = {
            p: "lock"
            if p in e.locks
            else "powered"
            if p in e.subtract
            else "torch"
            if k in lvs.TORCH
            else "lamp"
            if k == lvs.LAMP
            else k
            for p, k in e.kinds.items()
        }
        self.events = Counter()
        self.clocks = {}
        self.controls = {}
        self.counts = Counter()
        self.apertures = {}
        for root, bank, key in zip(
            board.inputs[-2:], (trace.front, trace.back), ("sample", "commit"), strict=True
        ):
            control = {root}
            for q in bank:
                p = e.locks[q]
                while p not in control:
                    control.add(p)
                    (p,) = e.inputs_by_device[p]
            require(control.isdisjoint(self.clocks), "overlapping control trees")
            self.clocks.update({p: (root, 2 * e.arr[p]) for p in control})
            k = board.inputs.index(root)
            self.controls[root] = [
                n for n in range(lo, hi) if rows[n].drive[k] != (rows[n - 1].drive[k] if n else "0")
            ]
            edges = len(self.controls[root])
            self.apertures[key] = dict(
                sinks=len(bank),
                driver_counts=dict(Counter(self.kinds[p] for p in control)),
                source_edges=edges,
                side_rt=e.arr[e.locks[bank[0]]],
                locked_field_changes=len(bank) * edges,
            )
        physical = _corridor(board, trace)
        self.tracks = {}
        self.depth = physical["corridor_rt"]
        self.receiving = physical.get("mux") == "receiver"
        self.width = board.width
        self.wanted = [0] * physical["tracks"]
        self.launches = [[] for _ in self.wanted]
        self.start = [[] for _ in self.wanted]
        self.seen = {}
        for lane, (launch, landing) in enumerate(physical["corridor_endpoints"]):
            if self.depth:
                axis = tuple((a - b) // board.span for a, b in zip(landing, launch, strict=True))
                for j in range(self.depth):
                    p = lvs.shift(launch, axis, 2 * j + 1)
                    self.tracks[p] = (lane, j)
                    self.seen[p] = 0
        if not self.depth:
            return

        def word(drive):
            if self.receiving:
                return drive[:-2]
            return drive[: self.width] + (
                drive[self.width : 2 * self.width] if drive[-3] == "1" else drive[: self.width]
            )

        last = word(rows[lo - 1].drive) if lo else "0" * len(self.wanted)
        for n, row in enumerate(rows[lo:hi], lo):
            now = word(row.drive)
            for j, (a, b) in enumerate(zip(last, now, strict=True)):
                self.wanted[j] += int(a != b)
                if self.receiving and a != b:
                    self.launches[j].append((n, 2, 15 * int(b)))
            last = now

    def observe(self, p, n, dt, value):
        self.events[self.kinds[p]] += 1
        if p in self.clocks:
            root, target = self.clocks[p]
            expected = self.controls[root]
            k = self.counts[p]
            require(
                k < len(expected) and n == expected[k] and dt == target,
                "actuator delay disagrees with extracted control",
            )
            self.counts[p] += 1
        if p in self.tracks:
            lane, j = self.tracks[p]
            edge = (n, dt - 2 * j, value)
            history = self.start[lane]
            if not j:
                history.append(edge)
            else:
                k = self.seen[p]
                require(
                    k < len(history) and history[k] == edge, "spurious or reordered corridor edge"
                )
            self.seen[p] += 1

    def result(self, cycles):
        require(
            all(self.counts[p] == len(self.controls[root]) for p, (root, _) in self.clocks.items()),
            "missing strobe edge or repeated actuator",
        )
        require(
            all(self.seen[p] == len(self.start[lane]) for p, (lane, _) in self.tracks.items()),
            "lost repeated data edge",
        )
        actual = [len(history) for history in self.start]
        require(all(a >= b for a, b in zip(actual, self.wanted, strict=True)), "lost bus state")
        if self.receiving:
            require(self.start == self.launches, "raw word or select waveform changed in transit")

        def split(values):
            n = self.width
            return [sum(values[:n]), sum(values[n : 2 * n]), sum(values[2 * n :])]

        converted = {k: self.weights.get(k, 0) * v / cycles for k, v in sorted(self.events.items())}
        return dict(
            device_activity={k: v / cycles for k, v in sorted(self.events.items())},
            estimated_calls_by_kind=converted,
            estimated_calls_without_walls_or_lock_changes=sum(converted.values()),
            strobe_activity=self.apertures,
            corridor_depth=self.depth,
            corridor_labels=["A", "I" if self.receiving else "T", "sel"],
            required_edges_per_stage=split(self.wanted),
            observed_edges_per_stage=split(actual),
            corridor_transitions=sum(self.seen.values()),
            extra_corridor_transitions=self.depth * (sum(actual) - sum(self.wanted)),
        )


def estimate(board, rows, *, warmup=32, sentinel=1, activity_audit=False):
    """Model all exposed and hidden transitions, including the 14 GT quiet window."""
    from rededa.verify import preview
    from rededa.verify.ticks import Network
    from .bridge_workload import GROUP, SAMPLE, CAPTURE

    lo, hi = warmup * GROUP, len(rows) - sentinel * GROUP
    require(0 <= lo < hi <= len(rows) and not len(rows) % GROUP, "invalid bridge sweep")
    t = _trace(board)
    e = t.network
    audit = _Activity(board, t, rows, lo, hi) if activity_audit else None
    slot = 2 * (max(e.arr.values()) + sum(t.arrivals)) + 96
    prev = "0" * len(board.inputs)
    initial = _levels(board, t, prev, "0" * len(board.outputs), "0" * len(t.front))
    drives = []
    changes = []
    words = "0" * (len(t.front) + 2 * len(t.back))
    for i, row in enumerate(rows):
        _words(board.width, row.drive, row.held, row.front)
        drives.extend(
            (1 + i * slot, p, int(bit) * 15)
            for p, bit, old in zip(board.inputs, row.drive, prev, strict=True)
            if bit != old
        )
        prev = row.drive
        after = row.front + row.held + row.held
        changes.append(int(after[::-1], 2) ^ int(words[::-1], 2))
        words = after
    last = [0] * len(rows)
    edge = [0] * len(rows)
    activity = [0] * len(rows)
    idx = {p: i for i, p in enumerate(t.front + t.back + board.outputs)}
    expected = tuple(int((r.front + r.held + r.held)[::-1], 2) for r in rows)
    q_count = len(t.front) + len(t.back)
    counts = [0, 0, 0]

    class Monitor:
        pulse_nodes = frozenset()

        def changed_at(self, network, p, value):
            i, dt = divmod(network.now - 1, slot)
            last[i] = max(last[i], dt)
            activity[i] += 1
            if audit and lo <= i < hi:
                audit.observe(p, i, dt, value)
            index = idx.get(p)
            if index is None:
                return
            mask = 1 << index
            stage = 0 if index < len(t.front) else (1 if index < q_count else 2)
            require(
                i % GROUP == (SAMPLE if not stage else CAPTURE)
                and changes[i] & mask
                and bool(expected[i] & mask) == bool(value),
                f"wrong lock/lamp edge at {i}, {p}",
            )
            changes[i] ^= mask
            if lo <= i < hi:
                counts[stage] += 1
            if stage == 2:
                edge[i] = max(edge[i], dt - (0 if value else 4))

    result = Network(
        preview.devices_for(e, initial), monitor=Monitor(), event_limit=10_000_000
    ).run(drives, slot * len(rows))
    require(
        not result["pending"]
        and not result["warning_counts"]
        and not any(changes)
        and max(last) + 14 < slot,
        "unsettled, lost edge or stalled bridge",
    )
    budgets = [max(16, d + 14) + 1 for d in last]
    path = [sum(budgets[i - CAPTURE : i]) + edge[i] for i in range(lo, hi) if edge[i]]
    count = (hi - lo) // GROUP
    return dict(
        status="PASS",
        **(audit.result(count) if audit else {}),
        cycles=count,
        blocks=len(board.blocks),
        sample_rt=t.arrivals[0],
        capture_rt=t.arrivals[1],
        max_from_setup_rt=max(path, default=0) / 2,
        mean_ticks=sum(budgets[lo:hi]) / count,
        modeled_changes=sum(activity[lo:hi]),
        mean_phase_ticks=[sum(budgets[lo + i : hi : GROUP]) / count for i in range(GROUP)],
        sample_edges=counts[0],
        commit_edges=counts[1],
        lamp_edges=counts[2],
        extra_output_edges=0,
        extra_lock_edges=0,
    )


def _fault(graph, width, kind):
    """Inject an electrical miter fault, preserving the original proof object."""
    from copy import deepcopy

    result = deepcopy(graph)
    nodes, out = result["nodes"], result["outputs"]
    if kind == "masked":
        # Leak the A arm into the I arm. The downstream OR and all visible
        # outputs are identical, so only the internal comparison can fail.
        q = out["leg1"]
        copy = len(nodes) + 1
        nodes[copy] = nodes[q]
        result["positions"][copy] = result["positions"][q]
        nodes[q] = ["OR", [copy, out["leg0"]]]
    elif kind == "sample":
        nodes[out["held0"]] = ["BUF", [out["data0"]]]
    elif kind == "commit":
        q = 2 * width
        nodes[out[f"held{q}"]] = ["BUF", [out[f"data{q}"]]]
    elif kind == "branch":
        nodes[out[f"data{4 * width}"]] = [
            "OR",
            [out[f"data{3 * width + i}"] for i in range(width - 1)],
        ]
    else:
        raise ValueError("unknown binary bridge defect")
    return result


def certify(board, folder, *, replay=False):
    """Bind every physical pin, lock equation, internal leg and negative witness."""
    from dataclasses import asdict
    from pathlib import Path
    from rededa import redproof
    from tools.weave3_micro.meter import digest
    from .lab_io import freeze

    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=True)
        require(not any(folder.iterdir()), "refusing to overwrite bridge evidence")
    graph, details = extract(board)
    reference = _reference(board.width)
    pins = dict(
        width=board.width,
        span=board.span,
        inputs=board.inputs,
        outputs=board.outputs,
        late=board.late,
    )
    freeze(folder / "geometry.json", [[*p, s] for p, s in sorted(board.blocks.items())], replay)
    freeze(folder / "pins.json", pins, replay)
    freeze(folder / "reference.json", asdict(reference), replay)
    count = 20 * board.width + 5
    mutations = {}
    claims = {}
    sources = ["geometry.json", "pins.json", "reference.json"]
    for case in ("nominal", "masked", "sample", "commit", "branch"):
        path = folder if case == "nominal" else folder / case
        if not replay:
            path.mkdir(exist_ok=True)
        exercise = graph if case == "nominal" else _fault(graph, board.width, case)
        freeze(path / "physical.json", exercise, replay)
        expected = "PROVED" if case == "nominal" else "COUNTEREXAMPLE"
        if not replay:
            report = redproof.prove(reference, exercise, path, timeout_ms=180000, lemmas=True)
            require(
                report["status"] == expected,
                f"bridge {case}: {report.get('reason', report['status'])}",
            )
        checked = redproof.replay(reference, exercise, path, timeout_ms=180000)
        require(
            checked["status"] == expected and checked["checked_bits"] == count,
            f"unobserved binary bridge defect or incomplete endpoints: {case}",
        )
        filenames = ["physical.json", "redproof.json", "redproof.trace"]
        if case == "nominal":
            claims = {
                k: checked[k]
                for k in (
                    "status",
                    "checked_bits",
                    "physical_graph_sha256",
                    "miter_sha256",
                    "reference_sha256",
                    "evidence_sha256",
                )
            }
        else:
            filenames.append("counterexample.json")
            mismatch = [row["name"] for row in checked["counterexample"]["mismatches"]]
            if case == "masked":
                require(mismatch == ["leg1"], "masked error changed a public endpoint")
            mutations[case] = dict(
                status=expected, mismatches=mismatch, evidence_sha256=checked["evidence_sha256"]
            )
        sources.extend((path / f).relative_to(folder).as_posix() for f in filenames)
    summary = dict(
        format="minechip/hybrid4-binary-bridge-1",
        width=board.width,
        blocks=len(board.blocks),
        **details,
        **claims,
        mutations=mutations,
        hashes={name: digest(folder / name) for name in sources},
    )
    return freeze(folder / "summary.json", summary, replay)


def load(folder):
    """Recover the immutable material without routing or trusting the proof graph."""
    from pathlib import Path
    from tools.weave3_micro.meter import digest
    from .lab_io import read

    folder = Path(folder)
    summary = read(folder / "summary.json")
    for name in ("geometry.json", "pins.json"):
        require(digest(folder / name) == summary["hashes"][name], f"changed bridge {name}")
    raw = read(folder / "geometry.json")
    pins = read(folder / "pins.json")
    blocks = {(x, y, z): state for x, y, z, state in raw}
    require(
        len(blocks) == len(raw) == summary["blocks"]
        and pins["width"] == summary["width"]
        and pins["span"] == summary["span"],
        "changed bridge dimensions",
    )
    board = Bridge(
        pins["width"],
        blocks,
        *(list(map(tuple, pins[k])) for k in ("inputs", "outputs", "late")),
        {},
        pins["span"],
    )
    t = _trace(board)
    for i, p in enumerate(t.front + t.back[:-1]):
        j, bit = divmod(i, board.width)
        board.probes["xtwy"[j], bit] = p
    board.probes["branch"] = t.back[-1]
    _corridor(board, t)
    return board
