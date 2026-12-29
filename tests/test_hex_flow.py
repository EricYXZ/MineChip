"""Independent RTL, physical branch routing, closed analog loops and replay."""

import hashlib
from itertools import product
import json
from pathlib import Path

import pytest

from minechip import cli, hexboard
from rededa import delivery
from rededa.frontend import hex as h
from rededa.frontend import hexflow
from rededa.frontend.hex_sv import synthesize
from rededa.pnr.hex import build
from rededa.verify.hex import Extracted

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/hex"


def flow(stages, outputs=None):
    return {
        "top": "strength",
        "format": hexflow.FORMAT,
        "input": "a",
        "stages": stages,
        "outputs": outputs or {"y": stages[-1]["id"]},
    }


def make(name, op, src="a", **kwargs):
    return {"id": name, "op": op, "from": src, **kwargs}


@pytest.mark.parametrize(
    ("name", "states", "outputs"),
    [
        ("store", 2, 2),
        ("fade", 2, 3),
        ("split", 0, 3),
        ("join", 0, 3),
        ("parallel", 0, 4),
        ("wrap", 0, 1),
    ],
)
def test_synthesize_real_rtl_and_bind_original_source(tmp_path, name, states, outputs):
    path = EXAMPLES / f"hex_{name}.sv"
    out = tmp_path / "chip"
    args = (
        [str(path), "--mapper", "hex", "--offline", "--top", "hex_" + name]
        if states
        else ["hex", str(path)]
    )
    assert cli.main([*args, "--out", str(out)]) == 0
    board, _, report = hexboard.verify(out)
    assert report["formal"]["status"] == "PROVED"
    assert report["formal"]["checked_bits"] == 4 * (states + outputs)
    assert report["registers"] == 4 * states
    assert "redstone_wire" not in report["materials"]
    assert (out / "source/original.sv").read_bytes() == path.read_bytes()
    seal = json.loads((out / "closure.json").read_bytes())
    assert seal["source"] == "source/original.sv"
    assert seal["files"]["source/original.sv"] == hashlib.sha256(path.read_bytes()).hexdigest()
    if not states:
        assert (out / "input.sv").read_bytes() == path.read_bytes()
    if name == "parallel":
        assert report["materials"]["barrel"] == 2
        assert len({row["drive"] for row in board.cases}) == 256
        for row in board.cases:
            a, b = map(lambda c: int(c, 16), row["drive"])
            assert [int(c, 16) for c in row["observed"]] == [
                max(a, b),
                max(0, a - b),
                15 * (a >= b),
                min(15, a + b),
            ]
    if name == "wrap":
        assert hexboard.simulate(out, {"a": 15, "b": 1})["samples"][0]["outputs"] == {"result": 0}
    if name == "join":
        assert [int(c["observed"][-1], 16) for c in board.cases[1:-1]] == [
            max(15 - i, i - 3) for i in range(16)
        ]
    if name == "fade":
        src = out / seal["source"]
        src.write_bytes(src.read_bytes() + b"\n// replaced\n")
        seal["files"][seal["source"]] = hashlib.sha256(src.read_bytes()).hexdigest()
        (out / "closure.json").write_text(json.dumps(seal))
        with pytest.raises(ValueError, match="original RTL"):
            hexboard.verify(out)


@pytest.mark.parametrize("op", hexflow.MODULAR)
def test_modulo_and_saturation_are_different_physical_equations(op):
    for arg in [*range(16), "b"]:
        spec = flow([make("result", op, arg=arg)])
        network = Extracted(build(spec))
        for a, b in product(range(16), range(16) if arg == "b" else [arg]):
            inputs = {"a": a, "b": b} if arg == "b" else {"a": a}
            result = (a + b if op == "wrap_add" else a - b) & 15
            assert network.settle(inputs)[:2] == ({"y": result}, {})
            assert h.evaluate(spec, inputs, {}) == ({"y": result}, {})


@pytest.mark.parametrize("op", h.BINARY)
def test_recombining_two_arms_and_two_arbitrary_held_words(op):
    spec = flow(
        [
            make("x", "latch", enable="load"),
            make("rev", "invert"),
            make("z", "latch", "rev", enable="copy"),
            make("result", op, "x", arg="z"),
        ],
        {"visible": "x", "out": "result"},
    )
    network = Extracted(build(spec))
    assert len(set(network.cuts.values())) == 2
    for x, z in product(range(16), repeat=2):
        held = {"x": x, "z": z}
        data = {"a": 9, "load": 0, "copy": 0}
        assert network.settle(data, held)[:2] == h.evaluate(spec, data, held)
    assert network.check(spec)[1]["pending"] == 0


def test_multi_latch_sequence_interactive_gt_and_rotation(tmp_path):
    out = tmp_path / "fork"
    report = hexboard.compile_board(EXAMPLES / "hex_fork.json", out)
    assert report["registers"] == 8
    inputs = [
        {"a": 2, "b": 8},
        {"load": 1},
        {"load": 0},
        {"copy": 1},
        {"copy": 0},
        {"a": 6},
        {"load": 1},
    ]
    result = hexboard.simulate(out, inputs, {"front": 3, "back": 12}, gt=True, levels=True)
    assert [s["stored"]["front"] for s in result["samples"]] == [3, 10, 10, 10, 10, 10, 14]
    assert [s["stored"]["back"] for s in result["samples"]] == [12, 12, 12, 10, 10, 10, 10]
    assert result["transient"]["final"]["__mc_stored_back"] == 10
    assert result["transient"]["final"]["__mc_stored_front"] == 14
    assert result["levels"]["blocks"] == report["blocks"]
    with pytest.raises(ValueError, match="close the latch"):
        hexboard.simulate(out, [{"load": 1}, {"load": 0, "a": 4}])
    for malformed in [1, False, {"front": 2}, {"front": 1, "back": 16}, {"front": 0, "back": True}]:
        with pytest.raises(ValueError, match="held"):
            hexboard.simulate(out, {}, malformed)
    dest = tmp_path / "rotated"
    record = delivery.export(out, dest=dest, rotate=90, replace=["cyan_concrete=red_wool"])
    assert record["transform_lvs"]["status"] == "PASS"
    assert delivery.audit(out, dest) == record


