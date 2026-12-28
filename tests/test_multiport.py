"""Proof and physical checks for a register file with one Q and two readers."""

from __future__ import annotations

import itertools
import json
import shutil
from pathlib import Path

import pytest

from rededa import (
    arrayinfer,
    assembly,
    formal,
    lvs,
    macro_rtl,
    macrogen,
    memrtl,
    multiport,
    padcheck,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/macros/rtl/regfile.sv"
PDK = json.loads((ROOT / "src/minechip/pdk/weave26.json").read_text(encoding="utf8"))
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")
INFER = {"allow_dual": True, "allow_two_reads": True}


def bus(stem, width):
    return [stem] if width == 1 else [f"{stem}[{k}]" for k in range(width)]


def bits(name, value, width):
    return {pin: (value >> k) & 1 for k, pin in enumerate(bus(name, width))}


def physical(depth, width):
    master = multiport.make(macrogen.Spec("sram_2r1w", depth, width))
    fixture = macrogen.fixture(master)
    return master, fixture, lvs.extract(vars(fixture), fixture.blocks)


@pytest.mark.parametrize("depth,width", [(2, 1), (3, 1), (5, 3), (8, 4), (13, 7)])
def test_one_physical_q_per_bit_and_two_complete_read_buses(depth, width):
    master, fixture, phy = physical(depth, width)
    aw = (depth - 1).bit_length()
    assert master.low == (0, 0, 0)
    assert master.size == [4 * (width + 2 * aw) + 9, 25, 4 * depth + 17]
    expected = memrtl.state_names(depth, width)
    assert list(master.registers) == expected
    assert set(phy.graph["state"]) == set(expected) == set(phy.graph["next"])
    assert len({v["q"] for v in master.registers.values()}) == depth * width
    assert master.sram["mode"] == "2R1W"
    assert not master.pads and not any(
        block.split("[")[0] in {"lever", "redstone_lamp", "redstone_wire"}
        for block in master.blocks.values()
    )
    assert list(master.inputs) == [
        "we",
        *bus("waddr", aw),
        *bus("din", width),
        *bus("raddr0", aw),
        *bus("raddr1", aw),
        "clk",
    ]
    assert list(master.outputs) == [*bus("dout0", width), *bus("dout1", width)]
    assert len(set(master.inputs.values())) == len(master.inputs)
    assert len(set(master.outputs.values())) == len(master.outputs)
    assert all(x % 2 == y == z == 0 for x, y, z in master.inputs.values())
    assert all(
        x % 2 == 0 and y == 24 and z == master.high[2]
        for x, y, z in master.outputs.values()
    )
    assert phy.stats["clocked_bits"] == depth * width
    assert len(phy.stats["cts"]["pulse_sources"]) == 1
    assert padcheck.verify(vars(fixture), phy)["status"] == "PASS"


def test_both_read_cones_see_the_same_storage_and_only_their_own_address():
    depth, width = 5, 3
    _, _, phy = physical(depth, width)
    g = phy.graph
    cones = {v: {k} for k, v in {**g["inputs"], **g["state"]}.items()}
    for node in phy.order:
        if node not in cones:
            cones[node] = set().union(*(cones[v] for v in g["nodes"][node][1]))
    for k in range(width):
        cells = {f"mem[{r}][{k}]" for r in range(depth)}
        for port in (0, 1):
            result = g["outputs"][f"dout{port}[{k}]"]
            assert cones[result] == {*cells, *bus(f"raddr{port}", 3)}
        for pin in cells:
            assert cones[g["next"][pin]] == {pin, "we", f"din[{k}]", *bus("waddr", 3)}


def test_all_2048_old_states_and_access_cases_including_same_and_invalid_rows():
    _, _, phy = physical(3, 1)
    for old, we, wr, a, b, data in itertools.product(
        range(8), range(2), range(4), range(4), range(4), range(2)
    ):
        inputs = {
            "we": we,
            "din": data,
            **bits("raddr0", a, 2),
            **bits("raddr1", b, 2),
            **bits("waddr", wr, 2),
        }
        q = {f"mem[{r}]": (old >> r) & 1 for r in range(3)}
        before = phy.values(inputs, q)
        assert before["outputs"] == {"dout0": (old >> a) & 1, "dout1": (old >> b) & 1}
        if we and wr < 3:
            q[f"mem[{wr}]"] = data
        assert before["next"] == q
        assert phy.values(inputs, q)["outputs"] == {
            "dout0": q.get(f"mem[{a}]", 0),
            "dout1": q.get(f"mem[{b}]", 0),
        }


@YOSYS
def test_library_roundtrip_and_crossed_read_pin_counterexample(tmp_path):
    spec = macrogen.Spec("sram_2r1w", 5, 3, "register_words")
    target = tmp_path / spec.name
    assert macrogen.generate(spec, target)["proof"] == "PROVED"
    master = macrogen.load(target)
    assert master.spec == spec and master.blocks == multiport.make(spec).blocks
    rtl = target / (spec.name + ".sv")
    assert rtl.read_text(encoding="utf8") == multiport.model(spec.name, 5, 3)
    proof = json.loads((target / "formal/equivalence.json").read_text(encoding="utf8"))
    assert proof["checked_bits"] == 21 and proof["state_bits"] == 15
    abstract = json.loads((target / "abstract.json").read_text(encoding="utf8"))
    assert sum(pin["use"] == "address" for pin in abstract["pins"]) == 9
    f = macrogen.fixture(master)
    a, b = "raddr0[0]", "raddr1[0]"
    f.inputs[a], f.inputs[b] = f.inputs[b], f.inputs[a]
    circuit = lvs.extract(vars(f), f.blocks)
    bad = formal.prove(rtl, spec.name, circuit.graph, tmp_path / "bad")
    assert bad["status"] == "COUNTEREXAMPLE", bad.get("reason")
    # No aliasing trick is allowed to hide an additional hardware state.
    old = circuit.graph["state"]
    old["mem[1][0]"] = old["mem[0][0]"]
    alias = formal.prove(rtl, spec.name, circuit.graph, tmp_path / "alias")
    assert alias["status"] == "UNKNOWN" and "aliased" in alias["reason"]


def assemble(d):
    assert d is not None
    masters = {
        m.path: macrogen.make(macrogen.Spec(m.kind, m.depth, m.width))
        for m in d.instances
    }
    chip, phy = assembly.build(d, masters, PDK, base=74)
    assert set(phy.graph["state"]) == set(d.state_bits)
    assert len(chip.registers) == len(d.state_bits)
    return chip, phy


def verify_original(d, path, tmp_path):
    chip, phy = assemble(d)
    assert all(i["inferred"] for i in chip.instances)
    out = tmp_path / "proof"
    report = formal.prove([path], d.top, phy.graph, out)
    assert report["status"] == "PROVED", report.get("reason")
    assert report["state_bits"] == len(d.state_bits)
    assert report["checked_bits"] == len(d.state_bits) + len(d.outputs)
    manifest = json.loads((out / "rtl/manifest.json").read_text(encoding="utf8"))
    assert len(manifest["roots"]) == 1
    assert (out / "rtl" / manifest["roots"][0]).read_bytes() == path.read_bytes()
    return chip, phy


@YOSYS
def test_plain_controller_preserves_the_single_array_and_true_pre_write_operands(
    tmp_path,
):
    assert arrayinfer.split(EXAMPLE, "regfile") is None
    assert arrayinfer.split(EXAMPLE, "regfile", allow_dual=True) is None
    d = arrayinfer.split(EXAMPLE, "regfile", **INFER)
    m = d.instances[0]
    assert m.kind == "sram_2r1w" and m.inferred
    assert m.state["mem[4][3]"] == "words[4][3]"
    assert len(d.registers) == 12 and len(d.state_bits) == 44
    assert len(m.addr) == 6 and all("raddr" in k for k in m.addr)
    chip, phy = verify_original(d, EXAMPLE, tmp_path)
    assert chip.memories["mode"] == "2R1W" and not chip.captures
    memory = [3, 12, 1, 14, 7, 8, 0, 4]
    phase = 0
    q = {**bits("phase", phase, 4), **bits("led", 0, 8)}
    for i, word in enumerate(memory):
        q.update(bits(f"words[{i}]", word, 4))
    classes = set()
    for step in range(48):
        reset = step == 23
        wr = phase & 7
        a, b = 7 - wr, ((phase >> 3) << 2) | ((phase & 1) << 1) | ((phase >> 1) & 1)
        classes.add((a == b, b == wr))
        expected = 0 if reset else (memory[b] << 4) | memory[a]
        if not reset:
            memory[wr] = phase ^ 13
        phase = 0 if reset else (phase + 1) % 16
        q = phy.values({"reset": reset}, q)["next"]
        expected_q = {**bits("phase", phase, 4), **bits("led", expected, 8)}
        for i, word in enumerate(memory):
            expected_q.update(bits(f"words[{i}]", word, 4))
        assert q == expected_q
        assert phy.values({"reset": reset}, q)["outputs"] == bits("led", expected, 8)
    assert classes == {(True, False), (False, True), (False, False)}


def write_source(tmp_path, body, depth=4):
    aw = (depth - 1).bit_length()
    p = tmp_path / "dut.sv"
    p.write_text(
        f"""
        module dut(input clk,we,sel,input [{aw - 1}:0] a,b,c,w,input [1:0] data,
                   output [3:0] lamps);
            logic [1:0] bank [0:{depth - 1}];
            {body}
        endmodule
        """,
        encoding="ascii",
    )
    return p


WRITE = "always @(posedge clk) if (we) bank[w] <= data;"


@YOSYS
@pytest.mark.parametrize(
    "body,depth",
    [
        ("assign lamps={bank[a],bank[b]};", 4),
        ("assign lamps={sel ? bank[a] : bank[c],bank[b]};", 4),
        ("wire [1:0] alt=a; assign lamps={bank[a]^bank[b],bank[alt]};", 4),
        ("assign lamps={bank[a]^bank[b],bank[sel ? a : b]};", 4),
        ("assign lamps={a<5 ? bank[a] : 2'b10,b<5 ? bank[b] : 2'b01};", 5),
        (
            """
            integer i;
            reg [1:0] qa,qb;
            always @* begin
                qa=2'b01;qb=2'b10;
                for(i=0;i<5;i++) begin
                    if (a==i) qa=bank[i];
                    if (b==i) qb=bank[i];
                end
            end
            assign lamps={qa,qb};
            """,
            5,
        ),
    ],
)
def test_proven_read_port_sharing_and_defaults(tmp_path, body, depth):
    p = write_source(tmp_path, WRITE + body, depth)
    d = arrayinfer.split(p, "dut", **INFER)
    assert d.instances[0].kind == "sram_2r1w"
    verify_original(d, p, tmp_path)


@YOSYS
def test_two_read_operands_can_drive_a_checked_writeback(tmp_path):
    p = write_source(
        tmp_path,
        """
        always @(posedge clk) if(we) bank[w]<=bank[a]^bank[b];
        assign lamps={bank[a],bank[b]};
        """,
    )
    assert arrayinfer.split(p, "dut", **INFER) is None
    d = arrayinfer.split(p, "dut", **INFER, allow_feedback=True)
    chip, phy = verify_original(d, p, tmp_path)
    assert len(d.state_bits) == 8 and len(chip.captures) == 2
    assert phy.stats["cts"]["min_commit_setup_rt"] > 0


@pytest.mark.parametrize(
    "body,depth",
    [
        (WRITE + "assign lamps={bank[a]^bank[c],bank[b]};", 4),
        (WRITE + "assign lamps={bank[a],bank[b]};", 5),
        (WRITE + "assign lamps={bank[a],bank[lamps[1:0]]};", 4),
        (
            (
                "always @(posedge clk) begin bank[w]<=data; bank[a]<=~data; end"
                " assign lamps={bank[a],bank[b]};"
            ),
            4,
        ),
    ],
)
def test_third_simultaneous_row_undefined_index_address_loop_and_double_write_decline(
    tmp_path, body, depth
):
    p = write_source(tmp_path, body, depth)
    assert arrayinfer.split(p, "dut", allow_feedback=True, **INFER) is None


@YOSYS
def test_explicit_generic_model_has_one_state_array_per_instance(tmp_path):
    p = tmp_path / "explicit.sv"
    p.write_text(
        """
        module explicit_rf(input clk,we,input [1:0] wa,ra,rb,d,output [1:0] qa,qb);
            rededa_sram_2r1w #(.DEPTH(4),.WIDTH(2)) file0 (
                .clk(clk),.we(we),.waddr(wa),.din(d),
                .raddr0(ra),.raddr1(rb),.dout0(qa),.dout1(qb)
            );
        endmodule
        """,
        encoding="ascii",
    )
    d = macro_rtl.split(p, "explicit_rf", [], allow_registers=True)
    assert d.instances[0].kind == "sram_2r1w" and len(d.state_bits) == 8
    assert d.state_bits[-1] == "file0.mem[3][1]"
    _, phy = assemble(d)
    model = tmp_path / "model.v"
    model.write_text(multiport.GENERIC, encoding="ascii")
    proof = formal.prove([p, model], d.top, phy.graph, tmp_path / "proof")
    assert proof["status"] == "PROVED", proof.get("reason")
    assert proof["state_bits"] == 8 and proof["checked_bits"] == 12


@YOSYS
def test_mixed_register_files_use_only_the_ports_they_require(tmp_path):
    p = tmp_path / "mixed.sv"
    p.write_text(
        """
        module mixed(input clk, write, a, b, w, data, output [3:0] q);
            reg shared[0:1], split[0:1], pair[0:1];
            always @(posedge clk) if(write) begin
                shared[a] <= data;
                split[w] <= data;
                pair[w] <= ~data;
            end
            assign q = {shared[a], split[a], pair[a], pair[b]};
        endmodule
        """,
        encoding="ascii",
    )
    d = arrayinfer.split(p, "mixed", **INFER)
    assert [(m.path, m.kind) for m in d.instances] == [
        ("shared", "sram"),
        ("split", "sram_1r1w"),
        ("pair", "sram_2r1w"),
    ]
    assert len(d.state_bits) == 6
    chip, _ = verify_original(d, p, tmp_path)
    assert len(chip.instances) == 3
    assert any(m["orient"] == "MY" for m in chip.instances)


def test_large_register_file_is_not_bit_blasted_during_inference(tmp_path):
    p = tmp_path / "large.sv"
    p.write_text(
        """
        module large_rf(input clk, load, input [11:0] dst, first, second,
                        input [15:0] data, output [15:0] lhs, rhs);
            reg [15:0] state [0:4095];
            always @(posedge clk) if(load) state[dst] <= data;
            assign lhs = state[first];
            assign rhs = state[second];
        endmodule
        """,
        encoding="ascii",
    )
    d = arrayinfer.split(p, "large_rf", **INFER)
    assert [m.kind for m in d.instances] == ["sram_2r1w"]
    assert len(d.state_bits) == 65536 and d.state_bits[-1] == "state[4095][15]"
    assert len(d.graph.nodes) == 1 + 1 + 3 * 12 + 3 * 16
    assert all(op in ("TRUE", "IN") for op, _ in d.graph.nodes.values())
