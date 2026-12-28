"""Physical compound primitives are selected by function, independently re-extracted and proved."""

from itertools import product
import json
import pytest

from minechip.circuit_sim import Circuit
from rededa import cellbook, delivery, evidence_audit, lvs, weave


def read(path):
    return json.loads(path.read_bytes())


CELLS = ["XOR2", "XNOR2", "MUX2", "HA", "FA", "AOI21", "OAI21", "NOR2", "OR2"]


@pytest.mark.parametrize("name", CELLS)
def test_cellbook_truth_and_physical_transitions_agree(tmp_path, name):
    spec = next(item for item in cellbook.specifications() if item.name == name)
    path = tmp_path / (spec.top + ".sv")
    path.write_text(spec.rtl)
    out = tmp_path / "out"
    board = weave.build(path, out=out, physical={"effort": "fast", "mapper": "compound"})
    assert board["closure"]["status"] == "LAYOUT_PROVED"
    r = board["report"]
    assert r["core"]["compound"] == name
    assert r["formal"]["status"] == "PROVED"
    if name == "FA":
        assert r["blocks"] < 120 and r["delay_rt"] < 30
        assert r["materials"]["comparator"] == 4
    if name == "MUX2":
        assert r["blocks"] < 45 and r["delay_rt"] <= 12
    layout = read(out / "layout.json")
    assert {(x // 16, z // 16) for x, _, z, *_ in layout["blocks"]} == {(0, 0)}
    graph = lvs.extract(layout)
    model = Circuit.load(out)
    audit = evidence_audit.Circuit(layout)
    for pins in product((0, 1), repeat=len(spec.inputs)):
        drive = dict(zip(spec.inputs, pins, strict=True))
        expected = spec.function(drive, {})[0]
        assert graph.values(drive)["outputs"] == expected
        assert model.evaluate(drive, levels_3d=True)["outputs"] == expected
        assert model.ticks(inputs=drive)["final_outputs"] == expected
        values = audit.levels([drive[k] for k in layout["inputs"]], [], 1)
        assert {k: values[tuple(p)] for k, p in layout["outputs"].items()} == expected
    assert delivery.audit(out)["status"] == "PASS"
    assert (
        delivery.export(out, rotate=90, dest=tmp_path / "turned")["transform_lvs"]["status"]
        == "PASS"
    )


def test_native_cellbook_replays_fixed_arcs(tmp_path):
    names = ["MUX2", "FA", "GT1"]
    book = cellbook.build(tmp_path, cells=names)
    assert book == cellbook.verify(tmp_path)
    assert {row["name"] for row in book["cells"]} == set(names)
    for entry in book["cells"]:
        assert entry["hard_macro"] and entry["kind"] == "fixed_cell"
        assert entry["mapping"]["gate_counts"] == {entry["name"]: 1}
        assert entry["timing"]["arcs"]


def test_function_recognition_is_independent_of_names_order_and_syntax(tmp_path):
    src = tmp_path / "permuted.sv"
    src.write_text("""module permuted(input s, odd, even, output light);
        assign light = (s & odd) | (~s & even);
    endmodule""")
    out = tmp_path / "mux"
    report = weave.build(src, out=out, physical={"effort": "fast"})["report"]
    assert report["core"]["compound"] == "MUX2"
    assert report["core"]["mapper"] == "compound"
    assert Circuit.load(out).evaluate({"s": 1, "odd": 1})["outputs"] == {"light": 1}
    src.write_text("module permuted(input a,b,c, output x);assign x=a^b^c;endmodule")
    with pytest.raises(ValueError, match="compound"):
        weave.build(src, out=tmp_path / "no", physical={"mapper": "compound"})


def test_one_bit_unsigned_comparator_requires_an_isolated_side_diode(tmp_path):
    src = tmp_path / "gt.sv"
    src.write_text("module gt(input left, right, output y); assign y=left>right; endmodule")
    out = tmp_path / "greater"
    info = weave.build(src, out=out, physical={"mapper": "compound"})
    assert info["report"]["core"]["compound"] == "GT1"
    layout = read(out / "layout.json")
    e = lvs.Extractor(layout)
    e.extract()
    [(position, side)] = e.subtract.items()
    assert e.kind(side) == "repeater"
    assert e.kind(position) == "comparator"
    blocks = dict(e.b)
    blocks[side] = "glass"
    with pytest.raises(lvs.RuleError, match="SIG.SUBTRACT"):
        lvs.extract(layout, blocks)
    blocks = dict(e.b)
    blocks[position] = blocks[position].replace("subtract", "compare")
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, blocks)
    with pytest.raises(ValueError, match="budget exceeded"):
        weave.build(src, out=tmp_path / "small", physical={"mapper": "compound", "max_blocks": 2})
