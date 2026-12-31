"""Binary comparison for the mixed-domain ALU at the same digital boundary.

Use the production Weave 3 perimeter placer and router, including the cost of
the carry and flag nets. The top landing row drives one balanced aperture
for all result and status bits. No implicit state lives in the combinational
core. Prove both the live data at every lock and the independently held word.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from rededa import fabric, logic, lvs, rtl
from rededa.pnr import weave3
from rededa.pnr.voxel import Chip
from rededa.synth.weave import PDK, load_process
from tools.weave3_micro.meter import require


@dataclass
class Binary:
    width: int
    blocks: dict
    inputs: list
    outputs: list
    late: list
    probes: dict


def _names(width):
    return [f"i{i}" for i in range(2 * width + 3)], [f"o{i}" for i in range(width + 4)]


def _alu(width, adder):
    """Shared carry/borrow chain, with a conditional two's-complement operand."""
    names, outs = _names(width)
    g = rtl.Graph()
    g.inputs = {name: g.make("IN", name) for name in names[:-1]}
    pins = list(g.inputs.values())
    a, b = pins[:width], pins[width:2 * width]
    sub, cin = pins[-2:]
    op = logic.Logic(g, adder)
    adjusted = [g.make("XOR", value, sub) for value in b]
    result = op.add((*a, -1), (*adjusted, -1), cin=g.make("XOR", sub, cin))
    flag = g.make("XOR", result[-1], sub)
    zero = -g.make("OR", *result[:-1])
    negative = result[-2]
    overflow = op.fold("XOR", (flag, a[-1], b[-1], negative))
    g.next_bits = dict(zip(outs, (*result[:-1], flag, zero, negative, overflow), strict=True))
    return g


def _core(width, adder="prefix", mode="factor", fanin=6, iters=200, seed=17, repair="auto"):
    graph = _alu(width, adder)
    circuit = fabric.cover(graph, mode=mode, fanin=fanin)
    # The perimeter schedule has no boot register, only ordered D landings.
    # Keep A[i], B[i] adjacent and the shared control near the middle.
    plan = fabric.plan(circuit, late="balanced")
    slots = [2*i for i in range(width)] + [2*i+1 for i in range(width)]
    slots = [i + 1 + int(i >= width) for i in slots] + [width+1, 0]
    source_rows = dict(zip(circuit.inputs.values(), slots, strict=True))
    pack = weave3.edge_route(plan, source_rows=source_rows, seed=seed, iters=iters, repair=repair)
    core = Chip(pack, load_process(PDK), base=48)
    return core


