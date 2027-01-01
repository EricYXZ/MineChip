"""Retiming on a physical 1R1W read cone, without changing its interface.

The claim is deliberately bounded to one simultaneous address transaction
from a settled state, without a concurrent write. Disturb a pin later and
the real combinational memory is required to show the intermediate word.
No particular address, bit order, row pitch or logical name enters the
timing transform. Inputs are identified by connectivity from the outlets.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from types import SimpleNamespace

from rededa import logic, lvs, rtl
from rededa.export import anvil
from rededa.pnr import near_bank_lvs
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import require

from . import bank_guard, byte_rf_proof, lab_io as io


@dataclass
class View:
    master: object
    e: object
    phy: object
    inputs: tuple
    outputs: tuple
    q: tuple
    address: tuple
    graph: dict
    order: tuple
    successors: dict
    timing: object


def _timing(e, order, graph, address, outputs):
    """Intervals per native launch point. A freely held Q has no timed edge."""
    arrivals = {}
    dynamic = {}
    conflicts = []
    for p in order:
        if p in address:
            arrivals[p] = {p: (0, 0)}
            dynamic[p] = (0, 0)
            continue
        if p in e.qpins:
            arrivals[p] = {}
            continue
        require(
            e.kind(p) in lvs.TORCH | {"repeater"}
            and p not in e.locks
            and 1 <= e.delay[p] <= 4
            and graph[p],
            "read cone contains memory, a hidden actuator, or a non-Boolean gate",
        )
        paths = {}
        for parent in graph[p]:
            for pin, (a, b) in arrivals[parent].items():
                lo, hi = paths.get(pin, (a, b))
                paths[pin] = min(a, lo), max(b, hi)
        if paths:
            lo = min(r[0] for r in paths.values())
            hi = max(r[1] for r in paths.values())
            dynamic[p] = (lo + e.delay[p], hi + e.delay[p])
            if lo != hi:
                conflicts.append((p, lo, hi))
        arrivals[p] = {pin: (lo + e.delay[p], hi + e.delay[p]) for pin, (lo, hi) in paths.items()}
    proposed = {}
    for p in outputs:
        target = arrivals[p]
        require(target.keys() == set(address), "an output lacks a read address input")
        require(
            all(a == b for a, b in target.values()),
            "one pin reaches the same bitline with inconsistent polarity or row timing",
        )
        last = max(b for a, b in target.values())
        for pin, (_, b) in target.items():
            require(
                proposed.setdefault(pin, last - b) == last - b,
                "different columns need conflicting pin offsets",
            )
    return SimpleNamespace(
        arrivals=arrivals,
        dynamic=dynamic,
        skew=conflicts,
        correction=proposed,
        critical=max(dynamic[p][1] for p in outputs),
    )


def inspect(master):
    """Use the physical Q cuts and true gate drivers of the unmodified extractor."""
    e, phy = near_bank_lvs._probe(master)
    spec = master.spec
    outputs = tuple(e.outputs[k] for k in master.outputs)
    q = tuple(e.reg[k]["q"] for k in master.registers)
    require(
        len(set(outputs)) == len(outputs) == spec.width
        and len(set(q)) == len(q) == spec.width * len(spec.rows)
        and set(q) == set(e.qpins) == e.locks.keys(),
        "aliased register or outlet",
    )
    graph = {}
    todo = list(outputs)
    while todo:
        p = todo.pop()
        if p in graph:
            continue
        parents = graph[p] = tuple(e.inputs_by_device[p])
        todo.extend(parents)
    require(set(q) <= graph.keys(), "hidden, unobserved, or extra row")
    pins = {name: p for p, name in e.inputs.items()}
    declared = tuple(pins[name] for name in master.inputs)
    address = tuple(p for p in declared if p in graph)
    n, g, w = spec.addr_bits, spec.groups, spec.width
    require(
        len(address) == n
        and len(set(declared)) == len(declared) == w + 2 * n + g + 1
        and declared[-1] == pins[e.clock]
        and address == declared[g + n + w : -1],
        "ports disagree with actual read support",
    )
    public = (
        *declared[g + n : g + n + w],
        *declared[g : g + n],
        *address,
        *declared[:g],
        declared[-1],
    )
    successors = defaultdict(list)
    for p, parents in e.inputs_by_device.items():
        for parent in parents:
            successors[parent].append(p)
    order = tuple(p for p in e.order if p in graph)
    require(len(order) == len(graph), "read cone omitted a physical driver")
    analysis = _timing(e, order, graph, address, outputs)
    require(
        all(set(successors[p]) <= graph.keys() for p in analysis.dynamic)
        and not set(analysis.dynamic).intersection(e.locks.values())
        and not set(analysis.dynamic).intersection(cell["d"] for cell in e.reg.values()),
        "read pin also modulates data or a write aperture",
    )
    return View(
        master,
        e,
        phy,
        public,
        outputs,
        q,
        address,
        graph,
        order,
        {p: tuple(sorted(successors[p])) for p in order},
        analysis,
    )


def edits(view):
    """Consume existing delay headroom before fan-in, then pay all sibling paths equally."""
    result = {}
    owner = {}
    for source in view.address:
        pending = [(source, view.timing.correction[source])]
        while pending:
            p, left = pending.pop()
            if not left:
                continue
            if p in owner:
                require(owner[p] == (source, left), "conflicting arrival at a shared branch")
                continue
            owner[p] = source, left
            require(
                set(view.timing.arrivals[p]) == {source}
                and (p == source or len(view.graph[p]) == 1),
                "insufficient physical slack before the first address join",
            )
            if view.e.kind(p) == "repeater":
                require(p not in view.e.locks and p not in view.outputs, "output or lock retiming")
                old = view.e.delay[p]
                amount = min(left, 4 - old)
                if amount:
                    result[p] = old, old + amount
                    left -= amount
            if left:
                require(view.successors[p], "address branch ends before compensation")
                pending.extend((child, left) for child in view.successors[p])
    return result


def apply(master, changes):
    """Create a separate image. Neither a support nor the output load may move."""
    new = copy(master)
    new.blocks = dict(master.blocks)
    for point, (old, value) in changes.items():
        kind, props = anvil._parse(new.blocks[point])
        require(
            kind == "repeater"
            and int(props.get("delay", "1")) == old
            and type(value) is int
            and old < value <= 4,
            "foreign delay edit",
        )
        # Preserve the exact command text apart from this knob. Serializing
        # the whole state would materialize unrelated default properties.
        raw = new.blocks[point]
        if "delay" in props:
            require(raw.count(f"delay={old}") == 1, "ambiguous original delay")
            raw = raw.replace(f"delay={old}", f"delay={value}")
        else:
            require("[" in raw and old == 1, "missing facing or unknown default")
            raw = raw.replace("[", f"[delay={value},", 1)
        new.blocks[point] = raw
    return new


def _stats(view):
    return dict(
        address_arrivals_rt=[
            [p, [view.timing.arrivals[p][a] for a in view.address]] for p in view.outputs
        ],
        address_to_output_rt=view.timing.critical,
        sites=len(view.graph),
        moving_devices=len(view.timing.dynamic) - len(view.address),
        skewed_devices=len(view.timing.skew),
        first_skew=view.timing.skew[:4],
        suggested_rt=[view.timing.correction[p] for p in view.address],
        physical_sha256=io.sha(sorted(view.e.b.items())),
        graph_sha256=io.sha(sorted((p, view.e.kind(p), ps) for p, ps in view.graph.items())),
        timing_sha256=io.sha(sorted(view.timing.dynamic.items())),
        registers=len(view.q),
        bare_blocks=len(view.master.blocks),
        limits=bank_guard.metrics(view.master, (view.e, view.phy)),
    )


def validate(before, after):
    changes = edits(before)
    require(
        (before.inputs, before.outputs, before.q, before.graph)
        == (after.inputs, after.outputs, after.q, after.graph)
        and before.e.locks == after.e.locks
        and before.e.qpins == after.e.qpins
        and before.e.b.keys() == after.e.b.keys()
        and after.master.blocks == apply(before.master, changes).blocks,
        "unrelated material, state, or pin change",
    )
    require(
        not after.timing.skew and not any(after.timing.correction.values()),
        "an actual read driver still has two arrival times",
    )
    require(
        before.timing.critical == after.timing.critical,
        "critical arrival changed instead of consuming slack",
    )
    for p in before.outputs:
        require(
            before.timing.dynamic[p][1] == after.timing.dynamic[p][1],
            "slower outlet or a hidden retiming stage",
        )
    for p, (old, value) in changes.items():
        require(
            before.e.delay[p] == old
            and after.e.delay[p] == value
            and after.e.kind(p) == "repeater"
            and p in after.timing.dynamic,
            "requested delay is absent from extracted material",
        )
    a, b = _stats(before), _stats(after)
    for k in (
        "blocks",
        "volume",
        "projected_area",
        "q_bits",
        "devices",
        "write_rt",
        "setup_rt",
        "hold_rt",
        "read_rt",
        "address_read_rt",
        "data_rt",
        "control_rt",
    ):
        require(a["limits"][k] == b["limits"][k], f"retiming changed the {k} contract")
    return dict(
        format="minechip/asynchronous-address-delay-1",
        scored=False,
        admission="DEFER",
        original=a,
        candidate=b,
        added_blocks=0,
        added_inputs=0,
        added_state=0,
        edits=[[p, *d] for p, d in sorted(changes.items())],
        delay_increments=dict(Counter(b - a for a, b in changes.values())),
        transaction="one settled address change at a single GT, free stable physical Q",
        unrestricted_skew=False,
    )


def balance(master):
    before = inspect(master)
    after = inspect(apply(master, edits(before)))
    return before, after, validate(before, after)


def _miter(view):
    """Separate arbitrary-Q read, next-state and opening equations for every real bit."""
    g = rtl.Graph()
    e, spec = view.e, view.master.spec
    net = view.phy.graph
    names = [e.inputs[p] for p in view.inputs]
    require(
        names[-1] == e.clock and set(names[:-1]) == net["inputs"].keys(),
        "wrong external control list",
    )
    g.clock = e.clock
    g.inputs = {k: g.make("IN", k) for k in names[:-1]}
    state = [e.qpins[p] for p in view.q]
    g.state_bits = {k: g.make("IN", k) for k in state}
    g.initial_state = {}
    g.next_bits, g.outputs = {}, {}
    op = logic.Logic(g, "ripple")
    data = list(g.inputs.values())
    w, n = spec.width, spec.addr_bits
    wa, ra, en = data[w : w + n], data[w + n : w + 2 * n], data[w + 2 * n :]
    require(len(en) == spec.groups and not w % len(en), "unequal physical mask groups")

    def select(pins, r):
        return g.make("AND", *(v if r >> i & 1 else -v for i, v in enumerate(pins)))

    actual = dict(net["outputs"])
    terms = [[] for _ in range(w)]
    for i, name in enumerate(state):
        r, j = divmod(i, w)
        q = g.state_bits[name]
        code = spec.rows[r]
        gate = g.make("AND", select(wa, code), en[j // (w // len(en))])
        g.next_bits[name] = op.choose(gate, (data[j],), (q,))[0]
        terms[j].append(g.make("AND", select(ra, code), q))
        key = f"aperture-{i}"
        require(key not in net["outputs"], "aliased opening endpoint")
        g.outputs[key] = gate
        actual[key] = net["write_enable"][name]
    g.outputs.update({k: g.make("OR", *terms[i]) for i, k in enumerate(view.master.outputs)})
    require(g.outputs.keys() == actual.keys(), "incomplete physical endpoint coverage")
    return cluster_logic._reference(g), dict(net, outputs=actual), 2 * len(view.q) + w


def gate_lemma(view):
    """Check each supported local transfer at every simultaneous input order.

    The induction starts with held independent Q and one update per changed
    address pin. For each receiver all nonconstant parents have one common
    arrival GT. The receiver therefore sees a transition tested below.
    Rechecking the physical repeater rule matters: a short positive pulse
    can survive even if its source vanishes before its scheduled update.
    """
    from itertools import permutations, product
    from rededa.verify import ticks

    require(not view.timing.skew, "staggered inputs invalidate atomic propagation")
    signatures = Counter()
    for p in view.timing.dynamic.keys() - set(view.address):
        kind = "torch" if view.e.kind(p) in lvs.TORCH else "repeater"
        signatures[kind, view.e.delay[p], len(view.graph[p])] += 1
    cases = []
    for (kind, delay, n), count in sorted(signatures.items()):
        require(1 <= n <= 4, "unsupported physical read fan-in")
        trials = 0
        for entries in product(range(2), repeat=2 * n):
            a, b = entries[:n], entries[n:]
            low = 15 * int(any(a) != (kind == "torch"))
            high = 15 * int(any(b) != (kind == "torch"))
            changed = tuple(i for i in range(n) if a[i] != b[i])
            for order in permutations(changed):
                for priority in (False, True) if kind == "repeater" else (False,):
                    devices = {
                        i: ticks.Device("source", initial=15 * bit) for i, bit in enumerate(a)
                    }
                    devices[n] = ticks.Device(
                        kind, tuple(range(n)), delay_rt=delay, initial=low, prioritize=priority
                    )
                    events = []

                    class Watch:
                        pulse_nodes = frozenset()

                        def changed_at(self, net, p, value):
                            if p == n:
                                events.append((net.now, value))

                    engine = ticks.Network(devices, monitor=Watch(), trace_limit=2)
                    raw = engine.run([(1, i, 15 * b[i]) for i in order], 1 + 6 * delay)
                    expected = [] if low == high else [(1 + 2 * delay, high)]
                    require(
                        events == expected and not raw["pending"] and not raw["warning_counts"],
                        "same-GT gate transfer yielded a hidden pulse",
                    )
                    trials += 1
        cases.append(dict(kind=kind, delay_rt=delay, fanin=n, receivers=count, cases=trials))
    return dict(
        status="CHECKED",
        model="extracted scheduled Boolean devices",
        families=cases,
        free_stable_state_bits=len(view.q),
        single_gt_address_pins=len(view.address),
        checked_receivers=sum(signatures.values()),
        sub_gt_solid_power_claim=False,
        includes_skewed_launch=False,
        includes_simultaneous_write=False,
    )


def certify(folder, view, *, replay=False):
    proof = byte_rf_proof._prove(folder, _miter(view), replay)
    require(
        proof["free_state_bits"] == len(view.q) and proof["free_inputs"] == len(view.inputs) - 1,
        "physical proof constrained a register or public input",
    )
    return dict(proof=proof, simultaneous_read=gate_lemma(view))
