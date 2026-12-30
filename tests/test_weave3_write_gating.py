"""Physical DFFE regressions. A functional truth cut alone does not pass."""

import json
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import closure, fabric, lvs, optimize, redproof, rtl, weave
from rededa.pnr import activity_route, compact_route, near_place
from rededa.synth import cluster_logic, native_cells, storage_cut, word_gate
from rededa.verify import preview


def _read(out, name):
    return json.loads((out / (name + ".json")).read_bytes())


def _enabled(width=8):
    g = rtl.Graph()
    g.clock = "edge"
    g.inputs = {n: g.make("IN", n) for n in ["stop", *(f"v[{i}]" for i in range(width))]}
    g.state_bits = {n: g.make("IN", n) for n in (f"q[{i}]" for i in range(width))}
    s = g.inputs["stop"]
    for i, (name, old) in enumerate(g.state_bits.items()):
        data = g.inputs[f"v[{i}]"]
        write = g.make("AND", -s, -data if i & 1 else data)
        g.next_bits[name] = g.make("OR", write, g.make("AND", s, old))
        g.outputs[f"out[{i}]"] = old
    return g


def test_signed_projection_is_private_preserves_aliases_and_replays(tmp_path):
    g = _enabled()
    g.initial_state = {"q[1]": 1}
    g.outputs["$write[0]"] = g.next_bits["q[0]"]
    original = (g.outputs.copy(), g.next_bits.copy(), len(g.nodes))
    work, ports = word_gate.project(g)
    assert ports.keys() == g.state_bits.keys()
    assert len(set(ports.values())) == 1
    assert not set(ports.values()) & g.outputs.keys()
    c = native_cells.bind(cluster_logic.cover(work), ports=ports)
    assert (g.outputs, g.next_bits, len(g.nodes)) == original
    assert c.outputs.keys() == g.outputs.keys()
    assert len(set(c.write_enable.values())) == 1
    assert list(c.word_strips.values()) == [tuple(c.state)]
    assert len(c.write_groups) == 1
    assert set(c.write_enable.values()) <= set(c.terminals)
    assert set(c.next.values()).isdisjoint(c.write_enable.values())
    before = c.as_dict()
    assert native_cells.bind(c).as_dict() == before
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == 17
    assert cluster_logic.certify(g, c, tmp_path, replay=True)["status"] == "PROVED"
    for word in ("100000000", "111111111"):
        events = defaultdict(list)
        activity_route.profile(c, 8, word, state_changes=events)
        assert not any(events.values())


@pytest.mark.parametrize("kind", ["set", "clear", "toggle", "no_hold"])
def test_cofactoring_requires_the_actual_old_bit(kind, tmp_path):
    g = _enabled(1)
    q = g.state_bits["q[0]"]
    a, b = g.inputs.values()
    g.next_bits["q[0]"] = {
        "set": g.make("OR", q, a),
        "clear": g.make("AND", q, b),
        "toggle": g.make("XOR", q, a),
        "no_hold": g.make("XOR", a, b),
    }[kind]
    c = native_cells.bind(fabric.cover(g, "factor"))
    assert bool(word_gate.landings(c)) is (kind != "no_hold")
    assert not c.write_enable and not c.word_strips
    assert cluster_logic.certify(g, c, tmp_path)["status"] == "PROVED"


