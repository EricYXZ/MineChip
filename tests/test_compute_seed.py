"""Verify technology cuts independently of the final CPU route certificates."""

from itertools import product
from types import SimpleNamespace

import pytest

from examples.picorv32 import firmware, simulate
from rededa import fabric, rtl
from rededa.pnr import near_place, near_rom
from rededa.synth import cluster_logic, compact_logic, native_cells, storage_cut


def _value(g, root, inputs):
    values = {
        1: 1,
        **{v: inputs[k] for k, v in {**g.inputs, **g.state_bits}.items() if k in inputs},
    }

    def bit(v):
        if v < 0:
            return 1 - bit(-v)
        if v not in values:
            op, args = g.nodes[v]
            assert op in ("OR", "XOR")
            values[v] = int(any(map(bit, args))) if op == "OR" else sum(map(bit, args)) % 2
        return values[v]

    return bit(root)


@pytest.fixture(scope="module")
def source():
    return near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP, adder="auto")


def test_gated_copper_partition_exhaustive_reset_program_and_all_old_words(source, tmp_path):
    count = len(source.nodes)
    cut = storage_cut.split(source, toggle_count=6)
    assert len(source.nodes) == count
    assert cut.toggles == tuple(f"cursor[{i}]" for i in range(6))
    assert len(cut.main.state_bits) == 525 and len(cut.ingress.outputs) == 91
    assert not set(map(storage_cut.sense, cut.toggles)).intersection(cut.main.inputs)
    raw = compact_logic.cover(cut.ingress)
    assert cluster_logic.certify(cut.ingress, raw, tmp_path / "proof")["checked_bits"] == 91
    for reset, prog, word in product(range(2), range(2), range(64)):
        before = {
            "reset": reset,
            "prog": prog,
            **{k: (word >> i) & 1 for i, k in enumerate(cut.toggles)},
        }
        for name in cut.toggles:
            excitation = _value(cut.ingress, cut.ingress.outputs[storage_cut.enable(name)], before)
            expected = _value(source, source.next_bits[name], before)
            assert before[name] ^ excitation == expected
    assert len({near_place.toggle_position((153, 149), i)[1] for i in range(6)}) == 6
    with pytest.raises(ValueError, match="six"):
        storage_cut.split(source, toggle_count=7)


def test_hold_mux_group_is_selected_from_equations_with_unrelated_names():
    g = rtl.Graph()
    g.inputs = {k: g.make("IN", k) for k in ("go", "a", "b")}
    g.state_bits = {k: g.make("IN", k) for k in ("blue", "green")}
    enable = g.inputs["go"]
    for k, d in zip(g.state_bits, (g.inputs["a"], g.inputs["b"]), strict=True):
        q = g.state_bits[k]
        g.next_bits[k] = g.make("OR", g.make("AND", enable, d), g.make("AND", -enable, q))
    bank = SimpleNamespace(inputs=lambda: g.state_bits)
    group = storage_cut._toggle_group(g, set(), [bank], 6)
    assert group.keys() == g.state_bits.keys()
    for bits in product(range(2), repeat=5):
        pins = dict(zip((*g.inputs, *g.state_bits), bits, strict=True))
        for name, root in group.items():
            assert (_value(g, root, pins) ^ pins[name]) == _value(g, g.next_bits[name], pins)
    g.initial_state = {"blue": 1}
    assert "blue" not in storage_cut._toggle_group(g, set(), [bank], 6)


def test_native_truth_cuts_include_shared_controls_and_joint_arithmetic(source):
    cut = storage_cut.split(source, toggle_count=6)
    core = storage_cut.map_partition(cut, cover="native")
    cells = core.native_cells
    stats = native_cells.stats(cells)
    assert stats["kinds"]["MUX2"] >= 64
    assert stats["kinds"]["XNOR2"] >= 16
    assert stats["kinds"]["HA"] >= 1
    assert len(cells) > 100 and core.native_links
    owned = set()
    for cell in cells:
        assert owned.isdisjoint(cell.members)
        owned.update(cell.members)
        args = sorted(cell.inputs)
        tables = [native_cells._function(core, k, args)[0] for k in cell.outputs]
        lib = native_cells._library(len(args))
        expected = lib[0][tables[0]] if len(tables) == 1 else lib[1][tuple(tables)]
        assert expected[0] == cell.op
    assert stats["collectors"] == len(owned)
    assert all(u in owned and v in owned and u in core.gates[v].args for u, v in core.native_links)


def test_lut_match_for_full_adder_core():
    g = rtl.Graph()
    g.inputs = {k: g.make("IN", k) for k in ("lhs", "rhs", "cin")}
    a, b, c = g.inputs.values()
    ab = g.make("XOR", a, b)
    g.outputs = {
        "sum": g.make("XOR", ab, c),
        "carry": g.make("OR", g.make("AND", a, b), g.make("AND", ab, c)),
    }
    gate_map = fabric.cover(g, "factor")
    assert "FA" in {v.op for v in native_cells.candidates(gate_map)}
