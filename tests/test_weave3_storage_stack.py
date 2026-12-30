"""Physical tests for overlapping RAMs, their write decks and a writable mask."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from rededa import lvs, optimize, weave
from rededa.pnr import checkpoint, forest, near_bank, near_bank_lvs, near_place, toggle_clock
from rededa.pnr.die import Geometry
from rededa.synth import near_flow
from rededa.verify import levels, preview, socket_proof, ticks


def test_copper_clock_arm_shares_its_prefix_and_balances_unequal_lengths():
    p = Geometry(clock="clk", base=24)
    root = (19, 14, -6)
    p.inputs["clk"] = (19, 14, -7)
    p.put(p.inputs["clk"], "lever[face=wall,facing=north]")
    p.solid(root, "clock")
    p.clock_stem = root, forest.rise(p, root, 2)
    p.clock_schedule = dict(insertion_rt=26)
    cell = near_bank.fixture(near_bank.make_toggle(q_y=20))
    sockets = []
    for i, x in enumerate((4, 10, 28)):
        def point(pos, dx=x, z=5 + 2 * i):
            return lvs.shift(pos, (dx, 0, z))

        for pos, raw in cell.blocks.items():
            if pos != cell.inputs["clk"]:
                p.put(point(pos), raw)
        p.inputs[f"en{i}"] = point(cell.inputs["toggle"])
        p.outputs[f"out{i}"] = point(cell.outputs["dout"])
        p.registers[f"q{i}"] = {k: point(v) if isinstance(v, tuple) else v
                                for k, v in cell.registers["q"].items()}
        sockets.append((x, 18, 5 + 2 * i))
    toggle_clock.connect(p, sockets)
    assert p.clock_schedule["shared_toggle_taps"] == 3
    e = lvs.Extractor(vars(p), p.blocks)
    e.trace_devices()
    result = near_bank_lvs.extract(e)
    assert result.stats["cts"]["skew_rt"] == 0
    assert {r["open_rt"] for r in e.reg.values()} == {26}
    assert len({r["source"] for r in e.reg.values()}) == 3
    # The same X trunk drives a closer tap before continuing to the far
    # one. A delay below the actual travel bound must be rejected.
    with pytest.raises(ValueError, match="balanced arrival"):
        list(toggle_clock._arm((19, 18, -6), sockets[:2], 2))


def test_single_strobe_stops_the_pulse_before_the_first_physical_fork():
    master = near_bank.make(range(8), 8, south_read=True)
    e, report = near_bank_lvs._probe(master)
    source, = {reg["source"] for reg in e.reg.values()}
    # Find the first branch from the extracted one-shot, without tags or a
    # supplied clock tree. A disabled edge must never reach this branch.
    node = source
    while True:
        children = [p for p in e.clocks if node in e.inputs_by_device[p]]
        if len(children) != 1:
            break
        node, = children
    assert len(children) >= 2
    inputs = {name: p for p, name in e.inputs.items()}
    state = dict.fromkeys(e.reg, 0)
    idle = levels.settled(e, {}, state)
    levels.passive_levels(e, idle)
    q = e.reg["mem[0][0]"]
    probes = dict(edge=source, fork=node, lock=q["lock"], value=q["q"])
    net = ticks.Network(preview.devices_for(e, idle), probes=probes)
    trace = net.run([
        (0, inputs["din[0]"], 15), (200, inputs["clk"], 15), (400, inputs["clk"], 0),
        (600, inputs["we"], 15), (800, inputs["clk"], 15), (1000, inputs["clk"], 0),
    ], 1200)

    def transitions(name):
        frames = trace["samples"]
        return [(b["gt"], b["signals"][name]) for a, b in zip(frames, frames[1:])
                if a["signals"][name] != b["signals"][name]]

    assert len(transitions("edge")) == 4
    branch = transitions("fork")
    assert len(branch) == 2 and branch[0][0] > 800
    opening = 800 + 2 * report.stats["cts"]["insertion_rt"]
    assert transitions("lock") == [(opening, 0), (opening + 8, 15)]
    assert transitions("value") == [(opening + 2, 15)]


@pytest.mark.parametrize("width, groups", [(16, 1), (32, 4)])
def test_compact_row_clock_keeps_the_same_real_four_tick_opening(width, groups):
    spec = near_bank.plan(range(4), width, groups, south_read=True)
    baseline = replace(spec, bits=tuple(forest.plan(t.leaves) for t in spec.bits))
    compact = near_bank.Array(spec, None)
    initial = near_bank.Array(baseline, None)
    assert compact.inputs == initial.inputs and compact.registers == initial.registers
    assert len(compact.blocks) < len(initial.blocks)
    after = near_bank_lvs.interface(compact)
    before = near_bank_lvs.interface(initial)
    assert after["clock_delay_rt"] == before["clock_delay_rt"]
    assert after["width_rt"] == before["width_rt"] == 4
    assert after["inputs"] == before["inputs"]


def test_mirrored_south_collector_shortens_the_real_address_path():
    ordinary = near_bank.make(range(8), 8, 2)
    tile = near_bank.make(range(8), 8, 2, south_read=True)
    axis = tile.low[0] + tile.high[0]
    near_bank.reflect(tile, axis)
    old = near_bank_lvs.interface(ordinary)
    new = near_bank_lvs.interface(tile)
    assert new["clock_delay_rt"] == old["clock_delay_rt"]
    assert new["width_rt"] == old["width_rt"] == 4
    assert len(tile.blocks) < len(ordinary.blocks)
    for name, pin in new["inputs"].items():
        if pin["kind"] == "read" or name.startswith("waddr"):
            assert pin["max_rt"] < old["inputs"][name]["max_rt"]
        else:
            assert pin["max_rt"] == old["inputs"][name]["max_rt"]
    assert tile.inputs["raddr[0]"][0] > tile.inputs["din[0]"][0]
    assert all(pos[2] == tile.high[2] for pos in tile.outputs.values())


def test_inward_collector_reads_both_ends_through_the_single_buffer(tmp_path):
    master = near_bank.make(range(8), 4, south_read=True, read_taps=(10, 20, 24, 38))
    west = near_bank_lvs.interface(master)
    assert west["width_rt"] == 4
    assert {p[1] for p in master.outputs.values()} == {master.base + 8}
    path = tmp_path / "proof"
    assert near_bank.prove(master, path)["checked_bits"] == 8 * 4 + 4
    assert near_bank.replay(path)["status"] == "PROVED"
    for invalid in ((10,), (8, 20, 24, 38), (10, 20, 23, 38), (10, 20, 24, 40)):
        with pytest.raises(ValueError, match="outside the bitline"):
            near_bank.make(range(8), 4, read_taps=invalid)


def test_reassigning_an_ingress_is_symmetric_and_keeps_both_shafts_open():
    sites = dict(used=(0, 40), spare=(8, 40), hole=(16, 40), switch=(24, 40))
    c = SimpleNamespace(
        program={}, ingress=SimpleNamespace(inputs={"used": 2}),
        partition=SimpleNamespace(banks=(1, 2), toggles=()),
    )
    pack = SimpleNamespace(
        plan=SimpleNamespace(c=c), sites=sites, areas={},
        lower_pins={"used": (4, 40), "input": (30, 40)},
        read_shafts={"data": (1, -1)}, read_lanes={"data": (18, 42)},
        read_turns={"data": (42, -6)},
    )
    allowed = near_place.movable_inputs(pack)
    assert allowed == {(0, 40), (8, 40)}
    for _ in range(2):
        sites["used"], sites["spare"] = sites["spare"], sites["used"]
        x, z = sites["used"]
        pack.lower_pins["used"] = x + 4, z
        assert near_place.movable_inputs(pack) == allowed
    assert sites["used"] == (0, 40)


_SOURCE = """module lookup(input [2:0] place, output reg [3:0] bits);
always @* case(place)
    3'd0: bits = 4'b0000;
    3'd1: bits = 4'b0001;
    3'd2: bits = 4'b1111;
    3'd3: bits = 4'b0010;
    3'd4: bits = 4'b0100;
    3'd5: bits = 4'b1000;
    default: bits = 4'b0110;
