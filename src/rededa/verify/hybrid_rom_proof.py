"""Open-content induction on extracted ROM cells and their receiving ADCs.

Each row stage has an unrestricted incoming bus, an unrestricted four-bit
program digit and an independent selector.  The extraction proves that the
outgoing conductor of each stage is the *only* preceding bus contact of its
successor.  The digitizer is separately proved for any final bus value.
This also covers simultaneous selection and masked-off, all-zero words.
"""

from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from .. import logic, rtl
from ..synth.cluster_logic import _reference
from . import redproof
from .hex import _logic
from .hybrid_rom import _check, _canonical

_ZERO = (-1,) * 4


def _sha(data):
    return sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _emit(path, data, replay):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if not replay:
        with path.open("xb") as f:
            f.write(raw)
    _check(
        not path.is_symlink() and path.read_bytes() == raw,
        None,
        "changed strength evidence " + path.name,
    )
    return sha256(raw).hexdigest()


def _pins(m):
    names = []
    for c in m.channels:
        j = c.bits[0] // 4
        for i in range(m.depth):
            names.extend(f"d{j}_{i}_{bit}" for bit in range(4))
            names.append(f"s{j}_{i}")
            if i:
                names.extend(f"b{j}_{i}_{bit}" for bit in range(4))
        names.extend(f"adc{j}_{bit}" for bit in range(4))
    return names


def _ports(terms):
    return {
        f"probe{n}_{k}": bit
        for n, key in enumerate(sorted(terms, key=repr))
        for k, bit in enumerate(terms[key])
    }


def _row(pins, j, i):
    digit = tuple(pins[f"d{j}_{i}_{b}"] for b in range(4))
    prior = tuple(pins[f"b{j}_{i}_{b}"] for b in range(4)) if i else _ZERO
    return digit, pins[f"s{j}_{i}"], prior


def _gold(m):
    g = rtl.Graph()
    g.inputs = {key: g.make("IN", key) for key in _pins(m)}
    arithmetic = logic.Logic(g, "ripple")
    terms = {}
    for c in m.channels:
        j = c.bits[0] // 4
        for i in range(m.depth):
            digit, active, prior = _row(g.inputs, j, i)
            # For complements greater than 8 use 15 minus the digit.
            # Complement 7 has no stable composter and is represented by 8-1.
            large = arithmetic.less(digit, logic.const(7, 4))
            seven = g.make("AND", digit[3], -digit[2], -digit[1], -digit[0])
            reference = tuple(-v for v in digit)
            high = arithmetic.choose(
                large, logic.const(15, 4), arithmetic.choose(seven, logic.const(8, 4), reference)
            )
            low = arithmetic.choose(large, digit, (seven, -1, -1, -1))
            masked = tuple(g.make("AND", active, bit) for bit in digit)
            previous_is_larger = arithmetic.less(masked, prior)
            merged = arithmetic.choose(previous_is_larger, prior, masked)
            values = dict(
                select=(active,) * 4,
                hi=high,
                lo=low,
                sense=low,
                reference=reference,
                mask=masked,
                prior=prior,
                merge=merged,
            )
            terms.update({(j, i, role): value for role, value in values.items()})
        bus = tuple(g.inputs[f"adc{j}_{bit}"] for bit in range(4))
        if m.direct_bus:
            # The row induction proves the actual shared collector. Both
            # receiver legs then see the same arbitrary ADC input.
            terms[j, "bus"] = terms[j, m.depth - 1, "merge"]
            for i in range(2):
                terms[j, i, "entry"] = bus
        else:
            terms[j, "bus"] = bus
        for k in (1, 2, 3):
            weight = 1 << k
            level = bus[: k + 1] + (-1,) * (3 - k)
            diff = g.add([*logic.const(weight, 4), -1], [*level, -1], sub=True)
            terms[j, weight, "threshold"] = tuple(g.make("AND", -diff[4], bit) for bit in diff[:4])
            terms[j, weight, "restore"] = (-bus[k],) * 4
            for step in range(1, len(m.restore_chains[j, weight])):
                terms[j, weight, "restore", step] = (-bus[k],) * 4
            terms[j, weight, "correction"] = tuple(bus[k] if b == k else -1 for b in range(4))
            terms[j, weight, "residue"] = bus[:k] + (-1,) * (4 - k)
        for k in range(4):
            terms[j, k, "output"] = (bus[k],) * 4
    _check(terms.keys() == m.points.keys(), None, "unbound ROM proof terminal")
    g.outputs = _ports(terms)
    return _reference(g)


def _open_pair(g, digit):
    """Enumerate every legal material pair directly at the two physical contacts."""
    rows = [
        g.make("AND", *(x if value >> b & 1 else -x for b, x in enumerate(digit)))
        for value in range(16)
    ]
    return tuple(
        tuple(
            g.make(
                "OR",
                *(row for value, row in enumerate(rows) if _canonical(15 - value)[field] >> b & 1),
            )
            for b in range(4)
        )
        for field in (0, 1)
    )


