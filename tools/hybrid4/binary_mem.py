"""Stage 1 binary RAM and register-file controls built from the Weave 3 arrays.

There is one independent physical read selector per read port. A single rising
write-clock aperture feeds every word through its actual WE and address gates.
The attached output locks have one shared, balanced capture tree.
"""

from __future__ import annotations

from dataclasses import dataclass
from graphlib import TopologicalSorter
from types import SimpleNamespace

from rededa import dualport, lvs, memrtl, multiport
from rededa.pnr.die import Geometry
from tools.weave3_micro.meter import require


@dataclass
class Memory:
    depth: int
    width: int
    reads: int
    blocks: dict
    inputs: list
    outputs: list
    late: list
    probes: dict


def _ports(depth, width, reads):
    require(depth == 16 and width in (8, 16, 32) and reads in (1, 2), "unqualified memory shape")
    bits = (depth - 1).bit_length()
    bus = dualport._bus
    index = [""] if reads == 1 else ["0", "1"]
    inputs = [
        *bus("din", width),
        *bus("waddr", bits),
        *(n for p in index for n in bus("raddr" + p, bits)),
        "we",
        "clk",
        "capture",
    ]
    outputs = [n for p in index for n in bus("dout" + p, width)]
    return inputs, outputs


def _raw(depth, width, reads):
    """Use the production arrays directly, before detachable package adapters."""
    ni, no = _ports(depth, width, reads)
    pins = SimpleNamespace(
        clock="clk",
        inputs=ni[:-2],
        outputs=no,
        state=dict.fromkeys(memrtl.state_names(depth, width)),
    )
    array = dualport._Array if reads == 1 else multiport._Array
    return array(pins, Geometry(clock="clk", base=0).pdk, depth, width, base=64)


