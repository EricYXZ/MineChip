"""Partitioned native RedProof for the physical mirrored read file.

Raw voxel coverage, cost and routing never come from a Boolean expansion.
The partitions share explicit physical cutpoints. All retained states are
distinct free sources and independent of the externally parked values.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from rededa import logic, redproof, rtl
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from .byte_rf_lvs import _back
from .mem_proof import _mask, _match
from .proof import _entry, _blast, _positive, _tap_ports


def _ports(inputs, state=()):
    ref, net = rtl.Graph(), rtl.Graph()
    ref.inputs = {key: ref.make("IN", key) for key in inputs}
    ref.state_bits = {key: ref.make("IN", key) for key in state}
    ref.initial_state = dict.fromkeys(state, 0)
    ref.clock = "settled_phase" if state else None
    inputs = _entry(net, "IN", ref.inputs)
    old = _entry(net, "STATE", ref.state_bits)
    return (
        ref,
        net,
        dict(
            inputs=inputs,
            nodes=net.nodes,
            clock=ref.clock,
            state=old,
            initial_state=ref.initial_state,
        ),
    )


def _finish(ref, net, physical, expected, actual):
    require(expected.keys() == actual.keys(), "incomplete amplitude goals")
    ref.outputs = _tap_ports(expected)
    physical.update(nodes=net.nodes, outputs=_tap_ports(actual))
    return cluster_logic._reference(ref), physical, len(expected) * 4 + len(ref.state_bits)


def masks(e):
    pins = [*e.wa, e.we, e.clock, *e.ra]
    names = [f"c{i}" for i in range(len(pins))]
    ref, net, out = _ports(names)
    values = {p: (x,) * 4 for p, x in zip(pins, out["inputs"].values(), strict=True)}
    gold = list(ref.inputs.values())
    we, clk = gold[len(e.wa) : len(e.wa) + 2]
    writes = [
        ref.make("AND", _match(ref, gold[: len(e.wa)], w), we, clk) for w in e.spec.write_codes
    ]
    reads = [_match(ref, gold[-len(e.ra) :], r) for r in e.spec.read_codes[0]]
    expected = {}
    actual = {}
    needed = set()
    tap = {}
    for (r, j), bundle in e.masks.items():
        for tag, v, p in (
            ("write", -writes[r], bundle["write"]),
            ("feedback", writes[r], bundle["feedback"]),
            ("read", -reads[r], bundle["read"]),
            ("word", writes[r], e.taps[j, "word", r]),
        ):
            expected[tag, r, j] = (v,) * 4
            tap[tag, r, j] = p
            required, _ = _back(e.eq, p, set(pins))
            needed.update(required)
    math = logic.Logic(net, "ripple")
    for p in e.order:
        if p not in needed or p in values:
            continue
        op, parents, arg, _ = e.eq[p]
        require(op in {"torch", "repeater", "max"}, "analog or state feedback into a row grant")
        values[p] = _blast(net, math, op, [values[q] for q in parents], arg)
    actual.update({k: values[p] for k, p in tap.items()})
    return _finish(ref, net, out, expected, actual)


def cells(e):
    """Independent prior bits for the complete array, with arbitrary grant inputs."""
    names = [f"d{i}" for i in range(e.spec.width)]
    selectors = [(f"grant{r}", f"read{r}") for r in range(e.spec.depth)]
    q = {(r, j): tuple(f"s{r}_{j}_{k}" for k in range(4)) for r, j in sorted(e.cells)}
    ref, net, out = _ports(
        [*names, *(name for pair in selectors for name in pair)],
        [name for word in q.values() for name in word],
    )
    op, math = logic.Logic(ref, "ripple"), logic.Logic(net, "ripple")
    expected = {}
    actual = {}
    ref.next_bits = {}
    out["next"] = {}
    for (r, j), cell in sorted(e.cells.items()):
        data = names[j * 4 : j * 4 + 4]
        wr, rd = selectors[r]
        old = tuple(ref.state_bits[k] for k in q[r, j])
        new = tuple(ref.inputs[k] for k in data)
        native = tuple(out["state"][k] for k in q[r, j])
        write = ref.inputs[wr]
        read = ref.inputs[rd]
        target = op.choose(write, new, old)
        ref.next_bits.update(zip(q[r, j], target, strict=True))
        gates = e.masks[r, j]
        points = {
            "write": cell.write,
            "feedback": cell.feedback,
            "q": cell.junction,
            "retained": cell.retained,
            "sample": e.sample[r, j],
            "read": e.read_drive[r, j],
        }
        needed = set(cell.loop) | {cell.write, e.read_drive[r, j]}
        for before in (False, True):
            select = -1 if before else out["inputs"][wr]
            values = {
                e.write_drive[r, j]: tuple(out["inputs"][k] for k in data),
                gates["write"]: (-select,) * 4,
                gates["feedback"]: (select,) * 4,
                gates["read"]: (-out["inputs"][rd],) * 4,
            }
            visited = set()

            def visit(p):
                if p not in values:
                    require(
                        p in needed and p not in visited, "foreign row dependency or duplicate cut"
                    )
                    visited.add(p)
                    kind, _, arg, _ = e.eq[p]
                    rows = [visit(k) for k in e.deps[p]]
                    if p == cell.feedback:
                        rows.insert(0, native)
                    values[p] = _blast(net, math, kind, rows, arg)
                return values[p]

            if before:
                expected["previous", r, j] = _mask(ref, old, read)
                actual["previous", r, j] = visit(points["read"])
            else:
                for tag, word in (
                    ("write", _mask(ref, new, write)),
                    ("feedback", _mask(ref, old, -write)),
                    ("q", target),
                    ("retained", target),
                    ("sample", target),
                    ("read", _mask(ref, target, read)),
                ):
                    expected[tag, r, j] = word
                    actual[tag, r, j] = visit(points[tag])
                require(needed == visited, "unproved local feedback branch")
                out["next"].update(zip(q[r, j], values[e.sample[r, j]], strict=True))
    return _finish(ref, net, out, expected, actual)


def converters(e):
    """Actual DAC, fanout, ADC thresholds, corrections and restored bits."""
    names = [f"p{i}" for i in range(2 * e.spec.width)]
    ref, net, out = _ports(names)
    gold = list(ref.inputs.values())
    pins = list(out["inputs"].values())
    values = {p: (x,) * 4 for p, x in zip(e.data, pins[: len(e.data)], strict=True)}
    expected = {}
    targets = {}
    for j in range(e.spec.lanes):
        base = j * 4
        start = e.spec.width + base
        source = tuple(gold[base : base + 4])
        digit = tuple(gold[start : start + 4])
        values[e.junctions[j]] = tuple(pins[start : start + 4])
        expected["packed", j] = source
        targets["packed", j] = e.source[j]
        for r in range(e.spec.depth):
            expected["distribution", r, j] = source
            targets["distribution", r, j] = e.write_drive[r, j]
        for i in range(4):
            expected["weight", j, i] = tuple(-source[i] if i == k else -1 for k in range(4))
            targets["weight", j, i] = e.taps["weight", "d", base + i]
            expected["binary", j, i] = (digit[i],) * 4
            targets["binary", j, i] = e.outputs[base + i]
        for k in (1, 2, 3):
            prior = digit[: k + 1] + (-1,) * (3 - k)
            expected["threshold", j, k] = _positive(ref, logic.const(1 << k, 4), prior)
            expected["correction", j, k] = tuple(digit[k] if i == k else -1 for i in range(4))
            expected["residual", j, k] = digit[:k] + (-1,) * (4 - k)
            for tag in ("threshold", "correction", "residual"):
                targets[tag, j, k] = e.taps[j, tag, 1 << k]
    needed = set()
    for root in targets.values():
        cone, _ = _back(e.eq, root, set(values))
        needed.update(cone)
    math = logic.Logic(net, "ripple")
    for p in e.order:
        if p not in needed or p in values:
            continue
        op, parents, arg, _ = e.eq[p]
        require(op != "lever" and p not in e.cuts, "unproved external or retained source")
        values[p] = _blast(net, math, op, [values[q] for q in parents], arg)
    return _finish(ref, net, out, expected, {k: values[p] for k, p in targets.items()})


def read_merges(e):
    """Prove the domain of each physical max from disjoint read-address cubes."""
    positions = []
    for j in range(e.spec.lanes):
        root = e.junctions[j]
        known = {e.read_drive[r, j]: {e.spec.read_codes[0][r]} for r in range(e.spec.depth)}
        cone, base = _back(e.eq, root, set(known))
        require(base == known.keys(), "missing analog subtree")
        for p in e.order:
            if p not in cone or p in known:
                continue
            op, parents, _, _ = e.eq[p]
            require(
                op in {"compare", "max"} and (op == "max" or len(parents) == 1),
                "unexpected conversion in an analog read tree",
            )
            merged = set()
            coverage = []
            for q in parents:
                require(known[q] and merged.isdisjoint(known[q]), "read branches not exclusive")
                coverage.append(sorted(known[q]))
                merged.update(known[q])
            known[p] = merged
            if len(parents) > 1:
                positions.append(dict(lane=j, site=p, drivers=parents, grants=coverage))
        require(known[root] == set(e.spec.read_codes[0]), "read tree did not cover every word")
    return positions


def merge_miter(n):
    """All arbitrary magnitudes and every zero-or-one-live input selection.

    A primitive is proved once per arity. Physical addresses have already
    been checked for disjointness at every actual instance of this lemma.
    """
    require(2 <= n <= 3, "unsupported analog junction fan-in")
    names = [f"x{i}" for i in range(4 * n)] + ["s0", "s1"]
    ref, net, out = _ports(names)
    args = list(ref.inputs.values())
    actual = list(out["inputs"].values())
    goals = []
    leaves = []
    for j in range(n):
        valid = _match(ref, args[-2:], j + 1)
        goals.append(_mask(ref, args[j * 4 : j * 4 + 4], valid))
        active = _match(net, actual[-2:], j + 1)
        leaves.append(_mask(net, actual[j * 4 : j * 4 + 4], active))
    union = tuple(ref.make("OR", *vals) for vals in zip(*goals, strict=True))
    combined = _blast(net, logic.Logic(net, "ripple"), "max", leaves, 0)
    return _finish(ref, net, out, {"union": union}, {"union": combined})


def _prove(folder, bundle, replay):
    ref, net, count = bundle
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    io.freeze(folder / "reference.json", asdict(ref), replay)
    io.freeze(folder / "physical.json", net, replay)
    if not replay:
        report = redproof.prove(ref, net, folder, timeout_ms=150_000, lemmas=True)
        require(report["status"] == "PROVED", f"miter {folder.name} {report['status']}")
    checked = redproof.replay(ref, net, folder, timeout_ms=150_000)
    require(
        checked["status"] == "PROVED"
        and checked["checked_bits"] == count
        and checked["state_bits"] == len(ref.state)
        and checked["undef_sources"] == 0
        and checked["symbolic_variables"] == len(ref.state) + len(ref.inputs),
        "not a fully open proof",
    )
    return dict(
        status=checked["status"],
        checked_bits=count,
        free_state_bits=checked["state_bits"],
        free_inputs=checked["data_bits"],
        miter_sha256=checked["miter_sha256"],
        hashes={
            k: digest(folder / k)
            for k in ("reference.json", "physical.json", "redproof.json", "redproof.trace")
        },
    )


def certify(e, folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    merges = read_merges(e)
    bindings = dict(
        cells=[
            [
                r,
                j,
                c.junction,
                c.write,
                c.feedback,
                c.retained,
                e.sample[r, j],
                e.write_drive[r, j],
                e.read_drive[r, j],
                e.masks[r, j],
                sorted(c.loop),
            ]
            for (r, j), c in sorted(e.cells.items())
        ],
        merges=merges,
        inputs=e.inputs,
        outputs=e.outputs,
        contacts_sha256=e.digest,
        read_codes=e.spec.read_codes,
        write_codes=e.spec.write_codes,
    )
    io.freeze(folder / "boundaries.json", bindings, replay)
    proofs = {}
    for part, build in (("decoders", masks), ("retained", cells), ("converters", converters)):
        proofs[part] = _prove(folder / part, build(e), replay)
    for arity in sorted({len(m["drivers"]) for m in merges}):
        key = f"max{arity}"
        proofs[key] = _prove(folder / key, merge_miter(arity), replay)
    require(
        proofs["retained"]["free_state_bits"] == e.spec.state_bits,
        "not all independent prior Q bits were proved",
    )
    return io.freeze(
        folder / "result.json",
        dict(
            format="minechip/retained-register-proof-1",
            status="PROVED",
            scope="settled selector, cell and conversion partitions",
            physical_merges=len(merges),
            boundaries_sha256=digest(folder / "boundaries.json"),
            checked_bits=sum(p["checked_bits"] for p in proofs.values()),
            state_bits=e.spec.state_bits,
            ring_count=e.spec.rings,
            parts=proofs,
        ),
        replay,
    )
