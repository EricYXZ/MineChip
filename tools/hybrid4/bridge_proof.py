"""Two-aperture bridge miter with independent old states and open controls."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from rededa import logic, redproof, rtl
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from .bridge_extract import Extracted
from .bridge_verify import integer_check, observed
from .proof import _blast, _entry, _ports, _positive

_CLOCK = "settled_phase"


def _interface(width):
    data = [f"{p}{i}" for p in ("payload", "immediate") for i in range(width)]
    state = [f"{p}{i}" for p in ("old_x", "old_t", "old_w", "old_y") for i in range(width)]
    return [*data, "select", "sample", "commit"], [*state, "old_branch"]


def _reference(width):
    """Define the held, first-only, second-only and transparent cases together."""
    pins, state = _interface(width)
    g = rtl.Graph()
    g.inputs = {k: g.make("IN", k) for k in pins}
    g.state_bits = {k: g.make("IN", k) for k in state}
    g.initial_state = dict.fromkeys(state, 0)
    g.clock = _CLOCK
    op = logic.Logic(g, "ripple")
    values = tuple(g.inputs.values())
    a, imm = values[:width], values[width : 2 * width]
    sel, sample, commit = values[-3:]
    old = tuple(g.state_bits.values())
    chosen = op.choose(sel, imm, a)
    inputs = a + chosen
    front = op.choose(sample, inputs, old[: 2 * width])
    x, t = front[:width], front[width:]
    y = tuple(g.make("AND", u, v) for u, v in zip(x, t, strict=True))
    branch = op.fold("OR", y)
    back = t + y + (branch,)
    held = op.choose(commit, back, old[2 * width :])
    terms = {}
    for lane in range(width // 4):
        start = 4 * lane
        part = slice(start, start + 4)
        for port, word, allowed in (("a", a, -sel), ("i", imm, sel)):
            digit = word[part]
            terms["packed", port, lane] = digit
            terms["arm", port, lane] = tuple(g.make("AND", v, allowed) for v in digit)
            terms["inhibit", port, lane] = (-allowed,) * 4
            for k in range(4):
                terms["weight", port, start + k] = tuple(
                    -digit[k] if j == k else -1 for j in range(4)
                )
                terms["partial", port, start + k] = digit[: k + 1] + (1,) * (3 - k)
        for port, word in (("x", a), ("t", chosen)):
            digit = word[part]
            terms["bus", port, lane] = digit
            for k in (1, 2, 3):
                weight = 1 << k
                level = digit[: k + 1] + (-1,) * (3 - k)
                terms["adc", port, lane, weight] = digit[:k] + (-1,) * (4 - k)
                terms["gap", port, lane, weight] = _positive(g, logic.const(weight, 4), level)
                terms["correction", port, lane, weight] = tuple(
                    digit[k] if i == k else -1 for i in range(4)
                )
        terms["any", lane] = (op.fold("OR", y[: start + 4]),) * 4
    for j in range(width):
        terms["front", "x", j] = (x[j],) * 4
        terms["front", "t", j] = (t[j],) * 4
        terms["and", j] = (y[j],) * 4
    aperture = (-sample,) * (2 * width) + (-commit,) * (2 * width + 1)
    g.next_bits = dict(zip(state, front + held, strict=True))
    g.outputs = _ports(terms, inputs + back, aperture, held)
    return cluster_logic._reference(g), terms


def _physical(e):
    """Bit-blast exactly the extracted equations. State applies only at real side locks."""
    names, states = _interface(e.width)
    g = rtl.Graph()
    pins = _entry(g, "IN", names)
    stored = _entry(g, "STATE", states)
    old = dict(zip(e.locks, stored.values(), strict=True))
    op = logic.Logic(g, "ripple")
    values = {p: (v,) * 4 for p, v in zip(e.inputs, pins.values(), strict=True)}
    for p in e.order:
        if p in values:
            continue
        kind, parents, arg, _ = e.eq[p]
        values[p] = _blast(g, op, kind, [values[q] for q in parents], arg, old.get(p))
    raw = [op.fold("OR", values[eq[1][0]]) for eq in e.locks.values()]
    inhibit = [op.fold("OR", values[eq[1][1]]) for eq in e.locks.values()]
    lamps = [values[p][0] for p in e.outputs]
    outputs = _ports({k: values[p] for k, p in e.points.items()}, raw, inhibit, lamps)
    return dict(
        inputs=pins,
        state=stored,
        nodes=g.nodes,
        outputs=outputs,
        next=dict(zip(stored, (values[p][0] for p in e.locks), strict=True)),
        clock=_CLOCK,
        initial_state=dict.fromkeys(stored, 0),
    )


def miter(e):
    reference, terms = _reference(e.width)
    require(terms.keys() == e.points.keys(), "unbound or incomplete bridge observations")
    return reference, _physical(e), 4 * len(terms) + 3 * len(e.locks) + len(e.outputs)


def imager(board):
    return Extracted(board).image


def probes(board):
    return observed(Extracted(board))


def sample_locks(board):
    return Extracted(board).front


def commit_locks(board):
    return Extracted(board).back


def certify(board, folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=True)
        require(not any(folder.iterdir()), "refuse to replace a bridge certificate")
    e = Extracted(board)
    gold, physical, count = miter(e)
    records = {
        "geometry.json": [[*q, raw] for q, raw in sorted(board.blocks.items())],
        "pins.json": dict(
            width=e.width,
            inputs=e.inputs,
            outputs=e.outputs,
            late=board.late,
            probes=sorted(e.probes.items(), key=lambda pair: repr(pair[0])),
        ),
        "contacts.json": [[q, *eq, e.arr[q]] for q, eq in sorted(e.eq.items())],
        "boundary.json": dict(
            front=e.front,
            commit=e.back,
            observed=sorted(e.points.items(), key=lambda pair: repr(pair[0])),
        ),
        "physical.json": physical,
        "reference.json": asdict(gold),
    }
    if e.compact_inputs:
        zones = {label: sorted(v) for label, v in board.sections.items()}
        locations = [q for group in zones.values() for q in group]
        require(
            len(locations) == len(board.blocks) and set(locations) == board.blocks.keys(),
            "overlapping or incomplete bridge cost sections",
        )
        records.update({"sections.json": zones, "channels.json": e.channels})
    for key, data in records.items():
        io.freeze(folder / key, data, replay)
    numeric = integer_check(e)
    if not replay:
        result = redproof.prove(gold, physical, folder, lemmas=True, timeout_ms=300_000)
        require(
            result["status"] == "PROVED",
            f"bridge proof {result['status']}: {result.get('reason', '')}",
        )
    rep = redproof.replay(gold, physical, folder, timeout_ms=300_000)
    require(
        rep["status"] == "PROVED"
        and rep["checked_bits"] == count
        and rep["state_bits"] == len(e.locks)
        and rep["data_bits"] == len(e.inputs),
        "incomplete bridge endpoints or restricted command interface",
    )
    record = dict(
        format="minechip/hybrid4-mixed-bridge-1",
        width=e.width,
        blocks=len(board.blocks),
        status="PROVED",
        lvs="PASS",
        checked_bits=count,
        internal_bits=4 * len(e.points),
        state_bits=len(e.locks),
        lamp_bits=len(e.outputs),
        front_bits=len(e.front),
        control_bits=len(e.locks),
        raw_data_bits=len(e.locks),
        next_bits=len(e.locks),
        wall_commands=sorted(e.inputs.index(q) for q in e.walls),
        sample_rt=e.sample_rt,
        capture_rt=e.capture_rt,
        delay_rt=e.delay,
        sample_skew_rt=0,
        capture_skew_rt=0,
        contacts_sha256=e.digest,
        integer=numeric,
        hashes={k: digest(folder / k) for k in (*records, "redproof.json", "redproof.trace")},
        **{
            k: rep[k]
            for k in (
                "reference_sha256",
                "physical_graph_sha256",
                "miter_sha256",
                "evidence_sha256",
                "physical_nodes",
            )
        },
    )
    if e.compact_inputs:
        record.update(
            span=e.span,
            data_tracks=e.data_tracks,
            channel_length=e.channel_length,
            variant=board.variant,
            setup_rt=max(e.arr[e.eq[q][1][0]] for q in e.front),
        )
        if (
            not replay
            or io.read(folder / "summary.json")["format"] == "minechip/hybrid4-mixed-bridge-2"
        ):
            record.update(
                format="minechip/hybrid4-mixed-bridge-2",
                tracks=e.tracks,
                corridor_rt=e.corridor_rt,
                corridor_blocks=e.corridor_blocks,
                corridor_endpoints=e.corridor_endpoints,
                encoding="hex",
                sample_locks=len(e.front),
                commit_locks=len(e.back),
                masks=2 * e.lanes,
            )
    return io.freeze(folder / "summary.json", record, replay)


def load(folder):
    """Reconstruct without the generator, regenerate contacts, then replay via certify."""
    folder = Path(folder)
    meta = io.read(folder / "summary.json")
    require(
        meta["format"] in ("minechip/hybrid4-mixed-bridge-1", "minechip/hybrid4-mixed-bridge-2")
        and all(digest(folder / k) == meta["hashes"][k] for k in ("geometry.json", "pins.json")),
        "altered bridge geometry or pins",
    )
    pins = io.read(folder / "pins.json")
    rows = io.read(folder / "geometry.json")
    blocks = {tuple(p): raw for *p, raw in rows}
    observed = {tuple(k): tuple(q) for k, q in pins["probes"]}
    require(
        len(blocks) == len(rows) == meta["blocks"]
        and pins["width"] == meta["width"]
        and len(observed) == len(pins["probes"]),
        "duplicate bridge coordinates or endpoints",
    )
    board = SimpleNamespace(
        blocks=blocks,
        inputs=list(map(tuple, pins["inputs"])),
        outputs=list(map(tuple, pins["outputs"])),
        late=list(map(tuple, pins["late"])),
        probes=observed,
        width=pins["width"],
        variant=meta.get("variant", 1),
        span=meta.get("span", 0),
    )
    if "sections.json" in meta["hashes"]:
        require(
            all(
                digest(folder / k) == meta["hashes"][k] for k in ("sections.json", "channels.json")
            ),
            "altered cost regions or bridge transfer",
        )
        board.sections = {
            k: list(map(tuple, v)) for k, v in io.read(folder / "sections.json").items()
        }
    return board


load_board = load