def _receive(blocks, lanes):
    """Terminate native read conductors with one balanced aperture for all ports."""
    width = len(lanes[0])
    depth = max(0, (width - 1).bit_length() - 2)
    sinks, lights = [], []

    def put(x, y, z, raw):
        point = x, y, z
        require(point not in blocks, f"overlapping memory contacts at {point}")
        blocks[point] = raw
        return point

    def solid(x, y, z):
        return put(x, y, z, "cyan_concrete")

    def diode(x, y, z, facing, delay=1):
        require(1 <= delay <= 4, "invalid read capture delay")
        put(x, y - 1, z, "glass")
        return put(x, y, z, f"repeater[facing={facing},delay={delay}]")

    end = max(row[0][2] for row in lanes)
    roots = []

    def line(x0, x1, y, z):
        step = -1 if x1 < x0 else 1
        for x in range(x0 + step, x1 + step, step):
            if (x - x0) % 2:
                diode(x, y, z, "east" if step < 0 else "west")
            else:
                solid(x, y, z)

    def branch(x0, y, n, stages):
        z = end + 1 + 2 * stages
        mid = x0 + 2 * n - 4
        solid(mid, y - 2, z)
        if stages:
            for base in (x0, x0 + 2 * n):
                center = branch(base, y, n // 2, stages - 1)
                line(mid, center, y - 2, z)
                diode(center, y - 2, z - 1, "south")
        else:
            line(mid, x0 - 2, y - 2, z)
            line(mid, x0 + 4 * (n - 1) - 2, y - 2, z)
            for x in range(x0, x0 + 4 * n, 4):
                put(x - 2, y - 1, z, "redstone_torch")
                solid(x - 2, y, z)
                diode(x - 1, y, z, "west", n - abs(x - 2 - mid) // 2)
                sinks.append(diode(x, y, z, "north"))
                lights.append(put(x, y, z + 1, lvs.LAMP))
        return mid

    for row in lanes:
        x0, y, z0 = row[0]
        for i, (x, h, z) in enumerate(row):
            require((x, h, z) == (x0 + 4 * i, y, z0), "nonuniform read terminals")
            if blocks[x, y, z] == lvs.LAMP:
                blocks[x, y, z] = "cyan_concrete"
            require(lvs.conductor(blocks[x, y, z]), "not a read conductor")
            if z != end:
                require(z + 2 == end, "wrong read elevation")
                diode(x, y, z + 1, "north")
                solid(x, y, end)
        roots.append((branch(x0, y, width, depth), y - 2, end + 1 + 2 * depth))

    x, y, z = roots[0]
    if len(roots) == 2:
        require(roots[1] == (x - 2, y + 6, z), "unsupported secondary read plane")
        z += 4
        solid(x, y, z)
        for k in (1, 2):
            put(x - k, y + k - 1, z, "redstone_wall_torch[facing=west]")
            solid(x - k, y + k, z)
        for k in (3, 5):
            put(x - 2, y + k, z, "redstone_torch")
            solid(x - 2, y + k + 1, z)
        # The lower row budgets the upper arm's four torch inversions.
        for a, h, delay in ((x, y, 3), (x - 2, y + 6, 1)):
            diode(a, h, z - 1, "south", delay)
            solid(a, h, z - 2)
            diode(a, h, z - 3, "south", delay)
    pin = put(x, y, z + 1, "lever[face=wall,facing=south]")
    return pin, sinks, lights


def build(depth, width, reads):
    """All external bits are real levers and every returned bit has a sample lock."""
    raw = _raw(depth, width, reads)
    ni, no = _ports(depth, width, reads)
    lanes = [[raw.outputs[n] for n in no[i : i + width]] for i in range(0, len(no), width)]
    blocks = raw.blocks.copy()
    pin, holds, lamps = _receive(blocks, lanes)
    inputs = [raw.inputs[n] for n in ni[:-1]] + [pin]
    q = [raw.registers[k]["q"] for k in memrtl.state_names(depth, width)]
    return _board(depth, width, reads, blocks, inputs, lamps, q + holds)


def _board(depth, width, reads, blocks, inputs, outputs, late):
    board = Memory(depth, width, reads, blocks, inputs, outputs, late, {})
    _, _, _, held, live, _ = _trace(board)
    for role, row in (("live", live), ("held", held)):
        board.probes.update({(role, i): p for i, p in enumerate(row)})
    return board


def _trace(board):
    """Use only raw voxel states, terminal positions, and external bus dimensions."""
    ni, no = _ports(board.depth, board.width, board.reads)
    require(
        len(set(board.inputs)) == len(ni) and len(set(board.outputs)) == len(no),
        "missing or repeated memory pin",
    )
    ports = dict(
        inputs=dict(zip(ni, board.inputs, strict=True)),
        outputs=dict(zip(no, board.outputs, strict=True)),
        clock="clk",
        sram=True,
    )
    e = lvs.Extractor(ports, board.blocks)
    require(
        {p for p in e.kinds if e.kind(p) == lvs.LAMP} == set(board.outputs),
        "unreported output lamp",
    )
    require(
        all(
            k in lvs.TORCH | {"lever", "repeater", lvs.LAMP}
            or lvs.glass(k)
            or (lvs.conductor(k) and k != lvs.TIE)
            for k in e.kinds.values()
        ),
        "not a binary word array",
    )
    require(
        all(
            e.prop(p, "powered", "false") == "false"
            and e.prop(p, "locked", "false") == "false"
            and (k != lvs.LAMP or e.prop(p, "lit", "false") == "false")
            for p, k in e.kinds.items()
        ),
        "preloaded memory or capture data",
    )
    e.trace_devices()
    controls, outputs, leads = set(), [], []
    arrivals = []
    for p in board.outputs:
        (q,) = e.inputs_by_device[p]
        require(q in e.locks and e.delay[q] == 1, "missing R capture")
        (lead,) = e.inputs_by_device[q]
        outputs.append(q)
        leads.append(lead)
        delay = parity = 0
        side = e.locks[q]
        branch = set()
        while side != board.inputs[-1]:
            require(
                side not in branch
                and side not in e.locks
                and e.kind(side) in lvs.TORCH | {"repeater"},
                "unsafe capture branch",
            )
            controls.add(side)
            branch.add(side)
            parity ^= int(e.kind(side) in lvs.TORCH)
            delay += e.delay[side]
            (side,) = e.inputs_by_device[side]
        require(parity == 1, "wrong capture polarity")
        arrivals.append(delay)
    require(
        len(set(arrivals)) == 1 and len(outputs) == len(set(outputs)) == len(set(leads)),
        "skewed or shared capture",
    )
    require(
        not any(
            q in controls or q == board.inputs[-1]
            for p, refs in e.inputs_by_device.items()
            if p not in controls
            for q in refs
        ),
        "capture drives non-aperture data",
    )
    stored = sorted(e.locks.keys() - set(outputs), key=lambda p: (p[2], p[0], p[1]))
    require(
        len(stored) == board.width * board.depth and stored + outputs == board.late,
        "mismatched physical storage inventory",
    )
    x, y, z = stored[0]
    for i, q in enumerate(stored):
        row, bit = divmod(i, board.width)
        require(q == (x + 4 * bit, y, z + 4 * row), "damaged word cell pitch")
    # Independently extract the actual posedge waveform and every word-line
    # aperture. The terminal locks remain transparent in this first view.
    e.qpins = dict(zip(stored, memrtl.state_names(board.depth, board.width), strict=True))
    result_locks = {q: e.locks.pop(q) for q in outputs}
    from rededa.synth import wordcells

    physical = wordcells.extract(e)
    e.locks.update(result_locks)
    e.order = tuple(TopologicalSorter(e.inputs_by_device).static_order())
    return e, physical, stored, outputs, leads, arrivals[0]


def _physical_extent(e, active, programmed=()):
    keep = set(active)
    for p in active:
        k = e.kind(p)
        if p in programmed:
            keep.add(lvs.shift(p, lvs.SIDE["south"]))
        elif k == "lever":
            require(e.prop(p, "face") == "wall", "unexpected lever mount")
            keep.add(lvs.shift(p, e.facing(p), -1))
        elif k in lvs.TORCH:
            keep.add(lvs.shift(p, e.dirs[p]))
        elif k == "repeater":
            keep.add(lvs.shift(p, lvs.DOWN))
            keep.add(lvs.shift(p, e.dirs[p]))
    return keep


def _live_points(board, e, phy, storage, outputs):
    """Qualify every active device and independently find each per-row read mask."""
    roots = [
        *board.outputs,
        *e.locks.values(),
        *(r["d"] for r in phy.stats["clock_paths"].values()),
    ]
    seen = set()
    while roots:
        p = roots.pop()
        if p not in seen:
            seen.add(p)
            roots.extend(e.inputs_by_device[p])
    require(seen == set(e.order), "undriven or unused binary device")
    require(_physical_extent(e, seen) == board.blocks.keys(), "unobserved memory backing")
    width = board.width
    aw = (board.depth - 1).bit_length()
    row_masks = {((1 << aw) - 1) << (width + (r + 1) * aw): r for r in range(board.reads)}
    input_deps = {p: 1 << i for i, p in enumerate(board.inputs)}
    state_deps = {p: 1 << i for i, p in enumerate(storage)}
    masks = {}
    for p in e.order:
        fan = e.inputs_by_device[p]
        a, f = state_deps.get(p, 0), input_deps.get(p, 0)
        for ref in fan:
            a |= state_deps[ref]
            f |= input_deps[ref]
        state_deps[p], input_deps[p] = a, f
        if a.bit_count() == 1 and f and len(fan) > 1:
            require(
                e.kind(p) in lvs.TORCH and len(fan) == 2 and f in row_masks,
                "malformed per-row read mask",
            )
            key = row_masks[f], a.bit_length() - 1
            require(key not in masks, "duplicate read mask")
            masks[key] = p
    require(len(masks) == board.reads * len(storage), "missing independent per-bit read gate")
    for i, q in enumerate(outputs):
        port, bit = divmod(i, width)
        expected = sum(1 << (row * width + bit) for row in range(board.depth))
        require(
            state_deps[q] == expected and row_masks.get(input_deps[q]) == port,
            "foreign fan-in on read contact",
        )
    return masks


def _timing(board, e, phy, storage, leads, aperture):
    """Conservative RT bounds from independent launch sets, without harness quiet time."""
    cts = phy.stats["cts"]
    pulse = cts["pulse_source"]
    paths = phy.stats["clock_paths"]
    require(
        cts["pulse_width_rt"] == 8
        and cts["banks"] == 1
        and len(paths) == board.depth * board.width,
        "not a single physical write pulse",
    )

    def propagate(starts):
        arrival = dict(starts)
        for p in e.order:
            if p in arrival:
                continue
            preds = [arrival[q] for q in e.inputs_by_device[p] if q in arrival]
            if preds:
                arrival[p] = max(preds) + e.delay.get(p, 0)
        return arrival

    setup = propagate(dict.fromkeys(board.inputs[:-2], 0))
    write = propagate({p: paths[e.qpins[p]]["open_rt"] + 1 for p in storage})
    reads = propagate(dict.fromkeys(board.inputs[board.width + 4 : -3], 0))
    close = propagate({board.inputs[-3]: 0})
    fall = propagate({board.inputs[-2]: 0})
    # The disjoint arms never produce an active falling-edge pulse.
    phases = [
        max(setup.values()),
        max(cts["last_close_rt"], max(write.values())),
        fall[pulse],
        max(close.values()),
        aperture + 1,
        aperture,
    ]
    return dict(
        delay_rt=phy.stats["delay_rt"],
        capture_rt=aperture + 1,
        capture_skew_rt=0,
        address_to_data_rt=max(reads[q] for q in leads),
        write_to_data_rt=max(write[q] for q in leads),
        phase_bounds_rt=phases,
        six_phase_bound_rt=sum(phases),
        write_open_rt=cts["insertion_rt"],
        last_close_rt=cts["last_close_rt"],
        write_skew_rt=cts["skew_rt"],
        pulse_width_rt=cts["pulse_width_rt"],
        pulse_source=list(pulse),
    )


def extract(board):
    """Derive a six-phase transition from the recovered word and R lock equations.

    The production pulse audit establishes a single positive event. Its free
    event bit now permits a second, no-edge case. Re-evaluate the recovered
    read cone with committed Q to represent the capture after word closure.
    """
    e, phy, storage, outputs, leads, aperture = _trace(board)
    masks = _live_points(board, e, phy, storage, outputs)
    graph, nodes, ids = phy.graph, phy.graph["nodes"], phy.ids
    stats = _timing(board, e, phy, storage, leads, aperture)
    pulse = ids[tuple(stats["pulse_source"])]
    require(nodes[pulse] == ["TRUE", []], "missing physical pulse cut")
    nodes[pulse] = ["IN", []]
    graph["inputs"]["clk"] = pulse
    graph["clock"] = "memory_transaction"

    def alloc(op, pins, point):
        key = len(nodes) + 1
        nodes[key] = [op, list(pins)]
        graph["positions"][key] = point
        return key

    updated = {ids[q]: graph["next"][e.qpins[q]] for q in storage}

    def post(node):
        if node in updated:
            return updated[node]
        op, args = nodes[node]
        require(op != "STATE", "unbound read-state cut")
        parents = [post(p) for p in args]
        if parents == args:
            updated[node] = node
        else:
            updated[node] = alloc(op, parents, graph["positions"][node])
        return updated[node]

    pins = {}
    for i, q in enumerate(storage):
        path = phy.stats["clock_paths"][e.qpins[q]]
        require(path["q"] == q and path["lock"] == e.locks[q], "incorrect word lock")
        hold, update = nodes[updated[ids[q]]][1]
        pins[f"disabled{i}"] = ids[path["lock"]]
        pins[f"input{i}"] = ids[path["d"]]
        pins[f"retain{i}"] = hold
        pins[f"write{i}"] = update
        for j in range(board.reads):
            tap = ids[masks[j, i]]
            pins[f"sense{j}_{i}"] = tap
            pins[f"post_sense{j}_{i}"] = post(tap)
    for i, (data, q, lamp) in enumerate(zip(leads, outputs, board.outputs, strict=True)):
        old = graph["state"][f"sample{i}"] = alloc("STATE", [], q)
        before = ids[data]
        after = post(before)
        require(
            nodes[ids[q]] == ["BUF", [before]] and nodes[ids[lamp]] == ["BUF", [ids[q]]],
            "bypassed output storage",
        )
        nodes[ids[q]] = ["MUX", [after, old, ids[e.locks[q]]]]
        graph["next"][f"sample{i}"] = ids[q]
        pins.update(
            {
                f"before{i}": before,
                f"live{i}": after,
                f"held{i}": ids[q],
                f"lamp{i}": ids[lamp],
                f"closed{i}": ids[e.locks[q]],
            }
        )
    graph["outputs"] = pins
    graph["initial_state"] = dict.fromkeys(graph["state"], 0)
    return graph, dict(
        **stats,
        lvs="PASS",
        physical_nodes=len(nodes),
        encoding="binary",
        data_tracks=board.width * (board.reads + 1),
        memory_cells=len(storage),
        sense_masks=len(masks),
        output_locks=len(outputs),
        materials=phy.stats["materials"],
    )


def _reference(depth, width, reads):
    """Unrestricted data, address, old memory, edge, WE, sample and old output words."""
    from rededa import logic, rtl
    from rededa.synth.cluster_logic import _reference as lower

    ni, no = _ports(depth, width, reads)
    storage = memrtl.state_names(depth, width)
    states = [*storage, *(f"sample{i}" for i in range(len(no)))]
    g = rtl.Graph()
    g.clock = "memory_transaction"
    g.inputs = {k: g.make("IN", k) for k in ni}
    g.state_bits = {k: g.make("IN", k) for k in states}
    g.initial_state = dict.fromkeys(states, 0)
    op = logic.Logic(g, "ripple")
    inp = list(g.inputs.values())
    data, addr = inp[:width], inp[width:-3]
    we, rising, capture = inp[-3:]
    bits = (depth - 1).bit_length()

    def row(port, index):
        pins = addr[port * bits : (port + 1) * bits]
        return g.make("AND", *(u if index >> i & 1 else -u for i, u in enumerate(pins)))

    old, new = {}, {}
    for i, key in enumerate(storage):
        r, k = divmod(i, width)
        current = g.state_bits[key]
        select = g.make("AND", we, rising, row(0, r))
        result = g.next_bits[key] = op.mux(select, data[k], current)
        g.outputs[f"disabled{i}"] = -select
        g.outputs[f"input{i}"] = data[k]
        g.outputs[f"retain{i}"] = g.make("AND", -select, current)
        g.outputs[f"write{i}"] = g.make("AND", select, data[k])
        for j in range(reads):
            enabled = row(j + 1, r)
            old[j, i] = g.outputs[f"sense{j}_{i}"] = g.make("AND", enabled, current)
            new[j, i] = g.outputs[f"post_sense{j}_{i}"] = g.make("AND", enabled, result)
    for i in range(len(no)):
        port, k = divmod(i, width)
        before, after = [
            g.make("OR", *(mask[port, j * width + k] for j in range(depth))) for mask in (old, new)
        ]
        name = f"sample{i}"
        held = g.next_bits[name] = op.mux(capture, after, g.state_bits[name])
        g.outputs.update(
            {
                f"before{i}": before,
                f"live{i}": after,
                f"held{i}": held,
                f"lamp{i}": held,
                f"closed{i}": -capture,
            }
        )
    return lower(g)


def _bits(value, width):
    return f"{value:0{width}b}"[::-1]


def _read(board, drive, held, memory):
    """Evaluate public pins at the end of one settled phase. No state advancement."""
    require(
        len(drive) == len(board.inputs)
        and len(held) == len(board.outputs)
        and not set(drive + held) - {"0", "1"},
        "wrong memory interface",
    )
    mask = 1 << board.width
    require(
        len(memory) == board.depth and all(0 <= word < mask for word in memory),
        "incomplete memory image",
    )
    width = board.width
    aw = (board.depth - 1).bit_length()
    addresses = [int(drive[i : i + aw][::-1], 2) for i in range(width, len(drive) - 3, aw)]
    if drive[-3:-1] == "11":
        require(memory[addresses[0]] == int(drive[:width][::-1], 2), "missing post-write value")
    live = "".join(_bits(memory[i], width) for i in addresses[1:])
    require(drive[-1] == "0" or held == live, "capture expected a different read value")
    return live


def probes(board):
    """One physical contact before and one after each output lock, in port order."""
    _, _, _, locks, live, _ = _trace(board)

    def expected(drive, held, memory):
        return (_read(board, drive, held, memory) + held).replace("1", "f")

    return live + locks, expected


def _levels(board):
    e, phy, storage, outputs, leads, _ = _trace(board)
    gates = [
        (p, e.inputs_by_device[p], e.kind(p) in lvs.TORCH)
        for p in e.order
        if p not in e.inputs and p not in e.locks
    ]

    def values_at(drive, held, memory):
        live = _read(board, drive, held, memory)
        values = dict(zip(board.inputs, map(int, drive), strict=True))
        values.update(zip(outputs, map(int, held), strict=True))
        for i, p in enumerate(storage):
            word, bit = divmod(i, board.width)
            values[p] = memory[word] >> bit & 1
        for p, refs, inv in gates:
            values[p] = inv ^ any(values[q] for q in refs)
        require(all(values[e.locks[q]] for q in storage), "non-quiescent physical word lock")
        require(all(values[e.locks[q]] == (drive[-1] == "0") for q in outputs), "unstable R lock")
        require(
            "".join(str(int(values[p])) for p in leads) == live
            and "".join(str(int(values[p])) for p in board.outputs) == held,
            "read-plane state differs from the logical memory",
        )
        return values

    return e, phy, values_at


def imager(board):
    """Replay every torch, diode and latch from the end-of-phase memory tuple."""
    from .binary import _state

    e, _, levels = _levels(board)
    cells = [(p, raw, e.locks.get(p)) for p, raw in board.blocks.items()]

    def at(drive, held, memory):
        values = levels(drive, held, memory)
        return {p: _state(raw, values.get(p, 0), values.get(side, 0)) for p, raw, side in cells}, {}

    return at


def image(board, drive, held, memory):
    return imager(board)(drive, held, memory)


def transient(board):
    """Reattach all Q and R contacts. Exercise actual raw rising and falling clock arms."""
    from rededa.verify import memory_ticks, preview
    from rededa.verify.ticks import Network

    e, phy, levels = _levels(board)
    width, depth = board.width, board.depth
    held = "0" * len(board.outputs)
    memory = [0] * board.depth
    idle = levels("0" * len(board.inputs), held, memory)
    devices = preview.devices_for(e, idle)
    watch = dict(enumerate(board.outputs))
    monitor = memory_ticks.WordMonitor(phy.stats, devices, watch, 8192, [])
    net = Network(devices, probes=watch, trace_limit=8192, event_limit=10_000_000, monitor=monitor)
    seq = []
    for i in range(depth * 2):
        row, enabled = i % depth, int(i < depth)
        word = ((0xA5A5A5A5 ^ (row * 0x11111111)) if enabled else 0) % (1 << width)
        if not enabled:
            word = memory[row] ^ ((1 << width) - 1)
        reads = [row, (row * 5 + 1) % depth][: board.reads]
        wordpins = _bits(word, width) + "".join(_bits(v, 4) for v in (row, *reads))
        for wr, clk, cap in (
            (enabled, 0, 0),
            (enabled, 1, 0),
            (enabled, 0, 0),
            (0, 0, 0),
            (0, 0, 1),
            (0, 0, 0),
        ):
            if wr and clk:
                memory[row] = word
            if cap:
                held = "".join(_bits(memory[k], width) for k in reads)
            seq.append((wordpins + f"{wr}{clk}{cap}", held))
    period = phy.stats["delay_rt"] * 2 + 64
    drives = (
        (1 + i * period, p, 15 * int(v))
        for i, (bits, _) in enumerate(seq)
        for p, v in zip(board.inputs, bits, strict=True)
    )
    trace = net.run(drives, len(seq) * period)
    report = monitor.report(net)
    require(
        not trace["pending"] and not (trace["warning_counts"].keys() - {"GLITCH"}),
        f"unsettled memory: {trace['warning_counts']}",
    )
    cells = report["memory"]
    require(
        cells["opened"] == cells["closed"] == width * depth
        and not cells["active"]
        and len(cells["pulses"]) == 2 * depth,
        "disabled clock opened extra cells",
    )
    final = dict(
        zip(
            memrtl.state_names(depth, width),
            map(int, "".join(_bits(u, width) for u in memory)),
            strict=True,
        )
    )
    require(report["final_state"] == final, "post-write state changed on a disabled pulse")
    last, cursor = "0" * len(board.outputs), 0
    samples = trace["samples"]
    for i, (_, want) in enumerate(seq):
        while cursor + 1 < len(samples) and samples[cursor + 1]["gt"] <= (i + 1) * period:
            cursor += 1
            state = samples[cursor]["signals"]
            value = "".join(str(int(bool(state[j]))) for j in range(len(last)))
            require(
                (i % 6 == 4 or value == last)
                and all(a == b or b == c for a, b, c in zip(last, value, want, strict=True)),
                f"extra read edge at phase {i}",
            )
            last = value
        require(last == want, f"read did not settle in phase {i}")
    return dict(
        status="PASS",
        transactions=2 * depth,
        enabled=depth,
        disabled=depth,
        windows=cells["closed"],
        pulses=len(cells["pulses"]),
        extra_output_edges=0,
        internal_warnings=trace["warning_counts"].get("GLITCH", 0),
    )


def _address_table(board, graph):
    """Packed independent integer evidence for all addresses and control combinations.

    Old words, old R and D vary across rows. RedProof separately keeps each
    bit of those words unrestricted, including in every inactive bus branch.
    """
    from hashlib import sha256
    import numpy as np

    width, depth = board.width, board.depth
    aw = (depth - 1).bit_length()
    control_bits = aw * (1 + board.reads) + 3
    rows = np.arange(1 << control_bits, dtype=np.uint64)
    universe = (1 << len(rows)) - 1
    row_mask = (1 << width) - 1
    wa = rows & (depth - 1)
    ra = [(rows >> (aw * (1 + i))) & (depth - 1) for i in range(board.reads)]
    write, event, capture = [(rows >> (control_bits - 3 + i)) & 1 for i in range(3)]
    data = ((rows * 0x65FF71E3) ^ (rows >> 5) ^ 0x93C5) & row_mask
    contents = [((rows * 0x3C79AC49) ^ ((j + 1) * 0x8571EDAD)) & row_mask for j in range(depth)]
    held = [((rows * 0x9315A1BB) ^ ((j + 1) * 0x18A0D515)) & row_mask for j in range(board.reads)]
    updated = [
        np.where((wa == r) & ((write & event) == 1), data, old) for r, old in enumerate(contents)
    ]

    def bits(number, n):
        for i in range(n):
            yield int.from_bytes(
                np.packbits((number >> i) & 1, bitorder="little").tobytes(), "little"
            )

    ni, no = _ports(depth, width, board.reads)
    fields = [*bits(data, width), *bits(rows, control_bits)]
    inputs = {graph["inputs"][k]: v for k, v in zip(ni, fields, strict=True)}
    saved = [v for word in (*contents, *held) for v in bits(word, width)]
    state_names = [*memrtl.state_names(depth, width), *(f"sample{i}" for i in range(len(no)))]
    state = {graph["state"][k]: v for k, v in zip(state_names, saved, strict=True)}
    vals = inputs | state
    table = graph["nodes"]
    for n in TopologicalSorter({n: args for n, (_, args) in table.items()}).static_order():
        if n in vals:
            continue
        op, args = table[n]
        if op == "NOT":
            value = vals[args[0]] ^ universe
        elif op in ("BUF", "OR"):
            value = 0
            for k in args:
                value |= vals[k]
        elif op == "MUX":
            opened, closed, lock = (vals[i] for i in args)
            value = (opened & ~lock) | (closed & lock)
        else:
            raise ValueError(f"unsupported binary truth-table gate {op}")
        vals[n] = value
    digest = sha256()

    def check(node, value):
        require(vals[node] == value, "address or gate mismatch in recovered memory")
        digest.update(value.to_bytes(len(rows) // 8, "little"))

    for i, key in enumerate(state_names[: depth * width]):
        row, bit = divmod(i, width)
        check(graph["next"][key], next(bits(updated[row] >> bit, 1)))
    for j, address in enumerate(ra):
        live = np.choose(address.astype(np.int64), updated)
        sample = np.where(capture, live, held[j])
        for k, (data_bit, output) in enumerate(
            zip(bits(live, width), bits(sample, width), strict=True)
        ):
            i = j * width + k
            check(graph["outputs"][f"live{i}"], data_bit)
            check(graph["outputs"][f"lamp{i}"], output)
            check(graph["next"][f"sample{i}"], output)
    return dict(
        rows=len(rows),
        address_combinations=depth ** (board.reads + 1),
        control_combinations=8,
        sha256=digest.hexdigest(),
    )


def certify(board, folder, *, replay=False):
    """Bind independently recovered contacts, GT checks and verified RedProof traces."""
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
    gold = _reference(board.depth, board.width, board.reads)
    data = {
        "geometry.json": [[*p, raw] for p, raw in sorted(board.blocks.items())],
        "pins.json": dict(
            depth=board.depth,
            width=board.width,
            reads=board.reads,
            inputs=board.inputs,
            outputs=board.outputs,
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
            f"changed memory certificate {name}",
        )
    if not replay:
        result = redproof.prove(gold, graph, folder, timeout_ms=180000, lemmas=True)
        require(result["status"] == "PROVED", f"memory proof failed: {result['status']}")
    checked = redproof.replay(gold, graph, folder, timeout_ms=180000)
    expected = board.depth * board.width * (5 + 2 * board.reads) + 6 * board.width * board.reads
    require(
        checked["status"] == "PROVED" and checked["checked_bits"] == expected,
        "incomplete read masks, write masks, storage or output coverage",
    )
    summary = dict(
        format="minechip/hybrid4-binary-memory-1",
        depth=board.depth,
        width=board.width,
        reads=board.reads,
        blocks=len(board.blocks),
        **details,
        integer=_address_table(board, graph),
        transient=transient(board),
        **{
            k: checked[k]
            for k in (
                "status",
                "checked_bits",
                "physical_graph_sha256",
                "miter_sha256",
                "reference_sha256",
                "evidence_sha256",
            )
        },
    )
    summary["hashes"] = {k: digest(folder / k) for k in (*data, "redproof.json", "redproof.trace")}
    if not replay:
        save(folder / "summary.json", summary)
    require(
        json.loads((folder / "summary.json").read_bytes()) == summary,
        "changed binary memory result",
    )
    return summary


def load(folder):
    """Restore a raw image. certify(..., replay=True) verifies the full proof."""
    from pathlib import Path
    import json
    from tools.weave3_micro.meter import digest

    folder = Path(folder)
    info = json.loads((folder / "summary.json").read_bytes())
    for key in ("geometry.json", "pins.json"):
        require(digest(folder / key) == info["hashes"][key], "changed memory image")
    p = json.loads((folder / "pins.json").read_bytes())
    cells = json.loads((folder / "geometry.json").read_bytes())
    blocks = {(x, y, z): raw for x, y, z, raw in cells}
    require(
        len(cells) == len(blocks) == info["blocks"]
        and all(p[k] == info[k] for k in ("depth", "width", "reads")),
        "wrong memory dimensions",
    )
    return _board(
        p["depth"],
        p["width"],
        p["reads"],
        blocks,
        *(list(map(tuple, p[k])) for k in ("inputs", "outputs", "late")),
    )


def estimate(board, vectors, *, warmup=0, sentinel=0):
    """Estimate active-to-quiet phase lengths with the calibrated GT event network.

    This is only an offline planning estimate. It includes the minimum 16 GT
    dwell, 14 GT quiet window and the tick between sampling and the next drive.
    No estimate is eligible for Java wall-clock scoring.
    """
    from rededa.verify import preview
    from rededa.verify.ticks import Network

    rows = [v.pins if hasattr(v, "pins") else tuple(v) for v in vectors]
    first = 6 * warmup
    stop = len(rows) - 6 * sentinel
    require(0 <= first < stop <= len(rows) and not len(rows) % 6, "invalid six-phase interval")
    e, phy, levels = _levels(board)
    idle = levels("0" * len(board.inputs), "0" * len(board.outputs), (0,) * board.depth)
    devices = preview.devices_for(e, idle)
    slot = 2 * phy.stats["delay_rt"] + 64
    output = dict(zip(board.outputs, range(len(board.outputs)), strict=True))
    last = [0] * len(rows)
    lamp_times = []
    activity = [0] * 6

    class Changes:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            i, dt = divmod(net.now - 1, slot)
            last[i] = dt
            if first <= i < stop:
                activity[i % 6] += 1
            if p in output:
                require(
                    i % 6 == 4 and rows[i][1][output[p]] == str(int(bool(value))),
                    "extra or misaligned output edge in tick model",
                )
                if first <= i < stop:
                    lamp_times.append((i, dt if value else dt - 4))

    def drives():
        previous = "0" * len(board.inputs)
        for i, (drive, _) in enumerate(rows):
            for p, a, b in zip(board.inputs, previous, drive, strict=True):
                if a != b:
                    yield i * slot + 1, p, 15 * int(b)
            previous = drive

    network = Network(
        devices,
        probes=dict(enumerate(board.outputs)),
        monitor=Changes(),
        trace_limit=100_000,
        event_limit=10_000_000,
    )
    result = network.run(drives(), len(rows) * slot)
    require(
        not result["pending"] and not result["warning_counts"] and max(last) + 14 < slot,
        "unsettled binary memory model",
    )
    frames = result["samples"]
    cursor = 0
    for i, (_, desired) in enumerate(rows):
        while cursor + 1 < len(frames) and frames[cursor + 1]["gt"] <= (i + 1) * slot:
            cursor += 1
        states = frames[cursor]["signals"]
        require(
            "".join(str(int(bool(states[j]))) for j in range(len(desired))) == desired,
            f"unstable memory read response at phase {i}",
        )
    durations = [1 + max(16, k + 14) for k in last]
    frames = durations[first:stop]
    count = len(frames) // 6
    phase_gt = [sum(frames[k::6]) / count for k in range(6)]
    return dict(
        source="offline GT model",
        transactions=count,
        phase_gt=phase_gt,
        mean_gt=sum(frames) / count,
        peak_gt=max(sum(frames[k : k + 6]) for k in range(0, len(frames), 6)),
        changes_per_phase=[v / count for v in activity],
        all_rows=sum(durations),
        end_to_end_rt=max((sum(durations[i - 4 : i]) + dt for i, dt in lamp_times), default=0) / 2,
        capture_rt=max((dt for _, dt in lamp_times), default=0) / 2,
    )