@pytest.mark.parametrize("width", [1, 3, 7, 8, 9, 17, 32])
def test_only_complete_contiguous_measured_strips_get_a_clock(width, tmp_path):
    g = _enabled(width)
    work, ports = word_gate.project(g)
    c = native_cells.bind(cluster_logic.cover(work), ports=ports)
    assert len(c.write_enable) == width // 8 * 8
    assert len(word_gate.anchors(c)) == len(c.word_strips) == width // 8
    assert all(len(members) == 8 for members in c.word_strips.values())
    assert tuple(k for strip in c.word_strips.values() for k in strip) == tuple(c.state)[:width//8*8]
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == 2 * width


def test_hot_enable_restores_each_hold_equation_in_the_mapped_graph(tmp_path):
    g = _enabled(8)
    enable = g.make("OR", g.inputs["stop"], g.inputs["v[0]"])
    for i, (name, q) in enumerate(g.state_bits.items()):
        data = g.inputs[f"v[{(i + 1) % 8}]"]
        g.next_bits[name] = g.make(
            "OR", g.make("AND", enable, data), g.make("AND", -enable, q)
        )
    projected, ports = word_gate.project(g)
    assert len(ports) == 8
    c = native_cells.bind(cluster_logic.cover(projected), ports=ports)
    assert not c.write_enable and not c.word_strips
    assert not c.word_costs[0]["accepted"] and c.word_costs[0]["selected"] == 0
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == 16
    assert cluster_logic.certify(g, c, tmp_path, replay=True)["status"] == "PROVED"
    assert not word_gate._cost((1 << word_gate._SAMPLES) - 1)["accepted"]


@pytest.fixture(scope="module")
def physical_word(tmp_path_factory):
    folder = tmp_path_factory.mktemp("write-window")
    source = folder / "register.sv"
    source.write_text(
        "module sample(input clk, load, input [7:0] a, output reg [7:0] q);"
        "always @(posedge clk) if (load) q <= a; endmodule",
        encoding="utf8",
    )
    out = folder / "result"
    weave.compile_chip(
        [source], "sample", out, optimize.Options(), display=False,
        frontend="native", proof_engine="redproof-native",
    )
    assert closure.preflight(out, derive=True)["timing"]["static_sink_skew_gt"] == 0
    return out


def test_actual_voxels_prove_all_state_and_suppress_inactive_windows(physical_word, tmp_path):
    out = physical_word
    layout = _read(out, "layout")
    graph = _read(out, "netlist")
    assert set(graph["write_enable"]) == set(layout["registers"])
    assert len(layout["registers"]) == 8 and len(set(graph["write_enable"].values())) == 1
    assert _read(out, "route")["register_pitch"] == 6
    positions = [r["q"][0] for r in layout["registers"].values()]
    assert positions == list(range(positions[0], positions[0] + 48, 6))
    assert all("master" not in r and r["q"] == r["slave"] for r in layout["registers"].values())
    assert _read(out, "report")["formal"]["status"] == "PROVED"
    # Do not pass routing ownership, cell records, phase labels or a gate
    # list to LVS. Reconstruct conditional behavior from material alone.
    ports = {k: layout[k] for k in ("clock", "inputs", "outputs", "oscillator")}
    ports["registers"] = {k: {"q": r["q"]} for k, r in layout["registers"].items()}
    blocks = lvs.layout_blocks(layout)
    physical = lvs.extract(ports, blocks)
    assert physical.stats["max_dust"] == physical.stats["cts"]["skew_rt"] == 0
    assert len(physical.stats["cts"]["bank_pulses"]) == 1
    assert {v["width_rt"] for v in physical.stats["cts"]["bank_pulses"]} == {4}
    assert set(physical.graph["write_enable"]) == set(layout["registers"])
    words = (*range(8), 8, 16, 32, 64, 128, 0x55, 0xAA, 0xFF)
    for old, value, enable in product(words, words, (0, 1)):
        states = {f"q[{i}]": old >> i & 1 for i in range(8)}
        data = {f"a[{i}]": value >> i & 1 for i in range(8)}
        observed = physical.values(dict(data, load=enable), states)
        assert observed["outputs"] == states
        assert observed["next"] == {
            f"q[{i}]": (value if enable else old) >> i & 1 for i in range(8)
        }
    drives = {f"a[{i}]": 1 for i in range(8)}
    idle = preview.preview(layout, inputs=dict(drives, load=0), steps=2)
    active = preview.preview(layout, inputs=dict(drives, load=1), steps=2)
    assert idle["memory"]["opened"] == idle["memory"]["q_changes"] == 0
    assert active["memory"]["opened"] == active["memory"]["closed"] == 16
    assert active["memory"]["q_changes"] == 8
    assert all(row["close_gt"] - row["open_gt"] == 8 for row in active["memory"]["windows"])
    assert not active["warnings"] and not idle["warnings"]
    bad = deepcopy(physical.graph)
    a, b, *_ = bad["next"]
    bad["next"][a], bad["next"][b] = bad["next"][b], bad["next"][a]
    g = rtl.read_design([out / "input.sv"], "sample", frontend="native")
    assert redproof.prove(cluster_logic._reference(g), bad, tmp_path)["status"] == "COUNTEREXAMPLE"


@pytest.mark.parametrize("fault", ["lock", "phase", "width", "alias", "skew"])
def test_voxel_or_pin_fault_cannot_reuse_a_gate_certificate(physical_word, fault):
    layout = _read(physical_word, "layout")
    cells = list(layout["registers"].values())
    blocks = lvs.layout_blocks(layout)
    pulse, = _read(physical_word, "report")["cts"]["bank_pulses"]
    x, y, z = pulse["position"]
    if fault == "lock":
        del blocks[tuple(cells[0]["lock"])]
    elif fault == "phase":
        # The local pulse-inverting torch mounts on the eastern block.
        assert blocks[x - 1, y + 1, z] == "redstone_wall_torch[facing=west]"
        blocks[x - 1, y + 1, z] = "redstone_wall_torch[facing=east]"
    elif fault == "width":
        point = (x - 1, y, z + 1)
        assert "delay=1" in blocks[point]
        blocks[point] = blocks[point].replace("delay=1", "delay=2")
    elif fault == "skew":
        point = tuple(cells[0]["lock"])
        blocks[point] = blocks[point].replace("delay=1", "delay=2")
    else:
        cells[1]["q"] = cells[0]["q"]
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, blocks)