def _physical(m):
    g = rtl.Graph()
    inputs = {}
    for key in _pins(m):
        n = len(g.nodes) + 1
        g.nodes[n] = ("IN", ())
        inputs[key] = n
    arithmetic = logic.Logic(g, "ripple")
    values = {}
    cuts = {}
    for c in m.channels:
        j = c.bits[0] // 4
        for i, cell in enumerate(c.rows):
            digit, active, prior = _row(inputs, j, i)
            values[cell.hi], values[cell.lo] = _open_pair(g, digit)
            values[cell.select] = (active,) * 4
            if i:
                p = m.points[j, i, "prior"]
                (cut,) = m.eq[p][1]
                _check(cut == m.points[j, i - 1, "merge"], p, "wrong incoming word boundary")
                cuts[p] = (cut, prior)
        word = tuple(inputs[f"adc{j}_{k}"] for k in range(4))
        if m.direct_bus:
            origin = m.points[j, m.depth - 1, "merge"]
            ends = {m.points[j, i, "entry"] for i in range(2)}
            _check(origin == c.bus and m.fanout[origin] == ends and len(ends) == 2,
                   origin, "unbound receiver leg after final merge")
            for p in sorted(ends):
                cuts[p] = (origin, word)
        else:
            (tail,) = m.eq[c.bus][1]
            (origin,) = m.eq[tail][1]
            _check(origin == m.points[j, m.depth - 1, "merge"], tail, "missing final word transfer")
            cuts[tail] = (origin, word)
    for p in m.order:
        if p in values:
            continue
        op, parents, arg, _ = m.eq[p]
        if p in cuts:
            parent, word = cuts[p]
            _check(parents == (parent,) and op == "compare", p, "invalid transfer cut")
            args = [word]
        else:
            args = [values[q] for q in parents]
        if op in ("compare", "max") and len(args) == 1:
            values[p] = args[0]
        else:
            values[p] = _logic(op, args, arg, arithmetic)
    out = _ports({k: values[p] for k, p in m.points.items()})
    return dict(inputs=inputs, nodes=g.nodes, outputs=out), cuts


def miter(model):
    gold = _gold(model)
    net, cuts = _physical(model)
    return gold, net, cuts


def _integer(m):
    """Re-evaluate each installed row and all sixteen independent ADC levels."""
    digest = sha256()
    for row in range(m.depth):
        levels = m.levels(
            {cell.select: row == i for c in m.channels for i, cell in enumerate(c.rows)}
        )
        for c in m.channels:
            digital = sum((levels[p] > 0) << k for k, p in enumerate(c.out))
            expected = c.rows[row].digit
            _check(levels[c.bus] == digital == expected, c.bus, "wrong programmed ROM word")
            for i, cell in enumerate(c.rows):
                _check(
                    levels[cell.mask] == (expected if row == i else 0)
                    and levels[cell.ref] == 15 - cell.digit,
                    cell.mask,
                    "masked digit disagrees",
                )
        digest.update(bytes(levels[q] for q in m.order))
    for observed in m.adc_sweep():
        digest.update(observed)
    return dict(words=m.depth, adc_levels=16, sha256=digest.hexdigest())


def verify(m, folder, *, replay=False, phase=None):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=True)
        _check(not any(folder.iterdir()), None, "strength evidence already exists")
    _check(not m.partial, None, "unconnected ADC cannot be certified")
    gold, net, cuts = miter(m)
    coordinates = sorted(
        set(m.eq)
        | {
            lvs_pos
            for p in m.devices
            if m.eq[p][0] in ("compare", "subtract", "repeater")
            for lvs_pos in [(p[0], p[1] - 1, p[2])]
        }
    )
    # Powered flags belong to a saved image, not to the electrical contact identity.
    physical = [[p, *m.eq[p]] for p in sorted(m.eq)]
    records = {
        "contacts.json": physical,
        "boundaries.json": dict(
            channels=[asdict(c) for c in m.channels],
            cuts=[[p, q] for p, (q, _) in sorted(cuts.items())],
            terminals=sorted(m.points.items(), key=lambda x: repr(x[0])),
        ),
        "reference.json": asdict(gold),
        "physical.json": net,
    }
    if phase is not None:
        records["boundaries.json"]["address_phase"] = phase
    hashes = {k: _emit(folder / k, data, replay) for k, data in records.items()}
    integer = _integer(m)
    if not replay:
        report = redproof.prove(gold, net, folder, timeout_ms=180000, lemmas=True)
        _check(report["status"] == "PROVED", None, "strength proof " + report["status"])
    result = redproof.replay(gold, net, folder, timeout_ms=180000)
    expected = 4 * len(m.points)
    _check(
        result["status"] == "PROVED"
        and result["checked_bits"] == expected
        and result["data_bits"] == len(_pins(m)),
        None,
        "incomplete strength proof",
    )
    for key in ("redproof.json", "redproof.trace"):
        hashes[key] = sha256((folder / key).read_bytes()).hexdigest()
    report = dict(
        format="minechip/hex-program-proof-1",
        status="PROVED",
        checked_bits=expected,
        free_digits=len(m.contacts) // 2,
        free_content_bits=4 * len(m.channels) * m.depth,
        selectors=len(m.selects),
        physical_devices=len(m.devices),
        points=len(coordinates),
        masks=len(m.selects),
        cuts=len(cuts),
        adc_bits=len(m.output_bits),
        scope="Independent selected rows, arbitrary prior strengths, exact unbroken stage composition",
        integer=integer,
        hashes=hashes,
        program_sha256=_sha(m.words),
        **{
            k: result[k]
            for k in (
                "reference_sha256",
                "physical_graph_sha256",
                "miter_sha256",
                "evidence_sha256",
            )
        },
    )
    if phase is not None:
        report["address_phase"] = phase
    _emit(folder / "summary.json", report, replay)
    return report
