"""Exercise actual internal cuts, shared drivers and automatic cost selection."""

from itertools import product
import json
from pathlib import Path

from minechip.circuit_sim import Circuit
from rededa import lvs, weave


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _build(root, name, mapper="auto"):
    return weave.build(
        EXAMPLES / name,
        out=root,
        display=False,
        physical={"mapper": mapper, "effort": "fast"},
    )["report"]


def test_auto_replaces_internal_carries_and_shrinks_vector_layout(tmp_path):
    conventional = _build(tmp_path / "baseline", "clocked/vector_parity.sv", "cut4d")
    native = _build(tmp_path / "vector", "clocked/vector_parity.sv")
    assert native["core"]["cell_counts"] == {"XOR2": 4}
    assert all(native[k] < conventional[k] for k in ("blocks", "volume", "delay_rt"))
    ripple = _build(tmp_path / "ripple", "add4.sv")
    assert ripple["core"]["cell_counts"] == {"FA": 4}
    assert ripple["materials"]["comparator"] == 16
    assert ripple["formal"]["status"] == "PROVED"
    layout = json.loads((tmp_path / "ripple/layout.json").read_bytes())
    graph = lvs.extract(layout)
    for a, b, ci in product(range(16), range(16), range(2)):
        data = {f"{k}[{j}]": (word >> j) & 1 for k, word in (("a", a), ("b", b)) for j in range(4)}
        outputs = graph.values({**data, "cin": ci})["outputs"]
        assert sum(v << (4 if k == "cout" else int(k[4])) for k, v in outputs.items()) == a + b + ci


def test_fanout_is_shared_and_an_expensive_network_loses_to_routed_logic(tmp_path):
    src = "clocked/select_parity.sv"
    forced = _build(tmp_path / "fixed", src, "compound")
    auto = _build(tmp_path / "auto", src)
    assert auto["blocks"] < forced["blocks"]
    assert forced["core"]["cell_counts"] == {"XOR2": 3, "MUX2": 1, "GT1": 1}
    netlist = json.loads((tmp_path / "fixed/netlist.json").read_bytes())
    cells = list(netlist["cells"].values())
    (chosen,) = [c["outputs"][0] for c in cells if c["op"] == "MUX2"]
    assert sum(chosen in cell["pins"] for cell in cells) == 2
    circuit = Circuit.load(tmp_path / "fixed")
    for a, b, c, d, s, k in product((0, 1), repeat=6):
        picked = (a ^ b) if s else (c ^ d)
        drive = dict(a=a, b=b, c=c, d=d, sel=s, mask=k)
        assert circuit.evaluate(drive)["outputs"] == {
            "parity": picked ^ k,
            "reject": picked & (1 - k),
        }


def test_signed_carry_modular_sum_and_shared_selector(tmp_path):
    for name, expr, width, expected in (
        ("low_sum", "a+b", 4, {"HA": 1, "FA": 2, "SUM3": 1}),
        ("wide_sum", "a+b", 5, {"HA": 1, "FA": 3}),
        ("vector_mux", "s ? a : b", 4, {"MUX2": 4}),
    ):
        file = tmp_path / f"{name}.sv"
        control = "input s," if name == "vector_mux" else ""
        file.write_text(
            f"module {name}(input [3:0] a,b,{control} output [{width - 1}:0] y);assign y={expr};endmodule"
        )
        result = weave.build(
            file,
            out=tmp_path / name,
            display=False,
            physical={"effort": "fast", "mapper": "compound"},
        )
        assert result["report"]["core"]["cell_counts"] == expected
        assert result["report"]["formal"]["status"] == "PROVED"
        if control:
            assert result["report"]["blocks"] < 150
            layout = json.loads((tmp_path / name / "layout.json").read_bytes())
            assert sum(1 for p in layout["pads"] if p["name"] == "s") == 1
