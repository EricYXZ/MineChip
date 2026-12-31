"""Open-content Weave 3 ROM. Only the address and capture are timed controls.

The geometry is the read-only transitive closure of the native 1R1W plane.
Each Q site is replaced by a publicly writable, separately observable lever.
All clock, write, data-in and unneeded mounting material is removed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json

from rededa import lvs
from tools.weave3_micro.meter import digest, require, save
from . import binary_mem, lab_io
from .binary import _state


@dataclass
class Rom:
    depth: int
    width: int
    blocks: dict
    inputs: list
    outputs: list
    late: list
    cells: tuple
    probes: dict


def _cone(e, outputs):
    todo = [*outputs, *e.locks.values()]
    reached = set()
    while todo:
        p = todo.pop()
        if p not in reached:
            reached.add(p)
            todo.extend(e.inputs_by_device[p])
    return reached


def build(depth, width):
    raw = binary_mem.build(depth, width, 1)
    e, _, storage, locks, _, _ = binary_mem._trace(raw)
    # Storage had its Q cut during word-cell extraction. Do not follow
    # the lock pins for those cells back into the unused write circuitry.
    e.locks = {p: e.locks[p] for p in locks}
    active = _cone(e, raw.outputs)
    programmed = set(storage)
    require(programmed <= active, "inaccessible ROM cell")
    keep = binary_mem._physical_extent(e, active, programmed)
    blocks = {
        p: ("lever[face=wall,facing=north]" if p in programmed else raw.blocks[p])
        for p in sorted(keep)
    }
    cells = tuple(tuple(storage[i : i + width]) for i in range(0, len(storage), width))
    controls = raw.inputs[width + 4 : width + 8] + raw.inputs[-1:]
    return _board(depth, width, blocks, controls, raw.outputs, locks, cells)


def _board(depth, width, blocks, inputs, outputs, late, cells):
    r = Rom(depth, width, blocks, inputs, outputs, late, cells, {})
    _, data, held, _ = _trace(r)
    for role, row in (("live", data), ("held", held)):
        r.probes.update({(role, i): p for i, p in enumerate(row)})
    return r


def _names(width):
    return [*(f"addr{i}" for i in range(4)), "capture", *(f"content{i}" for i in range(16 * width))]


def _trace(board):
    """Recognize every configuration lever, row mask, bus, and sampling contact."""
    n = board.width
    require(
        board.depth == len(board.cells) == 16
        and n in (8, 16, 32)
        and len(board.inputs) == 5
        and len(board.outputs) == n
        and all(len(r) == n for r in board.cells),
        "wrong ROM dimensions",
    )
    contents = [p for row in board.cells for p in row]
    ni = _names(n)
    no = [f"lamp{i}" for i in range(n)]
    pins = board.inputs + contents
    require(len(pins) == len(set(pins)) and len(set(board.outputs)) == n, "aliased ROM pins")
    layout = dict(
        inputs=dict(zip(ni, pins, strict=True)), outputs=dict(zip(no, board.outputs, strict=True))
    )
    e = lvs.Extractor(layout, board.blocks)
    e.trace_devices()
    e.timing()
    require(
        all(
            k in lvs.TORCH | {"repeater", lvs.LAMP, "lever"}
            or lvs.glass(k)
            or (lvs.conductor(k) and k != lvs.TIE)
            for k in e.kinds.values()
        ),
        "nonbinary programming device",
    )
    require(
        all(
            e.prop(p, "powered", "false") == "false"
            and e.prop(p, "locked", "false") == "false"
            and (k != lvs.LAMP or e.prop(p, "lit", "false") == "false")
            for p, k in e.kinds.items()
        ),
        "precharged ROM",
    )
    live, locks = [], []
    for lamp in board.outputs:
        (q,) = e.inputs_by_device[lamp]
        require(q in e.locks and e.delay[q] == 1, "missing output lock")
        (source,) = e.inputs_by_device[q]
        require(
            e.kind(source) in lvs.TORCH | {"repeater"} and source not in e.locks,
            "unrestored output channel",
        )
        live.append(source)
        locks.append(q)
        control = e.locks[q]
        parity = 0
        while control != board.inputs[-1]:
            require(
                control not in e.locks and e.kind(control) in lvs.TORCH | {"repeater"},
                "non-unary ROM aperture",
            )
            parity ^= int(e.kind(control) in lvs.TORCH)
            (control,) = e.inputs_by_device[control]
        require(parity == 1, "inverted ROM capture")
    require(
        locks == board.late
        and len(set(locks)) == len(e.locks) == n
        and len({e.arr[q] for q in e.locks.values()}) == 1,
        "aliased or skewed ROM aperture",
    )
    active = _cone(e, board.outputs)
    require(
        active == set(e.order) and binary_mem._physical_extent(e, active) == board.blocks.keys(),
        "unobserved ROM device or backing",
    )
    masks = {}
    dep = {p: 1 << i for i, p in enumerate(pins)}
    for p in e.order:
        fan = e.inputs_by_device[p]
        support = dep.get(p, 0)
        for q in fan:
            support |= dep[q]
        dep[p] = support
        data = support >> 5
        if data.bit_count() == 1 and support & 31 and len(fan) > 1:
            key = data.bit_length() - 1
            require(
                e.kind(p) in lvs.TORCH
                and len(fan) == 2
                and support & 31 == 15
                and key not in masks,
                "incomplete or duplicate ROM read mask",
            )
            masks[key] = p
    require(len(masks) == len(contents), "missing per-row programming contact")
    for i, p in enumerate(live):
        require(
            dep[p] == 15 | sum(1 << (5 + row * n + i) for row in range(16)),
            "foreign or missing read-plane connection",
        )
    return e, live, locks, masks


def extract(board):
    e, data, locks, masks = _trace(board)
    result = e.netlist()
    graph, ids = result.graph, result.ids
    nodes = graph["nodes"]
    exposed = graph["outputs"]
    for i, p in sorted(masks.items()):
        exposed[f"mask{i}"] = ids[p]
    for i, (d, q) in enumerate(zip(data, locks, strict=True)):
        old = graph["state"][f"sample{i}"] = len(nodes) + 1
        nodes[old] = ["STATE", []]
        graph["positions"][old] = q
        require(nodes[ids[q]] == ["BUF", [ids[d]]], "capture bypass")
        nodes[ids[q]] = ["MUX", [ids[d], old, ids[e.locks[q]]]]
        graph["next"][f"sample{i}"] = ids[q]
        exposed.update({f"live{i}": ids[d], f"held{i}": ids[q], f"closed{i}": ids[e.locks[q]]})
    graph["clock"] = "settled_phase"
    graph["initial_state"] = dict.fromkeys(graph["state"], 0)
    meta = dict(
        lvs="PASS",
        read_tracks=len(set(data)),
        mask_count=len(masks),
        socket_bits=len(masks),
        socket_sha256=lab_io.sha(board.cells),
        capture_rt=e.arr[e.locks[locks[0]]] + 1,
        capture_skew_rt=0,
        delay_rt=max(e.arr[q] for q in data),
        physical_nodes=len(nodes),
        materials=result.stats["materials"],
    )
    return graph, meta


def _reference(width, words=None):
    from rededa import rtl, logic
    from rededa.synth.cluster_logic import _reference as lower

    g = rtl.Graph()
    g.clock = "settled_phase"
    names = _names(width)
    g.inputs = {name: g.make("IN", name) for name in (names if words is None else names[:5])}
    g.state_bits = {f"sample{i}": g.make("IN", f"sample{i}") for i in range(width)}
    g.initial_state = dict.fromkeys(g.state_bits, 0)
    op = logic.Logic(g, "ripple")
    pins = list(g.inputs.values())
    if words is not None:
        pins.extend(1 if u >> bit & 1 else -1 for u in words for bit in range(width))
    masks = []
    for row in range(16):
        active = g.make("AND", *(b if row >> i & 1 else -b for i, b in enumerate(pins[:4])))
        for i in range(width):
            j = row * width + i
            value = g.outputs[f"mask{j}"] = g.make("AND", pins[5 + j], active)
            masks.append(value)
    for i, name in enumerate(g.state_bits):
        live = g.make("OR", *masks[i::width])
        held = g.next_bits[name] = op.mux(pins[4], live, g.state_bits[name])
        g.outputs.update(
            {f"live{i}": live, f"held{i}": held, f"lamp{i}": held, f"closed{i}": -pins[4]}
        )
    return lower(g)


def _live(width, program, drive, held):
    require(
        len(program) == 16 and all(type(u) is int and 0 <= u < 1 << width for u in program),
        "invalid ROM programming word",
    )
    require(
        len(drive) == 5 and len(held) == width and not set(drive + held) - {"0", "1"},
        "invalid ROM stimulus",
    )
    observed = binary_mem._bits(program[int(drive[:4][::-1], 2)], width)
    require(drive[-1] == "0" or observed == held, "incorrect value at ROM capture")
    return observed


def probes(board):
    _, live, locks, _ = _trace(board)

    def samples(program, drive, held):
        return (_live(board.width, program, drive, held) + held).replace("1", "f")

    return live + locks, samples


def imager(board):
    e, live, locks, _ = _trace(board)
    media = [q for row in board.cells for q in row]
    logic = [
        (p, e.inputs_by_device[p], e.kind(p) in lvs.TORCH)
        for p in e.order
        if p not in e.inputs and p not in e.locks
    ]

    def at(program, drive, held):
        expected = _live(board.width, program, drive, held)
        vals = dict(zip(board.inputs, map(int, drive), strict=True))
        for i, p in enumerate(media):
            vals[p] = program[i // board.width] >> (i % board.width) & 1
        vals.update(zip(locks, map(int, held), strict=True))
        for p, fan, inv in logic:
            vals[p] = inv ^ any(vals[q] for q in fan)
        require(
            "".join(str(int(vals[q])) for q in live) == expected
            and "".join(str(int(vals[q])) for q in board.outputs) == held,
            "ROM physical read mismatch",
        )
        return {
            p: _state(raw, vals.get(p, 0), vals.get(e.locks.get(p), 0))
            for p, raw in board.blocks.items()
        }, {}

    return at


def _integer_check(board):
    """Cross-check every address with held/open captures and all 16 program digit values."""
    from hashlib import sha256
    import numpy as np

    e, data, locks, masks = _trace(board)
    width = board.width
    rows = np.arange(512, dtype=np.uint64)
    address, pattern, opened = rows & 15, (rows >> 4) & 15, (rows >> 8) & 1
    programs = [
        (((pattern + r) & 15) * (((1 << width) - 1) // 15))
        ^ ((r * 0x57BCE311) & ((1 << width) - 1))
        for r in range(board.depth)
    ]
    count = len(rows)
    full = (1 << count) - 1

    def frame(v):
        return int.from_bytes(np.packbits(v & 1, bitorder="little").tobytes(), "little")

    values = {p: frame(address >> i) for i, p in enumerate(board.inputs[:-1])}
    values[board.inputs[-1]] = frame(opened)
    for row, pins in enumerate(board.cells):
        for bit, p in enumerate(pins):
            values[p] = frame(programs[row] >> bit)
    for p in e.order:
        if p in values:
            continue
        value = 0
        for q in e.inputs_by_device[p]:
            value |= values[q]
        values[p] = full ^ value if e.kind(p) in lvs.TORCH else value
    expected = np.choose(address.astype(np.int64), programs)
    sha = sha256()
    for (row, k), p in ((divmod(i, width), p) for i, p in masks.items()):
        correct = frame((programs[row] >> k) & (address == row))
        require(values[p] == correct, "incorrect ROM sense arm")
        sha.update(correct.to_bytes(count // 8, "little"))
    for i, (p, q) in enumerate(zip(data, locks, strict=True)):
        require(
            values[p] == frame(expected >> i) and values[e.locks[q]] == full ^ frame(opened),
            "unexpected ROM level or lock",
        )
        sha.update(values[p].to_bytes(count // 8, "little"))
    return dict(assignments=count, addresses=16, patterns=16, sha256=sha.hexdigest())


def certify(board, folder, *, words=None, replay=False):
    from dataclasses import asdict
    from rededa import redproof

    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=True)
        require(not any(folder.iterdir()), "certificate target must be empty")
    graph, meta = extract(board)
    gold = _reference(board.width)
    data = {
        "geometry.json": [[*p, raw] for p, raw in sorted(board.blocks.items())],
        "pins.json": dict(
            depth=board.depth,
            width=board.width,
            inputs=board.inputs,
            outputs=board.outputs,
            cells=board.cells,
            late=board.late,
        ),
        "physical.json": graph,
        "reference.json": asdict(gold),
    }
    for name, value in data.items():
        if not replay:
            save(folder / name, value)
        require(
            json.loads((folder / name).read_bytes()) == json.loads(json.dumps(value)),
            f"changed binary ROM certificate {name}",
        )
    if not replay:
        proof = redproof.prove(gold, graph, folder, timeout_ms=180000, lemmas=True)
        require(proof["status"] == "PROVED", f"binary ROM proof failed: {proof['status']}")
    verified = redproof.replay(gold, graph, folder, timeout_ms=180000)
    require(
        verified["status"] == "PROVED"
        and verified["checked_bits"] == (board.depth + 5) * board.width,
        "incomplete open-content ROM proof",
    )
    summary = dict(
        format="minechip/hybrid4-binary-rom-1",
        depth=board.depth,
        width=board.width,
        blocks=len(board.blocks),
        encoding="binary",
        cell_bits=1,
        **meta,
        integer=_integer_check(board),
        **{
            k: verified[k]
            for k in (
                "status",
                "checked_bits",
                "reference_sha256",
                "physical_graph_sha256",
                "miter_sha256",
                "evidence_sha256",
            )
        },
    )
    summary["hashes"] = {k: digest(folder / k) for k in (*data, "redproof.json", "redproof.trace")}
    if words is not None:
        closed = verify_image(board, words, folder / "closed", replay=replay)
        summary["closed"] = dict(
            checked_bits=closed["checked_bits"],
            status=closed["status"],
            program_sha256=closed["program_sha256"],
            summary_sha256=digest(folder / "closed" / "summary.json"),
        )
    if not replay:
        save(folder / "summary.json", summary)
    require(
        json.loads((folder / "summary.json").read_bytes()) == summary, "changed binary ROM result"
    )
    return summary


def load(folder):
    folder = Path(folder)
    record = json.loads((folder / "summary.json").read_bytes())
    for key in ("pins.json", "geometry.json"):
        require(digest(folder / key) == record["hashes"][key], "changed binary ROM image")
    pins = json.loads((folder / "pins.json").read_bytes())
    cells = json.loads((folder / "geometry.json").read_bytes())
    blocks = {(x, y, z): raw for x, y, z, raw in cells}
    socket = tuple(tuple(map(tuple, row)) for row in pins["cells"])
    require(
        len(cells) == len(blocks) == record["blocks"]
        and lab_io.sha(socket) == record["socket_sha256"]
        and all(pins[k] == record[k] for k in ("depth", "width")),
        "changed binary ROM socket",
    )
    return _board(
        pins["depth"],
        pins["width"],
        blocks,
        *(list(map(tuple, pins[k])) for k in ("inputs", "outputs", "late")),
        socket,
    )


def verify_image(board, program, folder, *, replay=False):
    """Close each independently extracted contact to the content observed on its lever."""
    from dataclasses import asdict
    from rededa import redproof

    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=True)
        require(not any(folder.iterdir()), "closed certificate target must be empty")
    words = tuple(program)
    _live(board.width, words, "00000", "0" * board.width)
    graph, meta = extract(board)
    cells = [q for row in board.cells for q in row]
    for i, p in enumerate(cells):
        node = graph["inputs"].pop(f"content{i}")
        require(
            graph["positions"][node] == p and graph["nodes"][node] == ["IN", []],
            "unbound programming node",
        )
        bit = words[i // board.width] >> (i % board.width) & 1
        graph["nodes"][node] = ["TRUE" if bit else "FALSE", []]
    require(len(graph["inputs"]) == 5, "closed miter has extra drive ports")
    gold = _reference(board.width, words)
    data = {"words.json": words, "physical.json": graph, "reference.json": asdict(gold)}
    for name, value in data.items():
        if not replay:
            save(folder / name, value)
        require(
            json.loads((folder / name).read_bytes()) == json.loads(json.dumps(value)),
            f"changed binary ROM contents {name}",
        )
    if not replay:
        result = redproof.prove(gold, graph, folder, timeout_ms=180000, lemmas=True)
        require(result["status"] == "PROVED", f"closed ROM proof failed: {result['status']}")
    checked = redproof.replay(gold, graph, folder, timeout_ms=180000)
    require(
        checked["status"] == "PROVED"
        and checked["checked_bits"] == (board.depth + 5) * board.width,
        "partial closed ROM proof",
    )
    summary = dict(
        format="minechip/hybrid4-binary-program-1",
        program_sha256=lab_io.sha(words),
        socket_sha256=meta["socket_sha256"],
        width=board.width,
        depth=board.depth,
        status=checked["status"],
        checked_bits=checked["checked_bits"],
        miter_sha256=checked["miter_sha256"],
        physical_graph_sha256=checked["physical_graph_sha256"],
        reference_sha256=checked["reference_sha256"],
        evidence_sha256=checked["evidence_sha256"],
        hashes={k: digest(folder / k) for k in (*data, "redproof.json", "redproof.trace")},
    )
    if not replay:
        save(folder / "summary.json", summary)
    require(
        json.loads((folder / "summary.json").read_bytes()) == summary, "changed closed ROM result"
    )
    return summary


def estimate(board, plan, *, warmup=0, sentinel=0):
    """Model a preprogrammed read-only run with the same address and sample sequence."""
    from rededa.verify import preview
    from rededa.verify.ticks import Network

    e, live, locks, _ = _trace(board)
    first = 3 * warmup
    stop = len(plan.vectors) - 3 * sentinel
    require(
        not plan.writes
        and len(set(plan.images)) == 1
        and len(plan.vectors) % 3 == 0
        and 0 <= first < stop <= len(plan.vectors),
        "expected a stationary timed ROM program",
    )
    pins = list(board.inputs) + [p for row in board.cells for p in row]
    payload = "".join(binary_mem._bits(v, board.width) for v in plan.images[0])
    init = dict(zip(pins, map(int, "00000" + payload), strict=True))
    init.update(zip(locks, map(int, plan.vectors[0][1]), strict=True))
    for p in e.order:
        if p not in init:
            init[p] = (e.kind(p) in lvs.TORCH) ^ any(init[q] for q in e.inputs_by_device[p])
    devices = preview.devices_for(e, init)
    slot = 2 * max(e.arr.values()) + 64
    output = {p: i for i, p in enumerate(board.outputs)}
    lamp_edges = []
    last = [0] * len(plan.vectors)
    changes = [0] * 3

    class Monitor:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            i, dt = divmod(net.now - 1, slot)
            last[i] = dt
            if first <= i < stop:
                changes[i % 3] += 1
            if p in output:
                require(
                    i % 3 == 1 and plan.vectors[i][1][output[p]] == str(int(bool(value))),
                    "unwanted ROM output transition",
                )
                if first <= i < stop:
                    lamp_edges.append((i, dt if value else dt - 4))

    def drives():
        prior = "00000"
        for i, (drive, _) in enumerate(plan.vectors):
            for p, a, b in zip(board.inputs, prior, drive, strict=True):
                if a != b:
                    yield 1 + i * slot, p, 15 * int(b)
            prior = drive

    net = Network(
        devices,
        probes=dict(enumerate(board.outputs)),
        monitor=Monitor(),
        event_limit=10_000_000,
        trace_limit=100_000,
    )
    trace = net.run(drives(), slot * len(plan.vectors))
    require(
        not trace["pending"] and not trace["warning_counts"] and max(last) + 14 < slot,
        "unsettled ROM event model",
    )
    cursor = 0
    frames = trace["samples"]
    for i, (_, wanted) in enumerate(plan.vectors):
        while cursor + 1 < len(frames) and frames[cursor + 1]["gt"] <= (i + 1) * slot:
            cursor += 1
        values = frames[cursor]["signals"]
        require(
            "".join(str(int(bool(values[j]))) for j in range(board.width)) == wanted,
            "ROM read never settled",
        )
    durations = [1 + max(16, v + 14) for v in last]
    count = (stop - first) // 3
    return dict(
        source="offline GT model",
        transactions=count,
        phase_gt=[sum(durations[first + i : stop : 3]) / count for i in range(3)],
        mean_gt=sum(durations[first:stop]) / count,
        all_rows=sum(durations),
        changes_per_phase=[v / count for v in changes],
        end_to_end_rt=max((durations[i - 1] + t for i, t in lamp_edges), default=0) / 2,
        capture_rt=max((t for _, t in lamp_edges), default=0) / 2,
    )
