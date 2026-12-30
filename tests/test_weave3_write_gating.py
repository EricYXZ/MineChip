"""Physical DFFE regressions. A functional truth cut alone does not pass."""

import json
from collections import defaultdict
from copy import deepcopy
from itertools import product
from pathlib import Path

import pytest

from rededa import closure, fabric, lvs, optimize, redproof, rtl, weave
from rededa.pnr import activity_route, compact_route, near_place
from rededa.synth import cluster_logic, native_cells, storage_cut, word_gate
from rededa.verify import preview


def _read(out, name):
    return json.loads((out / (name + ".json")).read_bytes())


def _enabled(width=3):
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
    assert len(set(c.write_enable.values())) == len(c.state)
    assert len(c.write_groups) == 1
    assert set(c.write_enable.values()) <= set(c.terminals)
    assert set(c.next.values()).isdisjoint(c.write_enable.values())
    before = c.as_dict()
    assert native_cells.bind(c).as_dict() == before
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == 7
    assert cluster_logic.certify(g, c, tmp_path, replay=True)["status"] == "PROVED"
    for word in ("1000", "1111"):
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
    assert bool(c.write_enable) is (kind != "no_hold")
    assert cluster_logic.certify(g, c, tmp_path)["status"] == "PROVED"


@pytest.fixture(scope="module")
def physical_word(tmp_path_factory):
    folder = tmp_path_factory.mktemp("write-window")
    source = folder / "register.sv"
    source.write_text(
        "module sample(input clk, load, input [2:0] a, output reg [2:0] q);"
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
    assert len(layout["registers"]) == 3
    assert all("master" not in r and r["q"] == r["slave"] for r in layout["registers"].values())
    assert _read(out, "report")["formal"]["status"] == "PROVED"
    # Do not pass routing ownership, cell records, phase labels or a gate
    # list to LVS. Reconstruct conditional behavior from material alone.
    ports = {k: layout[k] for k in ("clock", "inputs", "outputs", "oscillator")}
    ports["registers"] = {k: {"q": r["q"]} for k, r in layout["registers"].items()}
    blocks = lvs.layout_blocks(layout)
    physical = lvs.extract(ports, blocks)
    assert physical.stats["max_dust"] == physical.stats["cts"]["skew_rt"] == 0
    assert {v["width_rt"] for v in physical.stats["cts"]["bank_pulses"]} == {4}
    assert set(physical.graph["write_enable"]) == set(layout["registers"])
    for old, value, enable in product(range(8), range(8), (0, 1)):
        states = {f"q[{i}]": old >> i & 1 for i in range(3)}
        data = {f"a[{i}]": value >> i & 1 for i in range(3)}
        observed = physical.values(dict(data, load=enable), states)
        assert observed["outputs"] == states
        assert observed["next"] == {
            f"q[{i}]": (value if enable else old) >> i & 1 for i in range(3)
        }
    drives = {f"a[{i}]": 1 for i in range(3)}
    idle = preview.preview(layout, inputs=dict(drives, load=0), steps=2)
    active = preview.preview(layout, inputs=dict(drives, load=1), steps=2)
    assert idle["memory"]["opened"] == idle["memory"]["q_changes"] == 0
    assert active["memory"]["opened"] == active["memory"]["closed"] == 6
    assert active["memory"]["q_changes"] == 3
    assert all(row["close_gt"] - row["open_gt"] == 8 for row in active["memory"]["windows"])
    assert not active["warnings"] and not idle["warnings"]
    bad = deepcopy(physical.graph)
    a, b, _ = bad["next"]
    bad["next"][a], bad["next"][b] = bad["next"][b], bad["next"][a]
    g = rtl.read_design([out / "input.sv"], "sample", frontend="native")
    assert redproof.prove(cluster_logic._reference(g), bad, tmp_path)["status"] == "COUNTEREXAMPLE"


@pytest.mark.parametrize("fault", ["lock", "phase", "width", "alias"])
def test_voxel_or_pin_fault_cannot_reuse_a_gate_certificate(physical_word, fault):
    layout = _read(physical_word, "layout")
    cells = list(layout["registers"].values())
    blocks = lvs.layout_blocks(layout)
    x, y, z = cells[0]["q"]
    if fault == "lock":
        del blocks[tuple(cells[0]["lock"])]
    elif fault == "phase":
        # The local pulse-inverting torch mounts on the eastern block.
        blocks[x, y - 1, z + 2] = "redstone_wall_torch[facing=east]"
    elif fault == "width":
        point = (x, y - 2, z + 1)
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


def test_delay_refinement_keeps_each_enable_on_its_own_slot():
    from rededa.pnr import negotiated, weave3

    g, ports = word_gate.project(_enabled(4))
    c = native_cells.bind(fabric.cover(g, "compact"), ports=ports)
    plan = weave3.schedule(c)
    pack = negotiated.Packed(plan, *weave3.floorplan(plan).grid, iters=120)
    for axis in (0, 1):
        order, variables, left, anchors = compact_route.axis_order(pack, axis)
        copy = compact_route.apply_axis(pack, axis, variables, left, anchors, order.original)
        assert copy.coord == pack.coord and copy.left == pack.left
        for name, (x, z) in copy.sites.items():
            key = copy.plan.end(name), c.write_enable[name]
            assert (copy.left[key], copy.fixed[key]) == (x // 2 + 2, z // 2 + 2)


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
    assert report["core"]["compound"]["write_gating"]["widths"] == [32]
    assert len(layout["registers"]) == 168
    assert len(_read(out, "physical")["write_enable"]) == 160
    assert len(report["storage_boundaries"]) == 2
    assert all(b["status"] == "PROVED" for b in report["storage_boundaries"].values())
    timing = closure.preflight(out, derive=True)["timing"]
    assert timing["static_sink_skew_gt"] == 0 and timing["min_feedback_hold_rt"] >= 3