def test_ingress_duplicates_are_real_independent_buffers():
    from types import SimpleNamespace

    c = fabric.Circuit({"pin": 2}, {}, None, outputs={"read": 2, "write": 2})
    plan = near_place.ingress_plan(SimpleNamespace(ingress=c))
    assert c.outputs == {"read": 2, "write": 2} and not c.gates
    assert len(set(plan.c.outputs.values())) == 2
    assert all(plan.c.gates[v] == fabric.Gate((2,)) for v in plan.c.outputs.values())
    assert set(plan.c.outputs.values()) == set(plan.rows[-1])
    assert storage_cut.independent_contacts(plan.c) is plan.c


@pytest.mark.parametrize("pitch", [6, 8])
def test_delay_refinement_keeps_a_single_word_enable_on_its_center_slot(pitch):
    from rededa.pnr import checkpoint, negotiated, weave3

    g, ports = word_gate.project(_enabled(8))
    c = native_cells.bind(fabric.cover(g, "compact"), ports=ports)
    c.register_pitch = pitch
    plan = weave3.schedule(c)
    pack = negotiated.Packed(plan, *weave3.floorplan(plan).grid, iters=120)
    record = checkpoint.encode(pack, "compact", "weave3", 1)
    restored = negotiated.Packed(plan, *record["grid"], checkpoint=record)
    assert (restored.sites, restored.left, restored.fixed) == (pack.sites, pack.left, pack.fixed)
    with pytest.raises(ValueError, match="register pitch"):
        negotiated.Packed(plan, *record["grid"], checkpoint={**record, "register_pitch": 14 - pitch})
    broken = deepcopy(record)
    a, b, *_ = c.state
    broken["sites"][a], broken["sites"][b] = broken["sites"][b], broken["sites"][a]
    with pytest.raises(ValueError, match="write strip"):
        negotiated.Packed(plan, *record["grid"], checkpoint=broken)
    for axis in (0, 1):
        order, variables, left, anchors = compact_route.axis_order(pack, axis)
        copy = compact_route.apply_axis(pack, axis, variables, left, anchors, order.original)
        assert copy.coord == pack.coord and copy.left == pack.left
        assert len(word_gate.anchors(c)) == 1
        for name in word_gate.anchors(c):
            x, z = copy.sites[name]
            key = copy.plan.end(name), c.write_enable[name]
            assert (copy.left[key], copy.fixed[key]) == (
                (x + word_gate.control_offset(c)) // 2, z // 2 + 2,
            )


def test_explicit_narrow_frame_keeps_the_full_hold_logic(physical_word, tmp_path):
    source = physical_word / "input.sv"
    weave.compile_chip(
        [source], "sample", tmp_path, optimize.Options(grid=(28, 22, 4), cts="htree", effort="fast"),
        display=False, frontend="native", proof_engine="redproof-native",
    )
    report = _read(tmp_path, "report")
    assert report["formal"]["status"] == "PROVED" and report["formal"]["checked_bits"] == 16
    assert not report["cts"].get("bank_pulses") and not _read(tmp_path, "netlist").get("write_enable")
    layout = _read(tmp_path, "layout")
    physical = lvs.extract(layout)
    for bit in range(8):
        states = {f"q[{i}]": int(i == bit) for i in range(8)}
        data = {f"a[{i}]": int(i != bit) for i in range(8)}
        assert physical.values(dict(data, load=0), states)["next"] == states
        assert physical.values(dict(data, load=1), states)["next"] == {
            f"q[{i}]": int(i != bit) for i in range(8)
        }