def _bank(core, width):
    blocks = core.blocks.copy()
    y = core.top
    late, lamps = [], []

    def put(x, h, z, raw):
        p = x, h, z
        require(p not in blocks, f"overlapping binary contacts at {p}")
        blocks[p] = raw
        return p

    def diode(x, h, z, facing, delay=1):
        require(1 <= delay <= 4, "unrepresentable delay")
        put(x, h-1, z, "glass")
        return put(x, h, z, f"repeater[delay={delay},facing={facing}]")

    def line(x, z0, z1):
        # Each branch is restored as far as its last observation point.
        direction = "south" if z1 < z0 else "north"
        step = -1 if z1 < z0 else 1
        for z in range(z0+step, z1+step, step):
            if z % 2:
                diode(x, y-2, z, direction)
            else:
                put(x, y-2, z, "cyan_concrete")

    def split(first, count, depth):
        # Center-to-center distance in RT equals the size of the
        # sibling half. Total length to the furthest tap is count - 1.
        x = -1 - 2*depth
        middle = 4*first + 2*count - 4
        put(x, y-2, middle, "cyan_concrete")
        if depth:
            left = count // 2
            for start, size in ((first, left), (first+left, count-left)):
                q = split(start, size, depth-1)
                line(x, middle, q)
                diode(x+1, y-2, q, "west")
        else:
            line(x, middle, 4*first-2)
            line(x, middle, 4*(first+count-1)-2)
            for i in range(first, first+count):
                z = 4*i
                put(x, y-1, z-2, "redstone_torch")
                put(x, y, z-2, "cyan_concrete")
                diode(x, y, z-1, "north", count - abs(z-2-middle)//2)
                late.append(diode(x, y, z, "east"))
                lamps.append(put(x-1, y, z, lvs.LAMP))
        return middle

    n = width + 4
    depth = (n-1).bit_length() - 2
    center = split(0, n, depth)
    capture = put(-2-2*depth, y-2, center, "lever[face=wall,facing=west]")
    inputs = [*core.inputs.values(), capture]
    return _board(width, blocks, inputs, lamps, late)


def _board(width, blocks, inputs, outputs, late):
    board = Binary(width, blocks, inputs, outputs, late, {})
    _, live, locks = _trace(board)
    for key, points in (("live", live), ("held", locks)):
        board.probes.update({(key, i): p for i, p in enumerate(points)})
    return board


def build(width):
    require(width in (8, 32), "only the two qualified ALU sizes are available")
    # Fixed before Java: minimize data RT plus twice the aperture RT, then
    # the fully placed block count, in a sweep of native perimeter covers.
    mode, fanin = ("compact", 4) if width == 8 else ("sop", 6)
    return _bank(_core(width, mode=mode, fanin=fanin), width)

def _reference(width):
    """A separate bit-level recurrence propagates a real borrow on subtraction."""
    from rededa.synth.cluster_logic import _reference as lower

    names, outs = _names(width)
    states = [f"hold{i}" for i in range(len(outs))]
    g = rtl.Graph()
    g.clock = "settled_phase"
    g.inputs = {k: g.make("IN", k) for k in names}
    g.state_bits = {k: g.make("IN", k) for k in states}
    g.initial_state = dict.fromkeys(states, 0)
    pins = list(g.inputs.values())
    a, b = pins[:width], pins[width:2*width]
    sub, borrow, sample = pins[-3:]
    words = []
    op = logic.Logic(g, "ripple")
    for u, v in zip(a, b, strict=True):
        parity = g.make("XOR", u, v)
        words.append(g.make("XOR", parity, borrow))
        plus = g.make("OR", g.make("AND", u, v), g.make("AND", parity, borrow))
        minus = g.make("OR", g.make("AND", -u, v), g.make("AND", -parity, borrow))
        borrow = op.mux(sub, minus, plus)
    neg = words[-1]
    overflow = g.make("AND", -g.make("XOR", parity, sub), g.make("XOR", a[-1], neg))
    live = [*words, borrow, -g.make("OR", *words), neg, overflow]
    held = op.choose(sample, live, list(g.state_bits.values()))
    g.outputs = dict(zip(outs, held, strict=True))
    g.outputs.update({f"live{i}": v for i, v in enumerate(live)})
    g.outputs.update({f"held{i}": v for i, v in enumerate(held)})
    g.next_bits = dict(zip(states, held, strict=True))
    return lower(g)


def _trace(board):
    """Discover the locked receivers from the placed material and the two pin lists."""
    ni, no = _names(board.width)
    require(len(set(board.inputs)) == len(ni) and len(set(board.outputs)) == len(no),
            "aliased or missing input or output")
    ports = dict(inputs=dict(zip(ni, board.inputs, strict=True)),
                 outputs=dict(zip(no, board.outputs, strict=True)))
    e = lvs.Extractor(ports, dict(sorted(board.blocks.items())))
    require(all(k in lvs.TORCH | {"lever", "repeater", lvs.LAMP} or lvs.glass(k)
                or (lvs.conductor(k) and k != lvs.TIE) for k in e.kinds.values()),
            "non-binary gate or storage")
    require(all(e.prop(p, "powered", "false") == "false"
                and e.prop(p, "locked", "false") == "false"
                and (k != lvs.LAMP or e.prop(p, "lit", "false") == "false")
                for p, k in e.kinds.items()), "nonempty power-on state")
    require(set(board.outputs) == {p for p, k in e.kinds.items() if k == lvs.LAMP},
            "missing or undeclared output")
    e.trace_devices()
    e.timing()
    live, locks, tree = [], [], set()
    for lamp in board.outputs:
        latch, = e.inputs_by_device[lamp]
        require(latch in e.locks and e.kind(latch) == "repeater" and e.delay[latch] == 1,
                "missing or slow capturing contact")
        data, = e.inputs_by_device[latch]
        require(data not in e.locks and e.kind(data) in lvs.TORCH | {"repeater"},
                "unrestored lock input")
        locks.append(latch)
        live.append(data)
        control, parity = e.locks[latch], 0
        while control != board.inputs[-1]:
            require(control not in e.locks and e.kind(control) in lvs.TORCH | {"repeater"},
                    "lock input is not a dedicated unary control tree")
            tree.add(control)
            parity ^= int(e.kind(control) in lvs.TORCH)
            control, = e.inputs_by_device[control]
        require(parity == 1, "wrong aperture polarity")
    require(len(set(live)) == len(locks) == len(e.locks)
            and set(locks) == set(e.locks) and board.late == locks, "missing or shared storage")
    require(len({e.arr[e.locks[p]] for p in locks}) == 1, "capture aperture skew")
    require(not any(q in tree or q == board.inputs[-1] for p in e.inputs_by_device if p not in tree
                    for q in e.inputs_by_device[p]), "capture drives a data cone")
    seen = {board.inputs[-1], *tree}
    sources = board.outputs.copy()
    while sources:
        p = sources.pop()
        if p not in seen:
            seen.add(p)
            sources.extend(e.inputs_by_device[p])
    require(seen == set(e.inputs_by_device), "orphan active device")
    return e, live, locks


def extract(board):
    """Cut actual lock contacts and expose both the live and held endpoints."""
    e, live, locks = _trace(board)
    physical = e.netlist()
    graph, nodes, ids = physical.graph, physical.graph["nodes"], physical.ids
    states, updates = {}, {}
    for i, (latch, data) in enumerate(zip(locks, live, strict=True)):
        old = states[f"hold{i}"] = len(nodes) + 1
        nodes[old] = ["STATE", []]
        updates[f"hold{i}"] = ids[latch]
        nodes[ids[latch]] = ["MUX", [ids[data], old, ids[e.locks[latch]]]]
        graph["outputs"][f"live{i}"] = ids[data]
        graph["outputs"][f"held{i}"] = ids[latch]
    graph.update(state=states, next=updates, clock="settled_phase", initial_state=dict.fromkeys(states, 0))
    arrival = [e.arr[e.locks[q]] for q in locks]
    data_rt = max(e.arr[p] for p in live)
    return graph, dict(lvs="PASS", delay_rt=data_rt, capture_rt=arrival[0]+1,
                       lock_arrivals_rt=arrival, capture_skew_rt=0,
                       materials=physical.stats["materials"], encoding="binary",
                       physical_nodes=len(nodes), contacts=len(locks))


def _evaluate(width, drive):
    require(len(drive) == 2*width+3 and not set(drive) - {"0", "1"}, "wrong ALU stimulus")
    a = int(drive[:width][::-1], 2)
    b = int(drive[width:2*width][::-1], 2)
    sub, carry = map(int, drive[-3:-1])
    extended = a-b-carry if sub else a+b+carry
    result = extended % (1 << width)
    sign = 1 << (width-1)
    shifted_a, shifted_b = (u-sign*2 if u & sign else u for u in (a,b))
    signed = shifted_a-shifted_b-carry if sub else shifted_a+shifted_b+carry
    flags = (extended != result, result == 0, bool(result & sign), not -sign <= signed < sign)
    return f"{result:0{width}b}"[::-1] + "".join(str(int(x)) for x in flags)


def probes(board):
    """Two physical observations per bit. No graph traversal in the sampling loop."""
    _, live, locks = _trace(board)

    def expected(drive, held):
        value = _evaluate(board.width, drive)
        require(len(held) == len(locks) and not set(held)-{"0", "1"}, "wrong held state")
        require(drive[-1] == "0" or value == held, "capture reference mismatch")
        return (value + held).replace("1", "f")

    return live + locks, expected


@lru_cache(maxsize=512)
def _state(raw, high, locked):
    from rededa.export import anvil

    kind, fields = anvil._parse(raw)
    attrs = fields.copy()
    if kind in ("lever", "repeater", lvs.LAMP) or kind in lvs.TORCH:
        prop = "lit" if kind == lvs.LAMP or kind in lvs.TORCH else "powered"
        attrs[prop] = str(bool(high)).lower()
    if kind == "repeater":
        attrs["locked"] = str(bool(locked)).lower()
    return anvil._state(kind, attrs)


def imager(board):
    """Return an independent level evaluator for the cold/live material audit."""
    e, live, locks = _trace(board)
    inverted = {p for p in e.order if e.kind(p) in lvs.TORCH}
    cones = [(p, e.inputs_by_device[p], p in inverted) for p in e.order
             if p not in e.inputs and p not in e.outputs.values() and p not in e.locks]

    def image_at(drive, held):
        expected = _evaluate(board.width, drive)
        values = {p: int(bit) for p, bit in zip(board.inputs, drive, strict=True)}
        for p, neighbors, invert in cones:
            values[p] = invert ^ any(values[q] for q in neighbors)
        observed = "".join(str(int(values[p])) for p in live)
        require(observed == expected, "incorrect settled binary data bus")
        require(len(held) == len(locks) and not set(held)-{"0", "1"}, "wrong held state")
        require(drive[-1] == "0" or observed == held, "capture reference mismatch")
        for p, lamp, bit in zip(locks, board.outputs, held, strict=True):
            values[p] = values[lamp] = int(bit)
        return {p: _state(raw, values.get(p, 0), p in e.locks and values[e.locks[p]])
                for p, raw in board.blocks.items()}, {}
    return image_at


def image(board, drive, held):
    return imager(board)(drive, held)


def _truth_table(board):
    """Evaluate all small-width words or every propagation slice packed in Python ints."""
    from hashlib import sha256
    import numpy as np

    from .verify_alu import _operands

    e, live, locks = _trace(board)
    width = board.width
    a, b, sub, cin = _operands(width)
    mask = (1 << len(a)) - 1

    def packed(rows):
        return int.from_bytes(np.packbits(rows, bitorder="little").tobytes(), "little")

    data = [packed((u >> i) & 1) for u in (a, b) for i in range(width)]
    values = dict(zip(board.inputs, [*data, packed(sub), packed(cin), mask], strict=True))
    for p in e.order:
        if p in values:
            continue
        level = 0
        for q in e.inputs_by_device[p]:
            level |= values[q]
        values[p] = mask ^ level if e.kind(p) in lvs.TORCH else level
    total = np.where(sub, a-b-cin, a+b+cin)
    y = total % (1 << width)
    high = 1 << (width-1)
    ai, bi = ((u ^ high)-high for u in (a,b))
    signed = np.where(sub, ai-bi-cin, ai+bi+cin)
    flags = (total != y, y == 0, y >= high, (signed < -high) | (signed >= high))
    reference = [packed((y >> i) & 1) for i in range(width)] + [packed(v) for v in flags]
    result = sha256()
    for prediction, lead, latch, lamp in zip(reference, live, locks, board.outputs, strict=True):
        require(values[e.locks[latch]] == 0 and
                values[lead] == values[latch] == values[lamp] == prediction,
                "physical truth table differs at a data, mask or sampling point")
        result.update(prediction.to_bytes((len(a)+7)//8, "little"))
    return dict(rows=len(a), exhaustive=width == 8, sha256=result.hexdigest())


def certify(board, folder, *, replay=False):
    """Commit the unlabeled image, references, physical graph and verified proof."""
    from dataclasses import asdict
    import json
    from pathlib import Path
    from rededa import redproof
    from tools.weave3_micro.meter import digest, save

    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=True)
        require(not any(folder.iterdir()), "certificate target must be empty")
    graph, details = extract(board)
    gold = _reference(board.width)
    payload = {
        "geometry.json": [[*point, raw] for point, raw in sorted(board.blocks.items())],
        "pins.json": dict(width=board.width, inputs=board.inputs, outputs=board.outputs, late=board.late),
        "physical.json": graph, "reference.json": asdict(gold),
    }
    for name, data in payload.items():
        if not replay:
            save(folder / name, data)
        require(json.loads((folder / name).read_bytes()) == json.loads(json.dumps(data)),
                f"changed binary certificate {name}")
    if not replay:
        proof = redproof.prove(gold, graph, folder, timeout_ms=180000, lemmas=True)
        require(proof["status"] == "PROVED", f"binary proof failed: {proof['status']} {proof.get('reason')}")
    verified = redproof.replay(gold, graph, folder, timeout_ms=180000)
    require(verified["status"] == "PROVED" and verified["checked_bits"] == 4*len(board.outputs),
            "missing binary endpoint coverage")
    result = dict(format="minechip/hybrid4-binary-1", width=board.width, blocks=len(board.blocks),
                  integer=_truth_table(board),
                  **details, **{k: verified[k] for k in ("status", "checked_bits",
                     "physical_graph_sha256", "miter_sha256", "reference_sha256", "evidence_sha256")})
    result["hashes"] = {k: digest(folder / k) for k in (*payload, "redproof.json", "redproof.trace")}
    if not replay:
        save(folder / "summary.json", result)
    require(json.loads((folder / "summary.json").read_bytes()) == result, "changed certificate summary")
    return result


def load(folder):
    """Read the signed voxel image without invoking a router or native compiler.

    Use certify(board, folder, replay=True) for the independent semantic proof.
    """
    import json
    from pathlib import Path
    from tools.weave3_micro.meter import digest

    folder = Path(folder)
    manifest = json.loads((folder / "summary.json").read_bytes())
    for item in ("pins.json", "geometry.json"):
        require(digest(folder / item) == manifest["hashes"][item], f"changed binary image {item}")
    pins = json.loads((folder / "pins.json").read_bytes())
    cells = json.loads((folder / "geometry.json").read_bytes())
    blocks = {(x, y, z): raw for x, y, z, raw in cells}
    require(len(blocks) == len(cells) == manifest["blocks"]
            and pins["width"] == manifest["width"], "altered binary dimensions")
    return _board(pins["width"], blocks, *(list(map(tuple, pins[k]))
                                          for k in ("inputs", "outputs", "late")))