def test_scalar_comparison_checks_all_four_strength_bits(tmp_path):
    source = tmp_path / "flag.sv"
    source.write_text("module flag(input [3:0] a,b, output ok); assign ok = a >= b; endmodule")
    out = tmp_path / "flag"
    report = hexboard.compile_board(source, out)
    assert report["formal"]["checked_bits"] == 5
    assert hexboard.simulate(out, {"a": 4, "b": 4})["samples"][0]["outputs"] == {"ok": 15}
    assert hexboard.simulate(out, {"a": 3, "b": 4})["samples"][0]["outputs"] == {"ok": 0}


def test_candidate_search_cannot_certify_a_rare_rtl_exception(tmp_path):
    # At a=b=0 the deterministic proposal lanes only include c=9 and c=1.
    # A superficially valid two-max cover fails at c=3. The independent
    # all-input SAT miter must prevent publication despite matching samples.
    source = tmp_path / "hidden.sv"
    source.write_text("""module hidden(input [3:0] a,b,c, output [3:0] y);
        wire [3:0] x;
        assign x = a>b ? a:b;
        assign y = (a==4'd0 && b==4'd0 && c==4'd3) ? 4'd7 : (x>c?x:c);
        endmodule""")
    candidate, _ = synthesize(source.read_bytes())
    assert [s["op"] for s in candidate["stages"]] == ["max", "max"]
    out = tmp_path / "failed"
    with pytest.raises(ValueError, match="logic mismatch"):
        hexboard.compile_board(source, out)
    assert not (out / "closure.json").exists()
    assert json.loads((out / "formal/equivalence.json").read_bytes())["status"] == "COUNTEREXAMPLE"


def test_hidden_reconverging_arm_is_not_pruned():
    source = b"""module arms(input [3:0] level, output [3:0] y);
       logic [3:0] low, high;
       assign low = level < 4'd3 ? 4'd0 : level - 4'd3;
       assign high = ~level;
       assign y = low > high ? low : high;
    endmodule"""
    spec, _ = synthesize(source)
    assert len(spec["stages"]) == 3
    net = Extracted(build(spec))
    assert [net.settle({"level": i})[0]["y"] for i in range(16)] == [
        max(i - 3, 15 - i) for i in range(16)
    ]


def test_synthesize_permuted_live_16_way_barrel_selector():
    names = [f"d{i}" for i in range(16)]
    table = [names[(i * 7) % 16] for i in range(16)]
    source = (
        "module choose(input [3:0] s,"
        + ",".join(names)
        + ",output [3:0] y); assign y="
        + "".join(f"s==4'd{i} ? {table[i]} : " for i in range(15))
        + table[-1]
        + "; endmodule"
    )
    spec, _ = synthesize(source.encode())
    assert spec["stages"][0]["op"] == "mux16"
    assert spec["stages"][0]["data"] == table
    net = Extracted(build(spec))
    coverage = {i: set() for i in range(16)}
    for row in h.vectors(spec):
        expected = row[table[row["s"]]]
        assert net.settle(row)[0]["y"] == expected
        coverage[row["s"]].add(expected)
    assert all(c == set(range(16)) for c in coverage.values())


def test_long_pipeline_and_legacy_upgrade():
    original = {
        "format": "minechip/hex-1",
        "top": "levels",
        "input": "a",
        "stages": [{"op": "invert"}] * 35,
    }
    spec = hexflow.upgrade(original)
    assert original["format"] == "minechip/hex-1" and spec["format"] == hexflow.FORMAT
    net = Extracted(build(spec))
    assert net.settle({"a": 3})[0] == {"y": 12}
    old = {**original, "stages": [{"op": "latch", "enable": "wr"}, {"op": "latch", "enable": "ck"}]}
    spec = hexflow.upgrade(old)
    assert list(Extracted(build(spec)).cuts) == ["step0", "step1"]


def test_invalid_cycles_ambiguous_gates_and_unmappable_rtl():
    for spec in (
        flow([make("r", "invert", "r")]),
        flow([make("r", "invert"), make("r", "invert")]),
        flow([make("r", "invert"), make("z", "invert")]),
        flow([make("r", "add", arg="r")]),
        flow([make("r", "latch", enable="en"), make("z", "latch", "r", enable="en")]),
    ):
        with pytest.raises(ValueError):
            build(spec)
    bad = [
        "module x(input [3:0] a,b,output [3:0] y); assign y=a^b; endmodule",
        "module x(input [3:0] a,input e,output logic [3:0] q); always_latch if(!e) q<=a; endmodule",
        "module x(input [3:0] a,input e,output logic [3:0] q); always_ff @(posedge e) q<=a; endmodule",
        "module x(input [3:0] a,input e,output logic [2:0] q); always_latch if(e) q<=a; endmodule",
    ]
    for text in bad:
        with pytest.raises(ValueError):
            synthesize(text.encode())