def test_compact_master_and_direct_byte_share_one_tree(tmp_path):
    source = tmp_path / "register.sv"
    source.write_text(
        "module sample(input clk, load, input [7:0] a, output reg [7:0] q, output reg r);"
        "always @(posedge clk) if (load) q <= a; always @(posedge clk) r <= ^a; endmodule",
        encoding="ascii",
    )
    out = tmp_path / "board"
    weave.compile_chip([source], "sample", out, optimize.Options(effort="fast"), display=False)
    layout = _read(out, "layout")
    assert _read(out, "route")["register_pitch"] == 6
    physical = lvs.extract(layout)
    assert physical.stats["cts"]["skew_rt"] == 0
    assert len(physical.stats["cts"]["bank_pulses"]) == 1
    plain = layout["registers"]["r"]
    x, y, z = plain["master"]
    assert plain["slave"] == [x + 2, y, z]
    direct = layout["registers"]["q[0]"]
    u, h, w = direct["d"]
    for point in ((x + 1, y, z), (u, h - 1, w)):
        blocks = lvs.layout_blocks(layout)
        del blocks[point]
        with pytest.raises(lvs.RuleError):
            lvs.extract(layout, blocks)


def test_clock_checkpoint_respects_explicit_policy_even_when_it_spells_the_default():
    from rededa.pnr import checkpoint

    raw = dict(clock_policy=dict(cycle="capture", objective="wallclock", max_peak_per_gt=768))
    original = optimize.Options()
    options = replace(original, cts="htree")
    assert json.loads(json.dumps(asdict(options)))["cycle"] == "settled"
    assert json.loads(json.dumps(asdict(options)))["objective"] == "balanced"
    resumed = checkpoint.clock_options(options, raw)
    assert (resumed.cycle, resumed.objective, resumed.max_peak_per_gt) == ("capture", "wallclock", 768)
    explicit = replace(options, cycle="settled", objective="balanced", max_peak_per_gt=0)
    resumed = checkpoint.clock_options(explicit, raw)
    assert (resumed.cycle, resumed.objective, resumed.max_peak_per_gt) == ("settled", "balanced", 0)
    assert checkpoint.clock_options(resumed, raw) == resumed
    with pytest.raises(ValueError, match="board oscillator"):
        checkpoint.clock_options(replace(options, clock_source="external"), raw)


def test_sparse_clock_keeps_the_last_arm_and_reserves_both_tuning_ranges():
    from rededa.pnr import htree

    start = (1, 0, 1)
    steps = [((13, 0, 1), 6), ((13, 2, 9), 4), ((7, 4, 9), 3), ((7, 6, 12), 2)]
    occupied = set()
    short = htree._straighten(start, steps, occupied)
    assert short == [((7, 0, 1), 9), ((7, 2, 9), 4), ((7, 4, 9), 0), steps[-1]]
    assert sum(t for _, t in short) == sum(t for _, t in steps)
    assert (13, 1, 1) in occupied
    slow = [(pos, t * 4) for pos, t in steps]
    alternate = set()
    assert htree._straighten(start, slow, alternate) == slow
    assert (7, 1, 1) in alternate
    crossing = [((1, 0, 9), 4), ((1, 2, -5), 7), ((1, 4, -8), 2)]
    assert htree._straighten(start, crossing) == crossing


