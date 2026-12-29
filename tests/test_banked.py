"""Word placement, equivalent grouped muxes and native banked-route replay."""

from itertools import count, product
import json
from types import SimpleNamespace

import pytest

from rededa import checkpoint, fabric, negotiated, optimize, panel_distribution
from rededa.pnr import banked


def register_file(words=8, width=4):
    """Independent write enables on shared data rails, one observable word."""
    ids = count(2)
    pins = {f"d[{j}]": next(ids) for j in range(width)}
    pins.update({f"we[{r}]": next(ids) for r in range(words)})
    pins["unused"] = next(ids)
    state = {f"mem[{r}][{j}]": next(ids) for r in range(words) for j in range(width)}
    circuit = fabric.Circuit(pins, state, "clk")

    def nand(*sources):
        node = next(ids)
        circuit.gates[node] = fabric.Gate(sources, True)
        return node

    for r in range(words):
        enable = pins[f"we[{r}]"]
        disabled = nand(enable)
        for j in range(width):
            name = f"mem[{r}][{j}]"
            keep = nand(state[name], disabled)
            write = nand(enable, pins[f"d[{j}]"])
            circuit.next[name] = nand(keep, write) if j % 2 else nand(write, keep)
            if r == 0:
                circuit.outputs[f"y[{j}]"] = state[name]
    # Give the muxes room to move without crossing a register boundary.
    c = pins["d[0]"]
    for _ in range(18):
        c = nand(c)
    circuit.outputs["delayed"] = c
    return circuit


def evaluate(plan, values):
    for row in plan.rows[1:]:
        values = {
            key: int(all(values[v] for v in gate.args)) ^ int(gate.inv) for key, gate in row.items()
        }
    return values


def test_stagger_retimes_only_combinational_gates():
    c = register_file(12)
    balanced = fabric.plan(c, "balanced")
    p = fabric.plan(c, "banked")
    q = panel_distribution.distribute(negotiated.pad(p), limit=8)
    assert not balanced.banked and p.banked and q.banked
    assert list(q.rows[0]) == c.sources
    assert set(q.rows[-1]) == set(c.terminals)
    assert p.depth == 18
    assert [p.level[c.next[f"mem[{i}][0]"]] for i in (0, 3, 4, 7, 8)] == [16, 16, 14, 14, 12]
    for word, data, initial in product(range(12), [0, 9, 15], [0, 1]):
        values = dict.fromkeys(c.sources, initial)
        for j in range(4):
            values[c.inputs[f"d[{j}]"]] = (data >> j) & 1
        for i in range(12):
            values[c.inputs[f"we[{i}]"]] = int(i == word)
        actual = evaluate(q, values)
        assert actual == evaluate(balanced, values)
        for name, n in c.next.items():
            r, bit = (int(x.strip("]")) for x in name.split("[")[1:])
            assert actual[n] == ((data >> bit) & 1 if r == word else initial)


def test_word_groups_preserve_output_contacts_program_pins_and_partial_rows():
    c = register_file(6)
    names = list(c.state)
    names += ["flag", "address", "spare", "irq"] + [f"acc[{j}]" for j in range(4)] + ["trap"]
    c.state = {key: j + 2 for j, key in enumerate(names)}
    c.outputs = {f"y[{j}]": c.state[f"mem[0][{j}]"] for j in range(4)}
    c.program = {"address": ["address"]}
    order = banked.word_order(c, names, 4)
    assert sorted(order) == sorted(names)
    assert order[:4] == names[:4]
    assert order[names.index("address")] == "address"
    assert order[16:20] == [f"acc[{j}]" for j in range(4)]
    assert banked.word_order(c, names, 8) == names


def test_banked_route_survives_round_trip_and_rejects_different_network(tmp_path):
    c = register_file()
    plan = fabric.plan(c, "banked")
    options = optimize.Options(schedule="banked", iters=105, spread=True, repair="split")
    packed = optimize.run_grid(plan, (38, 42, 4), options)
    packed.validate()
    assert packed.history[0]["operation"] == "banked"
    assert packed.plan.distribution["limit"] == 8
    assert sum(p["rounds"] for p in packed.history) <= options.iters
    record = checkpoint.encode(packed, "parity", "banked", 1)
    route = tmp_path / "route.json"
    route.write_text(json.dumps(record), encoding="utf8")
    raw = checkpoint.settings(route)
    restored = negotiated.Packed(plan, *raw["grid"], checkpoint=raw)
    assert restored.coord == packed.coord
    assert restored.spans == packed.spans
    assert restored.sites == packed.sites
    with pytest.raises(ValueError, match="another netlist or schedule"):
        negotiated.Packed(fabric.plan(c, "balanced"), *raw["grid"], checkpoint=raw)
    with pytest.raises(ValueError, match="at least one iteration"):
        negotiated.Packed(plan, *raw["grid"], iters=0)


def test_banked_schedule_only_applies_to_clocked_grids():
    c = fabric.Circuit({"a": 2}, {}, None, outputs={"out": 2})
    with pytest.raises(ValueError, match="register bank"):
        fabric.plan(c, "banked")
    for clock, options in [(None, {}), ("clk", {"topology": "matrix"}), ("clk", {"io": "rail"})]:
        with pytest.raises(ValueError, match="clocked folded grid"):
            optimize.search(
                SimpleNamespace(clock=clock), {}, optimize.Options(schedule="banked", **options), []
            )
