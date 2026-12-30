"""A two-bit-per-pulse control group and a shared word, with identical external pins."""

from __future__ import annotations

from tempfile import TemporaryDirectory

from rededa import lvs, redproof, rtl
from rededa.pnr import forest, gated_word, near_bank
from rededa.pnr.clocktree import straight
from rededa.pnr.die import Geometry
from rededa.synth import cluster_logic

from .model import Fixture, check_pair


def _control(board, name, sockets, z):
    """Feed real control sockets from one lever, including each side's actual fanout."""
    tree = forest.plan(x for x, _, _ in sockets)
    lifts = near_bank._bit_lifts(tree)
    y = sockets[0][1] - 2 * lifts
    root = tree.location, y, z
    pin = tree.location, y, z - 1
    board.inputs[name] = pin
    board.put(pin, "lever[face=wall,facing=north]")
    board.solid(root, "clock" if name == "clk" else "input")
    root = forest.rise(board, root, lifts - near_bank._lifts(tree))
    leaves = near_bank._fan(board, 0, root, tree)
    for contact in sockets:
        straight(board, leaves[contact[0]], contact)


def _assemble(width, grain):
    """Align the same bits on the same four-block pitch for both organizations."""
    board = Geometry(clock="clk")
    tile = near_bank.fixture(gated_word.GatedWord(grain))
    controls = {"clk": [], "we": []}
    detached = {tile.inputs[name] for name in controls}
    for start in range(0, width, grain):
        def move(pos):
            return pos[0] + 4 * start, pos[1], pos[2]

        for pos, raw in tile.blocks.items():
            if pos not in detached:
                board.put(move(pos), raw)
        for name, sockets in controls.items():
            sockets.append(lvs.shift(move(tile.inputs[name]), lvs.SIDE["south"]))
        for i in range(grain):
            board.inputs[f"din[{start + i}]"] = move(tile.inputs[f"din[{i}]"])
            board.outputs[f"dout[{start + i}]"] = move(tile.outputs[f"dout[{i}]"])
            board.registers[f"word[{start + i}]"] = dict(q=move(tile.registers[f"word[{i}]"]["q"]))
    # The high WE approaches cross above, never through, the clock distributor.
    data = list(board.inputs)
    _control(board, "clk", controls["clk"], -4)
    _control(board, "we", controls["we"], -8)
    board.inputs = {name: board.inputs[name] for name in ("clk", "we", *data)}
    return board


def _reference(width):
    """Unconstrained per-bit next-state and asynchronous readback equations."""
    graph = rtl.Graph()
    graph.clock = "clk"
    we = graph.inputs["we"] = graph.make("IN", "we")
    for i in range(width):
        data, name = f"din[{i}]", f"word[{i}]"
        value = graph.inputs[data] = graph.make("IN", data)
        old = graph.state_bits[name] = graph.make("IN", name)
        graph.outputs[f"dout[{i}]"] = old
        graph.next_bits[name] = graph.make(
            "OR", graph.make("AND", we, value), graph.make("AND", -we, old)
        )
    return cluster_logic._reference(graph)


def _verify(board, width, grain):
    # No generator tags, gate list, write semantics or clock routes supplied to LVS.
    ports = dict(clock="clk", inputs=board.inputs, outputs=board.outputs,
                 registers=board.registers, near_banks=True)
    result = lvs.extract(ports, board.blocks)
    stats, cts = result.stats, result.stats["cts"]
    pulses = cts["bank_pulses"]
    if (len(pulses) != width // grain or cts["sinks"] != width or cts["skew_rt"]
            or {p["width_rt"] for p in pulses} != {4}
            or len(result.graph["write_enable"]) != width or stats["max_dust"]):
        raise ValueError("invalid physical word or write aperture")
    gold = _reference(width)
    with TemporaryDirectory() as folder:
        proof = redproof.prove(gold, result.graph, folder)
        if proof["status"] != "PROVED" or proof["checked_bits"] != 2 * width:
            raise ValueError(f"word correspondence failed: {proof}")
        replay = redproof.replay(gold, result.graph, folder)
    return dict(
        width=width, bits_per_pulse=grain, pulse_sources=len(pulses),
        enable_sockets=width // grain, control_sockets=2 * (width // grain),
        external_control_levers=2, clock_devices=cts["devices"],
        delay_rt=stats["delay_rt"], insertion_rt=cts["insertion_rt"],
        skew_rt=cts["skew_rt"], aperture_rt=pulses[0]["width_rt"],
        lvs="PASS", redproof={key: replay[key] for key in (
            "status", "checked_bits", "physical_graph_sha256", "miter_sha256",
            "reference_sha256", "evidence_sha256",
        )},
    )


def _vectors(width, cycles):
    """LSB first. Change data during holds as well as back-to-back enabled edges."""
    pattern = "1000011000000001"
    q = "0" * width
    seed = 0x7BC4D91F
    for cycle in range(cycles):
        seed = (1664525 * seed + 1013904223) & 0xFFFFFFFF
        value = {0: -1, 1: 0, 5: 0x55555555, 6: 0xAAAAAAAA}.get(cycle, seed)
        data = "".join(str((value >> bit) & 1) for bit in range(width))
        enable = pattern[cycle % len(pattern)]
        yield "0" + enable + data, q
        if enable == "1":
            q = data
        yield "1" + enable + data, q


def _pair(width, cycles):
    fixtures = []
    vectors = list(_vectors(width, cycles))
    for grain in (2, width):
        board = _assemble(width, grain)
        details = _verify(board, width, grain)
        details["enabled_cycles"] = sum(drive[1] == "1" for drive, _ in vectors[1::2])
        fixtures.append(Fixture(
            board.blocks, list(board.inputs.values()), list(board.outputs.values()),
            vectors.copy(), 2 * details["delay_rt"] + 4 + 16, details, group=2,
            late=[r["q"] for r in board.registers.values()],
        ))
    a, b = fixtures
    if a.inputs != b.inputs or a.outputs != b.outputs or a.late != b.late:
        raise ValueError("word comparison must preserve every external pin and storage position")
    a.period_gt = b.period_gt = max(a.period_gt, b.period_gt)
    return check_pair((a, b), cycles)


def pairs(cycles: int) -> dict[str, tuple[Fixture, Fixture]]:
    if type(cycles) is not int or cycles < 1:
        raise ValueError("expected a positive cycle count")
    return {f"word{width}": _pair(width, cycles) for width in (8, 16, 32)}