def test_early_write_deadlines_include_the_slowest_enable_and_all_overlapping_words():
    from rededa.pnr import fast_trunk, gated_word

    names = tuple(f"s[{k}]" for k in range(16))
    c = SimpleNamespace(
        register_pitch=6, cluster_cover="native", partition=object(), state=dict.fromkeys(names),
        next={k: n for n, k in enumerate(names)}, outputs={},
        word_strips={30: names[:8], 31: names[8:]},
        write_enable={k: 30 + i // 8 for i, k in enumerate(names)},
    )
    heights = {k: 4 if i < 4 else 10 if i < 8 else 16 for i, k in enumerate(names)}
    earliest = {**dict.fromkeys(range(16), 2), 30: 3, 31: 8}
    groups = {"a": names[:8], "b": names[8:]}
    position = gated_word.capture_heights(c, groups, heights, earliest)
    assert tuple(position.values()) == (4,) * 8 + (10,) * 8
    words = {"a": names[:4], "bridge": names[4:11], "b": names[11:]}
    assert set(gated_word.capture_heights(c, words, heights, earliest).values()) == {10}
    earliest[14] = 13
    assert set(gated_word.capture_heights(c, words, heights, earliest).values()) == {16}
    p = SimpleNamespace(plan=SimpleNamespace(c=c), gated_tops={24, 52, 80})
    tiers = [(i, y, ()) for i, y in enumerate((24, 52, 80, 108))]
    assert fast_trunk._tier_delays(p, tiers) == (1, {24: 28, 52: 14, 80: 0, 108: 1})


def test_capture_pressure_spreads_whole_strips_without_delaying_short_paths():
    from rededa.pnr import gated_word

    names = tuple(f"flag_{i}" for i in range(64))
    strips = {100 + i: names[8*i:8*i + 8] for i in range(8)}
    c = SimpleNamespace(
        state=dict.fromkeys(names), register_pitch=6, cluster_cover="native", partition=object(),
        next={name: i for i, name in enumerate(names)}, outputs={}, word_strips=strips,
        write_enable={name: k for k, group in strips.items() for name in group},
    )
    heights = {name: (4, 10, 16, 22)[i % 4] for i, name in enumerate(names)}
    depth = (3, 10, 9, 8, 7, 6, 5, 12)
    earliest = {**{i: depth[i // 8] for i in range(64)}, **dict.fromkeys(strips, 2)}
    result = gated_word.capture_heights(c, strips, heights, earliest)
    assert all(len({result[k] for k in group}) == 1 for group in strips.values())
    assert all(result[k] >= earliest[c.next[k]] for k in names)
    assert [result[group[0]] for group in strips.values()] == [4, 22, 16, 10, 10, 10, 10, 16]


def test_single_array_can_receive_complete_compact_rows_through_its_own_clearances():
    from rededa.frontend.source_set import resolve
    from rededa.pnr import gated_word, weave3
    from rededa.synth import near_flow

    source = Path(__file__).resolve().parents[1] / "examples" / "processor" / "micro8s.sv"
    _, opened = near_flow.infer(*resolve([source]), case_style="parallel", adder="auto")
    core = storage_cut.map_partition(storage_cut.split(opened, toggle_count=None), cover="native")
    assert len(core.partition.banks) == 1 and len(core.word_strips) == 8
    plan = weave3.schedule(core)
    for frame in weave3.frames(plan):
        try:
            permutation = near_place.order(core, frame.grid)
        except ValueError:
            continue
        locations = near_place._locations(core, frame.grid)
        sites = dict(zip(permutation, locations, strict=True))
        areas = near_place.regions(core, frame.grid)
        gated_word.validate(core, sites)
        assert all(near_place._eligible(core, sites[k], areas)
                   for k in core.state.keys() & core.ingress.inputs.keys())
        return
    pytest.fail("no frame admits the full set of shared register rows")


def test_elevated_local_q_is_physical_and_replays_without_a_base_copy(tmp_path, monkeypatch):
    from rededa.pnr import clustered

    original = clustered.schedule

    def lift(c, **kwargs):
        return original(c, **{**kwargs, "launch_fraction": 1.0})

    monkeypatch.setattr(clustered, "schedule", lift)
    source = Path(__file__).parent / "fixtures" / "weave3" / "mixed_word.sv"
    out, replay = tmp_path / "elevated", tmp_path / "replay"
    weave.compile_chip([source], "mixed_word", out, display=False)
    layout = _read(out, "layout")
    records = layout["registers"]
    low = records["left[0]"]["feedback"][1]
    x, y, z = records["left[6]"]["feedback"]
    assert y > low and (y - low) % 4 == 0
    assert records["right[6]"]["feedback"][1] == y
    cells = lvs.layout_blocks(layout)
    assert cells[x + 3, y, z].startswith("waxed_copper_bulb")
    assert not cells.get((x + 3, low, z), "").startswith("waxed_copper_bulb")
    assert lvs.extract(layout, cells).stats["cts"]["skew_rt"] == 0
    active = preview.preview(layout, inputs={"take": 1, "seed": 1}, steps=2)
    assert active["memory"]["opened"] == active["memory"]["closed"] == 64
    assert not active["warnings"]
    del cells[x, y, z - 1]
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, cells)
    weave.compile_chip([source], "mixed_word", replay,
                       optimize.Options(floorplan=str(out / "route.json")), display=False)
    for artifact in ("physical.json", "place.mcfunction", "osc.json"):
        assert (out / artifact).read_bytes() == (replay / artifact).read_bytes()


def test_two_memories_and_thirty_two_gated_bits_share_the_real_clock(tmp_path):
    source = Path(__file__).parent / "fixtures" / "weave3" / "mixed_word.sv"
    out = tmp_path / "result"
    weave.compile_chip(
        [source], "mixed_word", out, optimize.Options(), display=False,
        frontend="native", proof_engine="redproof-native",
    )
    layout = _read(out, "layout")
    report = _read(out, "report")
    assert report["formal"]["status"] == "PROVED" and report["formal"]["checked_bits"] == 176
    gating = report["core"]["compound"]["write_gating"]
    assert gating["widths"] == [32] and gating["strip_widths"] == [8] * 4
    assert gating["pulse_sources"] == 4 and len(report["cts"]["bank_pulses"]) == 6
    # Two shared inversions on each path, serving groups of four and
    # then pairs. No per-bit torch is allowed to run on an open window.
    lifts = [tuple(row[:3]) for row in layout["blocks"]
             if row[4] == "CLK.WORD" and "torch" in row[3]]
    assert len(lifts) == 6 * gating["pulse_sources"]
    broken = lvs.layout_blocks(layout)
    del broken[lifts[0]]
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, broken)
    assert len(layout["registers"]) == 168
    assert len(_read(out, "physical")["write_enable"]) == 160
    assert len(report["storage_boundaries"]) == 2
    assert all(b["status"] == "PROVED" for b in report["storage_boundaries"].values())
    replay = tmp_path / "replayed"
    weave.compile_chip(
        [source], "mixed_word", replay, optimize.Options(floorplan=str(out / "route.json")),
        display=False, frontend="native", proof_engine="redproof-native",
    )
    for artifact in ("physical.json", "place.mcfunction", "osc.json"):
        assert (out / artifact).read_bytes() == (replay / artifact).read_bytes()
    from rededa.pnr import checkpoint
    route = _read(out, "route")
    assert route["clock_planes"] == "weave/planes-1" and "clock_planes" not in route["ingress"]
    for key, value in (("clock_planes", False), ("clock_planes", "v2"),
                       ("ingress", dict(route["ingress"], clock_planes="weave/planes-1"))):
        probe = tmp_path / "invalid.json"
        probe.write_text(json.dumps(dict(route, **{key: value})), encoding="ascii")
        with pytest.raises(ValueError, match="clock plane"):
            checkpoint.settings(probe)
    for key, value in (("cycle", "short"), ("max_peak_per_gt", True), ("objective", "test")):
        broken = deepcopy(route)
        broken["clock_policy"][key] = value
        probe = tmp_path / "invalid.json"
        probe.write_text(json.dumps(broken), encoding="ascii")
        with pytest.raises(ValueError, match="clock policy"):
            checkpoint.settings(probe)
    timing = closure.preflight(out, derive=True)["timing"]
    assert timing["static_sink_skew_gt"] == 0 and timing["min_feedback_hold_rt"] >= 3
    link, = report["cts"]["clock_walls"]
    assert link["height"] >= 24 and link["arrival_rt"] == 9
    active = preview.preview(layout, inputs={"take": 1, "seed": 1}, steps=2)
    assert not active["warnings"]
    assert active["memory"]["opened"] == active["memory"]["closed"] == 64
    # A lit receiver, a broken shaft or a clock launch driven by a second
    # source would invalidate the single-transition level-restoration proof.
    receiver = tuple(link["receiver"])
    x, y, z = receiver
    for point, raw in (
        (receiver, "waxed_copper_bulb[lit=true]"),
        ((x, y + 3, z), "glass"),
        (tuple(link["launch"]), "repeater[facing=east,delay=1]"),
    ):
        blocks = lvs.layout_blocks(layout)
        assert blocks[point] != raw
        blocks[point] = raw
        with pytest.raises(lvs.RuleError):
            lvs.extract(layout, blocks)
