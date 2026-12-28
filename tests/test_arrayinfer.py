"""Behavioral arrays are inferred without providing a replacement gold model."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from rededa import arrayinfer, assembly, formal, macro_rtl, macrogen

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/macros/rtl/array_controller.sv"
QUEUE = ROOT / "examples/macros/rtl/queue_controller.sv"
PDK = json.loads((ROOT / "src/minechip/pdk/weave26.json").read_text(encoding="utf8"))
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")


def source(path, content):
    path.write_text(content, encoding="utf8")
    return path


def fixture(tmp_path, body, *, depth=4, addr_width=2):
    return source(
        tmp_path / "dut.sv",
        f"""
        module dut(input c, en, b, input [{addr_width - 1}:0] a, other,
                   input [3:0] data, output [3:0] out);
            reg [3:0] storage [0:{depth - 1}];
            {body}
        endmodule
        """,
    )


def verify(tmp_path, paths, d, **kw):
    """Build real voxels, extract logic, compare only against the original HDLs."""
    assert d is not None
    assert all(m.inferred for m in d.instances)
    masters = {
        m.path: macrogen.make(macrogen.Spec(m.kind, m.depth, m.width))
        for m in d.instances
    }
    p, phy = assembly.build(d, masters, PDK, base=74)
    assert p.blocks and set(phy.graph["state"]) == set(d.state_bits)
    assert not any(v.startswith("redstone_wire") for v in p.blocks.values())
    assert all(
        v["inferred"] and v["state_map"] == m.state
        for v, m in zip(p.instances, d.instances, strict=True)
    )
    out = tmp_path / "formal"
    report = formal.prove(paths, d.top, phy.graph, out, **kw)
    assert report["status"] == "PROVED", report.get("reason")
    assert report["checked_bits"] == len(d.state_bits) + len(d.outputs)
    archive = json.loads((out / "rtl/manifest.json").read_text(encoding="utf8"))
    assert len(archive["roots"]) == len(paths)
    assert not any(x["name"] == "memory-models.v" for x in archive["units"])
    for path, rel in zip(paths, archive["roots"], strict=True):
        assert (out / "rtl" / rel).read_bytes() == path.read_bytes()
    return report


def test_same_module_non_power_of_two_keeps_controller_and_original_state():
    d = arrayinfer.split(SAMPLE, "array_controller")
    assert isinstance(d, macro_rtl.SplitDesign)
    assert d.inputs == ["reset"] and d.clock == "clk"
    assert d.outputs == [f"led[{i}]" for i in range(4)]
    assert len(d.instances) == 1
    m = d.instances[0]
    assert (m.path, m.kind, m.depth, m.width) == ("history", "sram", 13, 4)
    assert m.inferred and m.module == "rededa_sram" and m.clock == "clk"
    assert list(m.inputs) == [
        "we",
        *[f"addr[{i}]" for i in range(4)],
        *[f"din[{i}]" for i in range(4)],
    ]
    assert m.outputs["dout[1]"] == "history.dout[1]"
    assert m.state["mem[12][3]"] == "history[12][3]"
    assert d.state_bits[:52] == [
        f"history[{i}][{k}]" for i in range(13) for k in range(4)
    ]
    assert len(d.state_bits) == 61 and len(d.registers) == 9
    assert d.registers["reading"] == ("$Q.reading", "$D.reading")
    assert d.islands[0].reads == ["history"]
    assert d.islands[1].sources["history.dout[2]"] == "history"
    assert not d.graph.state_bits and not d.graph.next_bits
    assert all(p["result"] == "unsat" for p in d.graph.guard_proofs)


@YOSYS
def test_original_hdl_and_extracted_controller_all_65_endpoints(tmp_path):
    d = arrayinfer.split([SAMPLE], "array_controller")
    report = verify(tmp_path, [SAMPLE], d)
    assert report["state_bits"] == 61 and report["checked_bits"] == 65


@YOSYS
def test_nested_parameterized_array_with_port_aliases_and_includes(tmp_path):
    includes = tmp_path / "headers"
    includes.mkdir()
    source(includes / "bus.svh", "`define BITS 3\n")
    child = source(
        tmp_path / "peripheral.sv",
        """
        `include "bus.svh"
        module peripheral #(parameter N = 4)
         (input ck, req, input [$clog2(N)-1:0] x, input [`BITS-1:0] v, output [`BITS-1:0] q);
          reg [`BITS-1:0] pages [N-1:0];
          wire [$clog2(N)-1:0] wr = x;
          wire [$clog2(N)-1:0] rd = x;
          always @(posedge ck)
            if (req && wr<N) pages[wr] <= v ^ `SALT;
          assign q = rd < N ? pages[rd] : 3'b101;
        endmodule
        """,
    )
    parent = source(
        tmp_path / "wrap.sv",
        """
        module wrap #(parameter ROWS=4)
         (input bus_clock, request, input [$clog2(ROWS)-1:0] addr,
          input [2:0] value, output reg [2:0] light);
          wire [2:0] saved;
          wire edge_clock=bus_clock;
          peripheral #(.N(ROWS)) u(edge_clock,request,addr,value,saved);
          always @(posedge bus_clock) light<=saved;
        endmodule
        """,
    )
    opts = {
        "parameters": {"ROWS": 5},
        "include_dirs": [includes],
        "defines": {"SALT": "3'b110"},
    }
    d = arrayinfer.split([child, parent], "wrap", **opts)
    assert d.clock == "bus_clock" and len(d.registers) == 3
    assert d.instances[0].path == "u.pages"
    assert d.instances[0].state["mem[4][2]"] == "u.pages[4][2]"
    assert len(d.state_bits) == 18 and d.graph.guard_proofs
    verify(tmp_path, [child, parent], d, **opts)


@YOSYS
def test_generated_banks_have_separate_symbols_and_state(tmp_path):
    p = source(
        tmp_path / "striped.sv",
        """
        module striped(input clock,w, input [1:0] x, input [3:0] d, output [3:0] q);
         for(genvar g=0; g<2; g=g+1) begin: lanes
           logic [1:0] cache [3:0];
           always_ff @(posedge clock) if (w) cache[x]<=d[2*g+:2];
           assign q[2*g+:2]=cache[x];
         end
        endmodule
        """,
    )
    d = arrayinfer.split(p, "striped")
    assert [m.path for m in d.instances] == ["lanes[0].cache", "lanes[1].cache"]
    assert len(set(d.state_bits)) == 16
    assert d.islands[0].reads == ["lanes[0].cache", "lanes[1].cache"]
    verify(tmp_path, [p], d)


@YOSYS
def test_one_bit_array_omits_the_packed_suffix(tmp_path):
    p = source(
        tmp_path / "flag.sv",
        """
        module flag(input ck,w,idx,d, output out);
          reg flags [0:1];
          always @(posedge ck) if(w) flags[idx] <= d;
          assign out=flags[idx];
        endmodule
        """,
    )
    d = arrayinfer.split(p, "flag")
    m = d.instances[0]
    assert m.state == {"mem[0]": "flags[0]", "mem[1]": "flags[1]"}
    assert list(m.inputs) == ["we", "addr", "din"] and list(m.outputs) == ["dout"]
    verify(tmp_path, [p], d)


@YOSYS
@pytest.mark.parametrize(
    "write,read,aw",
    [
        ("if(en) storage[other]<=data;", "en ? 4'hf : storage[a]", 2),
        ("begin if(en) storage[a]<=data; if(b) storage[a]<=4'ha; end", "storage[a]", 2),
        ("if(en) storage[a]<=data;", "a<4 ? storage[a] : 4'h7", 4),
        ("if(en && a==other) storage[a]<=data;", "storage[other]", 2),
    ],
)
def test_guarded_access_priority_wide_addresses_and_aliases(tmp_path, write, read, aw):
    p = fixture(
        tmp_path, f"always @(posedge c) {write}\nassign out={read};", addr_width=aw
    )
    d = arrayinfer.split(p, "dut")
    verify(tmp_path, [p], d)


@YOSYS
def test_decoded_loop_collapses_only_the_complete_predicate_set(tmp_path):
    body = """
    always @(posedge c) if(en) storage[a]<=data;
    reg [3:0] muxed;
    integer i;
    always @* begin
        muxed=4'hb;
        for (i=0;i<5;i=i+1) if(a==i) muxed=storage[i];
    end
    assign out=muxed;
    """
    p = fixture(tmp_path, body, depth=5, addr_width=3)
    d = arrayinfer.split(p, "dut")
    assert d is not None
    short = source(
        tmp_path / "guarded.sv",
        p.read_text(encoding="utf8").replace(
            body,
            "always @(posedge c) if(en) storage[a]<=data; assign out=a<5?storage[a]:4'hb;",
        ),
    )
    direct = arrayinfer.split(short, "dut")
    assert len(d.graph.nodes) == len(direct.graph.nodes)
    verify(tmp_path, [p], d)


@YOSYS
def test_partial_decode_preserves_hole_and_nonzero_default(tmp_path):
    p = fixture(
        tmp_path,
        """
        always @(posedge c) if(en) storage[a]<=data;
        reg [3:0] decoded;
        integer r;
        always @* begin
            decoded = 4'hd;
            for (r=0; r<5; r=r+1)
                if ((r!=2 || b) && a==r) decoded = storage[r];
        end
        assign out = decoded;
        """,
        depth=5,
        addr_width=3,
    )
    d = arrayinfer.split(p, "dut")
    # Row 2 must return the HDL default when b is low, and its word otherwise.
    verify(tmp_path, [p], d)


def test_unread_rows_are_not_extra_physical_state(tmp_path):
    p = fixture(
        tmp_path,
        """
        always @(posedge c) if(en) storage[a]<=data;
        reg [3:0] decoded;
        integer r;
        always @* begin
            decoded=0;
            for(r=0;r<4;r=r+1) if(r!=2 && a==r) decoded=storage[r];
        end
        assign out=decoded;
    """,
    )
    assert arrayinfer.split(p, "dut") is None


@YOSYS
def test_same_edge_registered_read_samples_the_pre_write_word(tmp_path):
    p = fixture(
        tmp_path,
        """
        reg [3:0] captured;
        always @(posedge c) begin
            if (en) storage[a]<=data;
            captured <= storage[a];
        end
        assign out = captured;
        """,
    )
    d = arrayinfer.split(p, "dut")
    assert d is not None and len(d.registers) == 4
    for i in range(4):
        assert (
            d.graph.outputs[f"$D.captured[{i}]"] == d.graph.inputs[f"storage.dout[{i}]"]
        )
    verify(tmp_path, [p], d)


def test_dependent_banks_ordered_by_asynchronous_address(tmp_path):
    p = source(
        tmp_path / "chain.sv",
        """
      module chain(input clk, init, load, input [1:0] idx,next_row,
                   input [3:0] data, output [3:0] result);
        reg [1:0] head[0:3];
        reg [3:0] body[0:3];
        wire [1:0] ptr=head[idx];
        always @(posedge clk) begin
          if(init) head[idx]<=next_row;
          if(load) body[ptr]<=data;
        end
        assign result=body[ptr];
      endmodule
    """,
    )
    d = arrayinfer.split(p, "chain")
    assert [s.reads for s in d.islands] == [["head"], ["body"], []]
    assert d.islands[1].sources["head.dout[0]"] == "head"


def test_writeback_requires_capable_backend_and_address_loops_never_pass(tmp_path):
    p = fixture(
        tmp_path,
        "always @(posedge c) if(en) storage[a]<=storage[a]^data; assign out=storage[a];",
    )
    assert arrayinfer.split(p, "dut") is None
    d = arrayinfer.split(p, "dut", allow_feedback=True)
    assert d.islands[0].reads == ["storage"]
    assert "storage.din[0]" in d.islands[1].graph.outputs
    p = fixture(
        tmp_path,
        "always @(posedge c) if(en) storage[a]<=data; assign out=storage[out[1:0]];",
    )
    assert arrayinfer.split(p, "dut", allow_feedback=True) is None


@pytest.mark.parametrize(
    "body",
    [
        "always @(posedge c) if(en) storage[other]<=data; assign out=storage[a];",
        "always @(posedge c) begin storage[a]<=data;storage[other]<=~data;end assign out=storage[a];",
        "always @(posedge c) if(en) storage[a]<=data; always @(posedge c) if(b) storage[a]<=~data; assign out=storage[a];",
        "always @(posedge c) if(en) storage[a][1]<=data[0]; assign out=storage[a];",
        "always @(posedge c) if(en) storage[a]=data; assign out=storage[a];",
        "always @(negedge c) if(en) storage[a]<=data; assign out=storage[a];",
        "always @(posedge (c&b)) if(en) storage[a]<=data; assign out=storage[a];",
        "always @(posedge c) if(en) storage[a]<=data; reg seen; always @(posedge b) seen<=storage[a][0]; assign out={storage[a][3:1],seen};",
        "initial storage[0]=0; always @(posedge c) if(en) storage[a]<=data; assign out=storage[a];",
        "always @(posedge c) if(en) storage[a]<=data; assign out={4{storage[a][0]}};",
        "always @(posedge c) if(en) storage[a]<=data; assign out=data;",
        "always @(posedge c) if(en) storage[a]<=data; assign out=storage[0];",
        "always @(posedge c) if(en) storage[a]<=data^{4{c}}; assign out=storage[a];",
        "always @(posedge c) if(en) storage[a]<=data; assign out=storage[a]^storage[other];",
        "assign out=en?data:0;",
    ],
)
def test_unsupported_or_ambiguous_arrays_do_not_change_the_original_source(
    tmp_path, body
):
    p = fixture(tmp_path, body)
    original = p.read_bytes()
    assert arrayinfer.split(p, "dut") is None
    assert p.read_bytes() == original
    assert not (tmp_path / "memory-models.v").exists()


def test_out_of_range_read_needs_a_provable_guard(tmp_path):
    p = fixture(
        tmp_path,
        "always @(posedge c) if(en) storage[a]<=data; assign out=storage[a];",
        depth=5,
        addr_width=3,
    )
    assert arrayinfer.split(p, "dut") is None
    p = fixture(
        tmp_path,
        "always @(posedge c) if(en) storage[a]<=data; assign out=a<6?storage[a]:0;",
        depth=5,
        addr_width=3,
    )
    assert arrayinfer.split(p, "dut") is None


def test_large_array_does_not_materialize_word_selection_logic(tmp_path):
    p = source(
        tmp_path / "memory.sv",
        """
        module memory(input clk, write, input [10:0] addr, input [15:0] data, output [15:0] q);
          reg [15:0] tile [0:2047];
          always @(posedge clk) if(write) tile[addr]<=data;
          assign q=tile[addr];
        endmodule
    """,
    )
    d = arrayinfer.split(p, "memory")
    assert len(d.state_bits) == 32768 and d.state_bits[-1] == "tile[2047][15]"
    assert len(d.graph.nodes) == 1 + 1 + 11 + 16 + 16
    assert d.graph.state_bits == {} and d.registers == {}


@YOSYS
def test_streaming_queue_reads_two_rows_behind_write_pointer(tmp_path):
    assert arrayinfer.split(QUEUE, "queue_controller") is None
    d = arrayinfer.split(QUEUE, "queue_controller", allow_dual=True)
    assert len(d.instances) == 1 and len(d.registers) == 8
    m = d.instances[0]
    assert (m.kind, m.path, m.module) == ("sram_1r1w", "slots", "rededa_sram_1r1w")
    assert m.clock == "clk" and m.state["mem[5][1]"] == "slots[5][1]"
    assert m.addr == [f"slots.raddr[{i}]" for i in range(3)]
    assert len(d.state_bits) == 40
    assert verify(tmp_path, [QUEUE], d)["checked_bits"] == 44


@YOSYS
def test_dual_non_power_of_two_independent_addresses_and_priority(tmp_path):
    p = fixture(
        tmp_path,
        """
        always @(posedge c) begin
            if (en) storage[other] <= data;
            if (b && other < 5) storage[other] <= ~data;
        end
        wire [2:0] selected = a;
        assign out = a < 5 ? storage[selected] : 4'hd;
        """,
        depth=5,
        addr_width=3,
    )
    assert arrayinfer.split(p, "dut") is None
    d = arrayinfer.split(p, "dut", allow_dual=True)
    assert [m.kind for m in d.instances] == ["sram_1r1w"]
    assert d.graph.guard_proofs
    for i in range(3):
        assert d.graph.outputs[f"storage.waddr[{i}]"] == d.graph.inputs[f"other[{i}]"]
        assert d.graph.outputs[f"storage.raddr[{i}]"] == d.graph.inputs[f"a[{i}]"]
    assert verify(tmp_path, [p], d)["checked_bits"] == 24


@YOSYS
def test_mixed_array_ports_selected_per_bank_after_linking_aliases(tmp_path):
    p = source(
        tmp_path / "mixed.sv",
        """
        module mixed(input clk, write, input [1:0] x, y, data, output [3:0] out);
            reg [1:0] shared [0:3];
            reg [1:0] concurrent [0:3];
            wire [1:0] alias_x = x;
            always @(posedge clk)
                if(write) begin
                    shared[x] <= data;
                    concurrent[y] <= ~data;
                end
            assign out = {shared[alias_x], concurrent[x]};
        endmodule
        """,
    )
    d = arrayinfer.split(p, "mixed", allow_dual=True)
    assert [(m.path, m.kind) for m in d.instances] == [
        ("shared", "sram"),
        ("concurrent", "sram_1r1w"),
    ]
    assert all(x["result"] == "unsat" for x in d.graph.guard_proofs)
    assert verify(tmp_path, [p], d)["checked_bits"] == 20


@pytest.mark.parametrize(
    "write,read",
    [
        ("if(en) storage[other]<=data;", "en ? 4'ha : storage[a]"),
        ("if(en && a==other) storage[a]<=data;", "storage[other]"),
        ("if(en) storage[a]<=data;", "storage[a]"),
    ],
)
def test_shared_port_preferred_when_proven_sufficient(tmp_path, write, read):
    p = fixture(tmp_path, f"always @(posedge c) {write} assign out={read};")
    d = arrayinfer.split(p, "dut", allow_dual=True)
    assert d.instances[0].kind == "sram"
    assert "addr[0]" in d.instances[0].inputs


@pytest.mark.parametrize(
    "body",
    [
        "always @(posedge c) if(en) storage[other]<=data; assign out=storage[a]^storage[other];",
        "always @(posedge c) begin storage[a]<=data;storage[other]<=~data;end assign out=storage[a];",
        "always @(posedge c) if(en) storage[other]<=data; assign out=storage[out[1:0]];",
        "always @(posedge c) if(en) storage[other][0]<=data[0]; assign out=storage[a];",
        "always @(posedge c) if(en) storage[other]<=data; always @(posedge c) if(b) storage[other]<=~data; assign out=storage[a];",
    ],
)
def test_dual_never_adds_a_second_read_or_write_port(tmp_path, body):
    p = fixture(tmp_path, body)
    assert arrayinfer.split(p, "dut", allow_dual=True, allow_feedback=True) is None


@pytest.mark.parametrize("read", ["storage[a]", "a<6?storage[a]:4'b0"])
def test_undefined_read_cannot_hide_behind_a_different_write_address(tmp_path, read):
    p = fixture(
        tmp_path,
        f"always @(posedge c) if(en) storage[other]<=data; assign out={read};",
        depth=5,
        addr_width=3,
    )
    assert arrayinfer.split(p, "dut", allow_dual=True) is None


@YOSYS
def test_decoded_dual_read_recovers_the_original_address_bus(tmp_path):
    body = """
    reg [3:0] muxed;
    integer i;
    always @* begin
        muxed=4'hb;
        for (i=0;i<5;i=i+1) if(a==i) muxed=storage[i];
    end
    assign out=muxed;
    """
    p = fixture(
        tmp_path,
        "always @(posedge c) if(en) storage[other]<=data;" + body,
        depth=5,
        addr_width=3,
    )
    simple = source(
        tmp_path / "guarded.sv",
        p.read_text(encoding="utf8").replace(body, "assign out=a<5?storage[a]:4'hb;"),
    )
    d = arrayinfer.split(p, "dut", allow_dual=True)
    direct = arrayinfer.split(simple, "dut", allow_dual=True)
    assert d.instances[0].kind == "sram_1r1w"
    assert len(d.graph.nodes) == len(direct.graph.nodes)
    for i in range(3):
        assert d.graph.outputs[f"storage.raddr[{i}]"] == d.graph.inputs[f"a[{i}]"]
    assert verify(tmp_path, [p], d)["checked_bits"] == 24


@YOSYS
@pytest.mark.parametrize(
    "write,samples",
    [
        ("storage[out[1:0]] <= data;", 2),
        ("storage[other] <= storage[a] ^ data;", 4),
    ],
)
def test_dual_read_to_write_feedback_only_through_checked_capture(
    tmp_path, write, samples
):
    p = fixture(tmp_path, f"always @(posedge c) if(en) {write} assign out=storage[a];")
    assert arrayinfer.split(p, "dut", allow_dual=True) is None
    d = arrayinfer.split(p, "dut", allow_dual=True, allow_feedback=True)
    m = d.instances[0]
    assert m.kind == "sram_1r1w"
    chip, phy = assembly.build(
        d,
        {m.path: macrogen.make(macrogen.Spec(m.kind, m.depth, m.width))},
        PDK,
        base=74,
    )
    assert len(chip.captures) == phy.stats["cts"]["capture_bits"] == samples
    assert phy.stats["cts"]["min_commit_setup_rt"] > 0
    assert set(phy.graph["state"]) == set(d.state_bits)
    assert not set(chip.captures).intersection(d.state_bits)
    proof = formal.prove([p], d.top, phy.graph, tmp_path / "formal")
    assert proof["status"] == "PROVED", proof.get("reason")
    assert proof["state_bits"] == 16 and proof["checked_bits"] == 20


def test_inconclusive_address_check_does_not_justify_port_selection(
    tmp_path, monkeypatch
):
    from rededa import redproof

    p = fixture(
        tmp_path,
        "always @(posedge c) if(en) storage[other]<=data; assign out=storage[a];",
    )
    assert arrayinfer.split(p, "dut", allow_dual=True) is not None
    monkeypatch.setattr(redproof, "guards", lambda nodes, tests: ["unknown" for _ in tests])
    assert arrayinfer.split(p, "dut", allow_dual=True) is None


def test_large_dual_array_keeps_only_pin_level_peripheral_logic(tmp_path):
    p = source(
        tmp_path / "memory.sv",
        """
        module memory(input clk, write, input [11:0] wr, rd,
                      input [15:0] data, output [15:0] result);
            reg [15:0] tile [0:4095];
            always @(posedge clk) if(write) tile[wr]<=data;
            assign result=tile[rd];
        endmodule
        """,
    )
    d = arrayinfer.split(p, "memory", allow_dual=True)
    assert len(d.state_bits) == 65536 and d.state_bits[-1] == "tile[4095][15]"
    assert d.instances[0].kind == "sram_1r1w"
    assert len(d.graph.nodes) == 1 + 1 + 12 + 12 + 16 + 16
    assert all(op in ("TRUE", "IN") for op, _ in d.graph.nodes.values())


@YOSYS
def test_grouped_dual_lanes_with_single_bit_wires_keep_distinct_state(tmp_path):
    p = source(
        tmp_path / "lanes.sv",
        """
        module lanes(input clk, write, wr, rd, input [1:0] data, output [1:0] out);
            for (genvar i=0; i<2; i++) begin: per_lane
                logic flags [0:1];
                always_ff @(posedge clk) if (write) flags[wr] <= data[i];
                assign out[i] = flags[rd];
            end
        endmodule
        """,
    )
    d = arrayinfer.split(p, "lanes", allow_dual=True)
    assert [m.kind for m in d.instances] == ["sram_1r1w", "sram_1r1w"]
    for i, m in enumerate(d.instances):
        assert m.state["mem[1]"] == f"per_lane[{i}].flags[1]"
        assert list(m.inputs) == ["we", "waddr", "din", "raddr"]
    assert verify(tmp_path, [p], d)["checked_bits"] == 6