endcase
endmodule

module memory_pair(
    input wire clk, put0, put1,
    input wire [2:0] addr, wr,
    input wire [3:0] value,
    output wire [3:0] result
);
reg [3:0] bank_a [0:7];
reg [3:0] bank_b [0:7];
reg [3:0] first, second, delay, stage;
reg [2:0] pointer;
wire [3:0] data;
lookup lut(.place(pointer),.bits(data));
always @(posedge clk) begin
    if (put0) bank_a[wr] <= value;
    if (put1) bank_b[wr] <= delay;
    first <= bank_a[pointer];
    second <= bank_b[pointer];
    pointer <= addr;
    delay <= value;
    stage <= first ^ second ^ data;
end
assign result = stage;
endmodule
"""


@pytest.mark.parametrize("split_data", [False, True])
def test_two_rams_and_direct_socket_share_a_physical_projection(tmp_path, split_data, monkeypatch):
    rtl, out = tmp_path / "source.sv", tmp_path / "board"
    source = _SOURCE
    if split_data:
        # The deeper word array has another independently routed address
        # bit. This creates enough overlap for through-memory read shafts.
        source = (source.replace("bank_a [0:7]", "bank_a [0:15]")
                  .replace("clk, put0, put1,", "clk, put0, put1, hi,")
                  .replace("bank_a[wr]", "bank_a[{hi, wr}]")
                  .replace("bank_a[pointer]", "bank_a[{hi, pointer}]")
                  .replace("if (put0)", "if (put0 && (hi || put1))")
                  .replace("wr}] <= value", "wr}] <= first ^ (value & delay)")
                  .replace("bank_b[wr] <= delay", "bank_b[wr] <= delay ^ second"))
    rtl.write_text(source, encoding="ascii")
    weave.compile_chip([rtl], "memory_pair", out, display=False, proof_engine="redproof-native")
    layout = json.loads((out / "layout.json").read_bytes())
    report = json.loads((out / "report.json").read_bytes())
    assert report["formal"]["status"] == "PROVED"
    assert report["formal"]["checked_bits"] == len(layout["registers"]) + 4
    assert socket_proof.all_masks(layout, report)["contacts"] == 8 * 4
    assert report["drc_errors"] == report["clock_skew_rt"] == 0
    blocks = {tuple(v[:3]): v[3] for v in layout["blocks"]}
    # Neither launch labels nor macro placement are supplied to LVS.
    ports = {k: layout[k] for k in ("inputs", "outputs", "clock", "oscillator", "distributed_io")}
    ports["registers"] = {k: {"q": v["q"]} for k, v in layout["registers"].items()}
    ports["near_banks"] = True
    e = lvs.Extractor(ports, blocks)
    graph = e.extract()
    assert graph.stats["cts"]["skew_rt"] == 0
    assert len(graph.stats["cts"]["bank_pulses"]) == 2
    assert any(e.toggle_copies[k].get("wall_height") for k in layout["program_rom"]["address_q"])
    checked = near_flow.boundaries(out, layout, extractor=e)
    assert len(checked) == 2
    assert all(row["status"] == "PROVED" for row in checked.values())
    assert sorted(row["checked_bits"] for row in checked.values()) == [36, 68 if split_data else 36]
    # Derive the physical overlap from independently recovered storage Qs.
    a, b = (tuple(e.reg[k]["q"] for k in bank["names"].values())
            for bank in layout["near_banks"].values())
    assert {q[1] for q in b}.isdisjoint(q[1] for q in a)
    assert max(q[1] for q in (*a, *b)) < layout["program_rom"]["y"]
    # Mirrored tiles can put their Q rows on opposite sides of the
    # decoder. Compare the actual translated footprints just replayed.
    projections = []
    for i, bank in enumerate(layout["near_banks"].values()):
        bare = json.loads((out / "banks" / str(i) / "bare.json").read_bytes())
        dx, _, dz = bank["offset"]
        projections.append({(x + dx, z + dz) for x, _, z, _ in bare["blocks"]})
    assert projections[0] & projections[1]
    if split_data:
        rear = next(r for r in layout["near_banks"].values() if r["tier"] == 1)
        x, y, z = rear["outputs"]["dout[0]"]
        assert z == rear["inputs"]["din[0]"][2] > rear["inputs"]["raddr[0]"][2]
        # The only external load on this contact must be the first real
        # horizontal elbow. Its second turn enters the interstitial column.
        first, = [v for v in e.dirs if e.kind(v) == "redstone_wall_torch"
                  and lvs.shift(v, e.dirs[v]) == (x, y, z)]
        assert abs(x - first[0]) == 1
        assert any(e.kind((first[0], y + 1, z + dz)) == "redstone_wall_torch"
                   for dz in (-1, 1))
        route = checkpoint.settings(out / "route.json")
        low = route["ingress"]
        assert low["memory_mesh"] == "weave/ingress-1"
        keys = {tuple(v[:2]) for v in low["keys"]}
        sources = {tuple(v[:2]) for v in low["mesh"]["paths"]}
        sinks = {tuple(v[2:4]) for v in low["mesh"]["paths"]}
        elevated = {k for k in keys - sinks if k[0] > 0}
        assert elevated and len({k[0] for k in keys - sources}) > 1
        replay = tmp_path / "replay"
        decode = checkpoint._decode_mesh
        checked = []

        def guarded(pack, data):
            if getattr(pack.plan.c, "partition", None):
                # Copy shafts restrict the central clock inlet. Deferring
                # attachment until after this check can reject a legal wire.
                assert pack.lower_pins and pack.areas and pack.read_lanes
                checked.append(len(pack.lower_pins))
            return decode(pack, data)

        monkeypatch.setattr(checkpoint, "_decode_mesh", guarded)
        weave.compile_chip([rtl], "memory_pair", replay,
                           optimize.Options(floorplan=str(out / "route.json")),
                           display=False, proof_engine="redproof-native")
        assert checked
        for artifact in ("physical.json", "place.mcfunction", "osc.json"):
            assert (out / artifact).read_bytes() == (replay / artifact).read_bytes()
        # Neither movement of an elevated driver nor an unknown mesh
        # format is an allowed way to replay the signed set of electrodes.
        invalid = tmp_path / "moved.json"
        next(v for v in low["keys"] if tuple(v[:2]) in elevated)[2] += 1
        invalid.write_text(json.dumps(route), encoding="ascii")
        with pytest.raises(ValueError, match="moved register row"):
            weave.compile_chip([rtl], "memory_pair", tmp_path / "bad",
                               optimize.Options(floorplan=str(invalid)),
                               display=False, proof_engine="redproof-native")
        low["memory_mesh"] = "unrecognized"
        invalid.write_text(json.dumps(route), encoding="ascii")
        with pytest.raises(ValueError, match="elevated memory"):
            checkpoint.settings(invalid)
    # Damage a real southbound bitline. Its archive and tags remain intact.
    socket = next(iter(layout["near_banks"].values()))["outputs"]["dout[0]"]
    del blocks[tuple(socket)]
    with pytest.raises(lvs.RuleError):
        lvs.Extractor(ports, blocks).extract()
