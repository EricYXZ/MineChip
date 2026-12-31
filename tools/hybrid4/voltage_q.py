"""Passive, typed Q on a real comparator feedback ring, independent of RTL names.

Four fresh RedProof sources encode the *one* physical 0..15 amplitude. Only
the feedback rear input sees old Q. Reading this boundary adds no blocks,
clocked replicas or ADC. Ordinary receiver locks remain separate state.
The proof concerns one settled phase, not a whole CPU clock or a timing win.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from random import Random

from rededa import logic, rtl
from rededa.export import anvil
from tools.weave3_micro.meter import require

from . import mem_extract, mem_proof
from .proof import _blast, _entry, _ports


@dataclass(frozen=True)
class Site:
    row: int
    lane: int
    comparator: tuple
    feedback: tuple
    bit_slots: tuple
    loop: tuple


def extract(e):
    """Bind one passive OutputSignal to each distinct, fully retained SCC."""
    result = []
    occupied = set()
    require(
        set(e.cells) == {(r, j) for r in range(e.depth) for j in range(e.lanes)},
        "incomplete strength state",
    )
    for (r, j), c in sorted(e.cells.items()):
        require(
            not occupied.intersection(c.loop) and c == mem_extract.latch(e.eq, c.loop),
            "overlapping or changed storage loop",
        )
        occupied.update(c.loop)
        p = c.retained
        while e.eq[p][0] == "max" and len(e.eq[p][1]) == 1:
            (p,) = e.eq[p][1]
        op, parents, arg, delay = e.eq[p]
        kind, attrs = anvil._parse(e.blocks[p])
        require(
            p in c.loop
            and p in e.comparators
            and op == "compare"
            and len(parents) == 1
            and arg < 0
            and delay == 1
            and kind == "comparator"
            and attrs.get("mode", "compare") == "compare",
            "retained Q must have an unmodified comparator entity",
        )
        require(
            e.cuts.get(c.feedback) == (r, j)
            and e.eq[c.feedback][1] == (c.retained, *e.deps[c.feedback])
            and e.probes["q", r, j] == c.junction,
            "Q cut is not the retained rear edge",
        )
        i = r * e.width + 4 * j
        result.append(Site(r, j, p, c.feedback, tuple(range(i, i + 4)), tuple(sorted(c.loop))))
    require(
        len(e.cuts) == len(result) == len({s.comparator for s in result})
        and not occupied.intersection(e.locks),
        "aliased storage site or receiver",
    )
    return tuple(result)


def manifest(e, sites):
    require(
        all(
            isinstance(s, Site)
            and type(s.row) is int
            and type(s.lane) is int
            and all(type(i) is int for i in s.bit_slots)
            and all(type(i) is int for p in (s.comparator, s.feedback, *s.loop) for i in p)
            for s in sites
        )
        and tuple(sites) == extract(e),
        "voltage site or logical bit order mismatch",
    )
    return dict(
        format="minechip/voltage-q-1",
        contacts_sha256=e.digest,
        state_bits=4 * len(sites),
        receiver_bits=len(e.locks),
        source="comparator.OutputSignal",
        order="lsb-first",
        added_blocks=0,
        sites=[asdict(s) for s in sites],
    )


def decode(sites, levels):
    """Electrical boundary for a sampled image. Do not use powered blockstate."""
    bits = [None] * (4 * len(sites))
    used = set()
    for s in sites:
        v = levels.get(s.comparator)
        require(
            type(v) is int and 0 <= v <= 15 and s.comparator not in used,
            "missing, aliased or out of range OutputSignal",
        )
        used.add(s.comparator)
        require(len(s.bit_slots) == 4, "four bits required per comparator")
        for i, k in enumerate(s.bit_slots):
            require(
                type(k) is int and 0 <= k < len(bits) and bits[k] is None,
                "missing or duplicated state bit",
            )
            bits[k] = (v >> i) & 1
    require(all(v is not None for v in bits), "unbound state")
    return tuple(bits)


def sample_state(sites, levels, labels):
    """Expose the decoded bits in an arbitrary independently bound Q order."""
    labels = tuple(labels)
    require(
        len(labels) == len(set(labels)) == 4 * len(sites), "missing or duplicated logical Q label"
    )
    return dict(zip(labels, decode(sites, levels), strict=True))


def raw_bits(e, words):
    return tuple((v >> i) & 1 for v in words for i in range(e.width))


def exercise(e, sites):
    """All amplitudes at every ring, then every independently toggled Q slot."""
    manifest(e, sites)
    idle, held = "0" * len(e.inputs), "0" * len(e.outputs)
    samples = []
    for value in range(16):
        words = tuple(
            sum(((value + 3 * j + r) % 16) << (4 * j) for j in range(e.lanes))
            for r in range(e.depth)
        )
        levels = e.levels(idle, held, words)
        require(
            decode(sites, levels) == raw_bits(e, words), "amplitude does not encode the parked Q"
        )
        samples.append([levels[s.comparator] for s in sites])
    require(
        all(set(column) == set(range(16)) for column in zip(*samples, strict=True)),
        "incomplete per-site 4-bit coverage",
    )
    # Decoding basis vectors is a wire-order test. The proof separately treats
    # every source as free, including simultaneous multi-site combinations.
    zero = {s.comparator: 0 for s in sites}
    for index in range(4 * len(sites)):
        levels = zero.copy()
        levels[sites[index // 4].comparator] = 1 << (index % 4)
        bits = decode(sites, levels)
        require(sum(bits) == 1 and bits[index], "cross-coupled symbolic Q bit")
    return dict(samples=samples, levels_per_site=16, independent_basis=4 * len(sites))


def _rename(gold, physical, seed):
    """Change every symbolic spelling independently of the physical registry."""
    labels = [*gold.inputs, *gold.state, *gold.outputs]
    if gold.clock is not None:
        labels.append(gold.clock)
    require(len(labels) == len(set(labels)), "ambiguous symbolic interface")
    names = [f"n{k:x}" for k in range(len(labels))]
    Random(seed).shuffle(names)
    table = dict(zip(labels, names, strict=True))
    table[None] = None

    def swap(row):
        return {table[k]: v for k, v in row.items()}

    fields = ("inputs", "outputs", "state", "initial_state")
    gold = replace(
        gold,
        **{k: swap(getattr(gold, k)) for k in fields},
        next_state=swap(gold.next_state),
        clock=table[gold.clock],
    )
    physical = {
        **physical,
        **{k: swap(physical[k]) for k in (*fields, "next") if k in physical},
        "clock": table[physical.get("clock")],
    }
    return gold, physical


def miter(e, sites, *, seed=None, split_adc=False):
    """Use real masks, read buses and ADC endpoints as well as all Q samples."""
    manifest(e, sites)
    gold, terms = mem_proof._reference(e, adc=not split_adc)
    points = mem_proof._points(e, adc=not split_adc)
    require(terms.keys() == points.keys(), "missing or foreign internal goal")
    inputs, q, held = mem_proof._names(e)
    g = rtl.Graph()
    gates = logic.Logic(g, "ripple")
    pins = _entry(g, "IN", inputs)
    state = _entry(g, "STATE", [*q, *held])
    saved = dict(zip(e.locks, (state[k] for k in held), strict=True))
    before = {s.feedback: tuple(state[q[k]] for k in s.bit_slots) for s in sites}
    require(
        len(set(state.values())) == len(state) == len(gold.state)
        and len(set(gold.state.values())) == len(gold.state)
        and set(before) == set(e.cuts),
        "not all Q and capture sources are free",
    )
    values = {p: (v,) * 4 for p, v in zip(e.inputs, pins.values(), strict=True)}
    for p in e.order:
        if p in values:
            continue
        op, _, arg, _ = e.eq[p]
        rows = [values[src] for src in e.deps[p]]
        if p in before:
            rows.insert(0, before[p])
        values[p] = _blast(g, gates, op, rows, arg, saved.get(p))
    raw = [gates.fold("OR", values[eq[1][0]]) for eq in e.locks.values()]
    locks = [gates.fold("OR", values[eq[1][1]]) for eq in e.locks.values()]
    lights = [values[p][0] for p in e.outputs]
    ports = _ports({k: values[p] for k, p in points.items()}, raw, locks, lights)
    after = {}
    observed = {}
    for site in sites:
        for k, v in zip(site.bit_slots, values[site.comparator], strict=True):
            name = f"level{k}"
            require(name not in ports and name not in gold.outputs, "duplicate Q sample goal")
            observed[name] = gold.next_state[q[k]]
            ports[name] = after[q[k]] = v
    after.update(zip(held, (values[p][0] for p in e.locks), strict=True))
    gold = replace(gold, outputs={**gold.outputs, **observed})
    require(set(after) == set(state) and len(observed) == len(q), "missing Q next-state goal")
    physical = dict(
        inputs=pins,
        outputs=ports,
        nodes=g.nodes,
        clock=gold.clock,
        state=state,
        next=after,
        initial_state=dict.fromkeys(state, 0),
    )
    if seed is not None:
        gold, physical = _rename(gold, physical, seed)
    checked = e.width * e.depth * 2 + 4 * len(e.outputs) + 4 * len(points)
    require(len(gold.outputs) + len(gold.state) == checked, "wrong endpoint inventory")
    return gold, physical, checked


def converter(e, *, seed=None):
    """Universal ADC lemma at the proved strength buses, as in the M2 campaign."""
    from .mem_verify_faults import _converter_miter

    ref, net, bits, contacts = _converter_miter(e)
    require(
        len(ref.inputs) == 4 * len(contacts) == 4 * e.lanes * e.reads
        and all(e.probes["bus", *key] == p for key, p in contacts),
        "ADC proof did not use exactly the proved free bus inputs",
    )
    if seed is not None:
        ref, net = _rename(ref, net, seed)
    return ref, net, bits


def encoding_miter(e, sites, *, powered=False):
    """Test exactly the old-state representation, before applying an edge.

    The deliberate fault treats a comparator's powered flag as all four
    state bits. A counterexample must use a non-binary, freely chosen Q.
    """
    from rededa.verify.gold import Reference

    manifest(e, sites)
    q = mem_proof._names(e)[1]
    order = {name: i + 1 for i, name in enumerate(q)}
    g = rtl.Graph()
    state = _entry(g, "STATE", q)
    outputs = {}
    reference = {}
    for s in sites:
        raw = tuple(state[q[i]] for i in s.bit_slots)
        sample = (g.make("OR", *raw),) * 4 if powered else raw
        for i, observed in zip(s.bit_slots, sample, strict=True):
            reference[f"s{i}"] = order[q[i]]
            outputs[f"s{i}"] = observed
    gold = Reference(
        inputs={},
        outputs=reference,
        state=order,
        next_state=dict(order),
        clock=mem_proof._CLOCK,
        gates=[],
        source_digest=e.digest,
        tool="passive Q identity",
        alias_matches={},
        initial_state=dict.fromkeys(order, 0),
    )
    physical = dict(
        inputs={},
        outputs=outputs,
        state=state,
        next=dict(state),
        nodes=g.nodes,
        clock=gold.clock,
        initial_state=dict.fromkeys(state, 0),
    )
    return gold, physical, 2 * len(q)
