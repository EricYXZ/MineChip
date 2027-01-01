"""Contact-level witnesses shared by binary and magnitude array checks.

The clock lemma uses independent, delayed samples of the external command.
It proves the physical transport equation and pulse polarity, not Java
scheduling or arbitrary-stimulus hazard freedom. The dynamic trials are
separate obligations.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from functools import lru_cache
from graphlib import TopologicalSorter

from rededa import redproof
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import digest, require

from . import byte_rf_proof, lab_io as io


class Witness:
    """Record point, bit width and exact identity of each independent equality."""

    def __init__(self, inputs, state=()):
        self.ref, self.net, self.phy = byte_rf_proof._ports(tuple(inputs), tuple(state))
        self.ref.initial_state = {}
        self.phy["initial_state"] = {}
        self.ref.next_bits, self.phy["next"] = {}, {}
        self.ports, self.observed, self.public = {}, {}, set()
        self.contacts = []
        self.sites = set()
        self.fault = None

    def tap(self, role, point, expected, actual, *, public=False):
        if isinstance(expected, int):
            expected = (expected,)
        if isinstance(actual, int):
            actual = (actual,)
        require(len(expected) == len(actual) and len(actual) in (1, 4), "invalid contact width")
        first = len(self.ports)
        for x, y in zip(expected, actual, strict=True):
            key = f"t{len(self.ports)}"
            self.ports[key] = x
            self.observed[key] = y
            if public:
                self.public.add(key)
        self.contacts.append((role, point, first, len(expected), public))
        self.sites.add(point)

    def bundle(self, *, public=False):
        keys = self.public if public else self.ports.keys()
        self.ref.outputs = {k: v for k, v in self.ports.items() if k in keys}
        physical = dict(self.phy, outputs={k: v for k, v in self.observed.items() if k in keys})
        if not self.ref.state_bits:
            physical.pop("next")
        require(len(keys) > 0 and self.ref.next_bits.keys() == self.ref.state_bits.keys()
                == self.phy["next"].keys(), "lost state or empty observation")
        return cluster_logic._reference(self.ref), physical, len(keys) + len(self.ref.state_bits)

    def prove(self, folder, replay):
        require(self.fault is None, "faulted graph cannot issue a positive receipt")
        result = byte_rf_proof._prove(folder, self.bundle(), replay)
        io.freeze(folder / "contacts.json", self.contacts, replay)
        return dict(
            **result, contacts_sha256=digest(folder / "contacts.json"),
            sites=len(self.sites), roles=dict(Counter(row[0] for row in self.contacts)),
            public_bits=len(self.public),
        )

    def counterexample(self, folder, replay):
        """A contact fault must pass the public miter and fail the expanded one."""
        require(self.fault is not None, "no physical branch fault was applied")
        if not replay:
            folder.mkdir()
        plain = byte_rf_proof._prove(folder / "public", self.bundle(public=True), replay)
        ref, physical, n = self.bundle()
        internal = folder / "internal"
        if not replay:
            internal.mkdir()
        io.freeze(internal / "reference.json", asdict(ref), replay)
        io.freeze(internal / "physical.json", physical, replay)
        io.freeze(internal / "contacts.json", self.contacts, replay)
        if not replay:
            redproof.prove(ref, physical, internal, timeout_ms=150_000, lemmas=True)
        failed = redproof.replay(ref, physical, internal, timeout_ms=150_000)
        require(
            failed["status"] == "COUNTEREXAMPLE" and failed["checked_bits"] == n
            and failed["state_bits"] == plain["free_state_bits"]
            and failed["counterexample"]["mismatches"],
            "the internal checker accepted a fault hidden from all outputs and next Q",
        )
        target = {"invert_while_locked": "write_data", "weaken_unselected_at_zero": "read_gate"}
        marked = [f"t{first}" for role, p, first, _, _ in self.contacts
                  if role == target[self.fault["kind"]] and p == self.fault["site"]]
        differences = failed["counterexample"]["mismatches"]
        require(len(marked) == len(differences) == 1
                and differences[0]["endpoint"] == "outputs"
                and differences[0]["name"] == marked[0]
                and differences[0]["rtl"] != differences[0]["physical"],
                "the counterexample did not isolate the damaged electrode")
        return io.freeze(folder / "result.json", dict(
            status="COUNTEREXAMPLE", scope="single extracted contact, logic-level fault injection",
            fault=self.fault, public=plain, checked_bits=n, files=io.hashes(internal),
        ), replay)


def clock_witness(eq, outputs, clock):
    """Rebuild both arms and every intermediate tap from raw physical delays."""
    ordering = tuple(TopologicalSorter({p: v[1] for p, v in eq.items()}).static_order())
    require(set(ordering) == set(eq) and outputs and set(outputs) <= eq.keys()
            and eq[clock][0] == "lever", "clock cone has an unregistered root")
    paths = {}
    for p in ordering:
        op, drivers, _, delay = eq[p]
        if p == clock:
            require(not drivers, "clock has an electrical predecessor")
            paths[p] = ((0, 1),)
            continue
        require(op in ("torch", "repeater", "max") and 1 <= len(drivers) <= 2
                and ((delay == 0 and op == "max") or (1 <= delay <= 4 and op != "max")),
                "non-transport element in clock arms")
        paths[p] = tuple(sorted(
            (dt + delay, -sign if op == "torch" else sign)
            for q in drivers for dt, sign in paths[q]
        ))
        require(len(paths[p]) == 1 or (len(paths[p]) == 2 and paths[p][1][0] - paths[p][0][0] == 4
                and paths[p][1][1] == -paths[p][0][1]), "not a four-RT edge detector")
    times = {paths[p] for p in outputs}
    require(len(times) == 1 and all(len(paths[p]) == 2 and paths[p][0][1] == 1
                                   for p in outputs), "wrong trigger or skewed common pulse")
    offsets = sorted({dt for rows in paths.values() for dt, _ in rows})
    proof = Witness(f"lag{k}" for k in offsets)

    @lru_cache(None)
    def actual(p, age):
        if p == clock:
            return proof.phy["inputs"][f"lag{age}"]
        op, drivers, _, delay = eq[p]
        parents = [actual(q, age + delay) for q in drivers]
        raw = parents[0] if len(parents) == 1 else proof.net.make("OR", *parents)
        return -raw if op == "torch" else raw

    for p in sorted(eq):
        (dt, sign), *tail = paths[p]
        level = proof.ref.inputs[f"lag{dt}"]
        if tail:
            level = proof.ref.make("AND", level, -proof.ref.inputs[f"lag{tail[0][0]}"])
        proof.tap("pulse" if p in outputs else "clock_arm", p, sign * level, actual(p, 0),
                  public=p in outputs)
    return proof, dict(
        contract="transport of stable command samples separated by the measured physical lags",
        leading_rt=next(iter(times))[0][0], width_rt=4, clock=clock,
        pulse_sites=sorted(outputs), delayed_samples_rt=offsets, equations_sha256=io.sha(sorted(eq.items())),
    )


class Cubes:
    """Follow gates back to their assigned pins and prove each signed subcondition.

    A word mask is a conjunction of address literals and (for a write)
    enable and pulse. At a given upstream gate the independent reference
    uses only the subset physically present there. It never uses that
    gate's observed Boolean value. Sharing is allowed only for the exact
    same literal function, including polarity.
    """

    def __init__(self, proof, eq, sources, values):
        self.proof = proof
        self.eq, self.sources, self.values = eq, sources, values
        self.seen = {}
        self.support = {}

    def visit(self, p, condition, positive, role):
        if p in self.sources:
            require(p in condition and condition[p] == positive, "wrong literal polarity or bus")
            return {p}
        op, parents, _, _ = self.eq[p]
        require(op in ("torch", "repeater", "max") and parents, "unproved selector primitive")
        if p not in self.support:
            up = positive ^ (op == "torch")
            self.support[p] = set().union(*(self.visit(q, condition, up, role) for q in parents))
        pins = self.support[p]
        require(pins <= condition.keys(), "a control is fed by a foreign operand")
        terms = [self.sources[q] if condition[q] else -self.sources[q] for q in sorted(pins)]
        expected = self.proof.ref.make("AND", *terms) if len(terms) > 1 else terms[0]
        expected = expected if positive else -expected
        if p in self.seen:
            require(self.seen[p] == expected, "a control branch is shared across incompatible grants")
        else:
            self.seen[p] = expected
            actual = self.values[p]
            if isinstance(actual, tuple):
                expected = (expected,) * len(actual)
            self.proof.tap(role, p, expected, actual)
        return pins

    def bind(self, p, condition, positive, role):
        require(self.visit(p, condition, positive, role) == condition.keys(),
                "an address bit, enable or pulse was omitted")


def selector(pins, code):
    return {p: bool(code >> i & 1) for i, p in enumerate(pins)}


def expected_merge(proof, rows, selected):
    """Disjunction is exact for disjoint address codes, including the unused code."""
    require(rows, "empty read contribution")
    words = [selected[i] for i in sorted(rows)]
    if len(words) == 1:
        return words[0]
    return tuple(proof.ref.make("OR", *column) for column in zip(*words, strict=True))


def collector(proof, eq, values, root, leaves, selected, *, binary):
    """Backtrace to physical read gates and prove each partial bus before the next merge."""
    visited = {}
    merges = []

    def walk(p):
        if p in leaves:
            return {leaves[p]}
        require(p not in visited, "shared or recursive read collector")
        op, parents, arg, _ = eq[p]
        require(parents and (
            (binary and op == "repeater") or
            (not binary and (op == "max" or (op == "compare" and len(parents) == 1 and arg < 0)))
        ), "unproved transformation in read collector")
        visited[p] = True
        partial = [walk(q) for q in parents]
        rows = set().union(*partial)
        require(sum(map(len, partial)) == len(rows), "two arms claim the same row")
        if len(parents) > 1:
            merges.append((p, [sorted(group) for group in partial]))
        expected = expected_merge(proof, rows, selected)
        actual = (values[p],) if binary else values[p]
        proof.tap("read_merge" if len(parents) > 1 else "read_transport", p, expected, actual)
        return rows

    require(walk(root) == set(selected) == set(leaves.values()) and len(leaves) == len(selected)
            and merges, "a physical row or branch of the read tree is missing")
    return merges


def window_witness(eq, pulse, controls, leading, targets):
    """Timed transport under stable write address, data and write enables.

    The cut is discharged by clock_witness. For every sampled time use
    independent raw external clock levels, not an asserted ideal pulse.
    A widened data gate is the union of two shifted 4-RT intervals.
    """
    require(pulse not in controls and targets and len({row[0] for row in targets}) == len(targets),
            "aliased clock and address controls")

    @lru_cache(None)
    def arrival(p):
        if p == pulse:
            return {leading}
        if p in controls:
            return set()
        op, parents, _, dt = eq[p]
        require(op in ("repeater", "torch", "max") and parents, "foreign source in write window")
        return {d + dt for q in parents for d in arrival(q)}

    offsets = set()
    for p, _, _, _, times in targets:
        require(times and set(times) == arrival(p), "write gate differs from its physical phase")
        offsets.update(d + flank for d in times for flank in (0, 4))
    keys = [f"enable{i}" for i in range(len(controls))]
    proof = Witness([*keys, *(f"clock{age}" for age in sorted(offsets))])
    netpins = dict(zip(controls, (proof.phy["inputs"][k] for k in keys), strict=True))
    refpins = dict(zip(controls, (proof.ref.inputs[k] for k in keys), strict=True))

    def event(g, inputs, delay):
        return g.make("AND", inputs[f"clock{delay}"], -inputs[f"clock{delay+4}"])

    @lru_cache(None)
    def timed(p, age):
        if p == pulse:
            return event(proof.net, proof.phy["inputs"], age + leading)
        if p in controls:
            return netpins[p]
        op, parents, _, dt = eq[p]
        signals = [timed(q, age + dt if arrival(q) else 0) for q in parents]
        raw = signals[0] if len(signals) == 1 else proof.net.make("OR", *signals)
        return -raw if op == "torch" else raw

    for p, role, select, polarity, times in targets:
        terms = [refpins[q] if bit else -refpins[q] for q, bit in select.items()]
        samples = [event(proof.ref, proof.ref.inputs, t) for t in times]
        trigger = samples[0] if len(samples) == 1 else proof.ref.make("OR", *samples)
        active = proof.ref.make("AND", trigger, *terms)
        proof.tap(role, p, active if polarity else -active, timed(p, 0), public=True)
    return proof, dict(
        boundary="stable write address and enables over the physical propagation interval",
        delayed_raw_clock_samples_rt=sorted(offsets), gates=len(targets),
        contacts=[(p, tag, sorted(terms.items()), sign, dt) for p, tag, terms, sign, dt in targets],
    )
