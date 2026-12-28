"""Verify published memory workloads with original RTL and the split read DAG."""

import csv
import hashlib
import itertools
import json
import shutil
import subprocess
from io import StringIO
from zipfile import ZipFile

import pytest

from examples.macros import qualify as q
from rededa import macro_rtl

TRACE = q.HERE / "traces"
ICARUS = pytest.mark.skipif(
    not (shutil.which("iverilog") and shutil.which("vvp")), reason="requires Icarus"
)


def load(file):
    with file.open(encoding="utf8", newline="") as stream:
        table = csv.DictReader(stream)
        assert table.fieldnames == ["drive", "expected", "expected_q", "phase"]
        return [q.Sample(**row) for row in table]


def read_bits(data, pins):
    return sum(data[k] << i for i, k in enumerate(pins))


def inject(values, names, word):
    for i, key in enumerate(names):
        values[key] = word >> i & 1


def execute(g, values):
    nodes = {1: 1}
    nodes.update((node, values[key]) for key, node in g.inputs.items())

    def bit(n):
        return nodes[abs(n)] ^ (n < 0)

    for n, (op, args) in g.nodes.items():
        if n in nodes:
            continue
        assert op in {"OR", "XOR"}
        nodes[n] = (
            int(any(map(bit, args))) if op == "OR" else bit(args[0]) ^ bit(args[1])
        )
    return {k: bit(n) for k, n in g.outputs.items()}


def settle(d, specs, data, state):
    values = dict(zip(d.inputs, map(int, data), strict=True))
    cells = {m.path: m for m in d.instances}
    rom = {s.name: s.words for s in specs if s.kind == "rom"}
    for level in d.islands:
        values.update(execute(level.graph, values))
        for path in level.reads:
            m = cells[path]
            addr = read_bits(values, m.addr)
            word = 0
            if addr < m.depth:
                if m.kind == "rom":
                    image = m.words or rom[m.module]
                    word = image[addr]
                else:
                    keys = list(m.state.values())[addr * m.width : (addr + 1) * m.width]
                    word = read_bits(state, keys)
            inject(values, m.outputs.values(), word)
    assert execute(d.graph, values) == {k: values[k] for k in d.graph.outputs}
    new = state.copy()
    for m in d.instances:
        if m.kind != "sram" or not values[m.inputs["we"]]:
            continue
        a = read_bits(values, m.addr)
        if a >= m.depth:
            continue
        din = read_bits(values, [v for k, v in m.inputs.items() if k.startswith("din")])
        selected = list(m.state.values())[a * m.width : (a + 1) * m.width]
        inject(new, selected, din)
    return "".join(str(values[k]) for k in d.outputs), new


@pytest.mark.parametrize("top", q.TOPS)
def test_archived_transcript_and_logic_islands(top):
    design, specs = q.design(top)
    main = load(TRACE / (top + ".csv"))
    sweep = load(TRACE / (top + ".readback.csv"))
    report = json.loads((TRACE / (top + ".json")).read_text())
    assert report["status"] == "PASS"
    assert report["vectors"] == len(main) and report["readback_vectors"] == len(sweep)
    assert report["input_order"] == [*design.inputs, design.clock]
    assert (
        report["output_order"] == design.outputs
        and report["state_order"] == design.state_bits
    )
    assert not main[0].drive.strip("0") and not main[0].expected_q.strip("0")
    assert main[-1].drive == sweep[-1].drive == main[0].drive
    assert "1" in main[-1].expected_q and main[-1].expected_q == report["final_q"]
    assert all(s.drive[-1] == "0" and s.expected_q == report["final_q"] for s in sweep)
    assert all(s.drive[0] == "0" for s in sweep)
    if top == "indirect":
        assert all(s.drive[1] == "0" for s in sweep)
    with ZipFile(TRACE / (top + ".evidence.zip")) as z:
        assert z.testzip() is None
        for file, digest in report["sha256"].items():
            assert hashlib.sha256(z.read(file)).hexdigest() == digest
        assert (
            z.read("top.sv").decode().splitlines()
            == (q.RTL / (top + ".sv")).read_text().splitlines()
        )
        q.verify_log(main + sweep, z.read("simulation.log").decode())
        assert "force " not in z.read("bench.sv").decode()
        csvtext = z.read(top + ".csv").decode()
        assert [q.Sample(**row) for row in csv.DictReader(StringIO(csvtext))] == main
    state = dict.fromkeys(design.state_bits, 0)
    previous = main[0].drive
    edges = 0
    for i, sample in enumerate(main + sweep):
        data = sample.drive[:-1]
        before, next_state = settle(design, specs, data, state)
        if sample.drive[-1] == "1" and previous[-1] == "0":
            assert previous[:-1] == data
            state = next_state
            edges += 1
            observed, _ = settle(design, specs, data, state)
        else:
            observed = before
        assert observed == sample.expected, (top, i, sample.phase)
        assert sample.expected_q == "".join(
            str(state[pin]) for pin in design.state_bits
        ), (top, i, sample.phase)
        previous = sample.drive
    assert report["rising_edges"] == edges


@pytest.mark.parametrize("top", q.TOPS)
@ICARUS
def test_generate_again_using_real_icarus(tmp_path, top):
    summary = q.generate(top, tmp_path)
    assert (
        summary["icarus_compared"] == summary["vectors"] + summary["readback_vectors"]
    )
    for suffix in (".csv", ".readback.csv"):
        assert load(tmp_path / (top + suffix)) == load(TRACE / (top + suffix))


@pytest.mark.parametrize(
    "top,codes,invalid",
    [
        ("banked_sram", 16, set()),
        ("rom_to_ram", 16, {13, 14, 15}),
        ("generated_banks", 32, {n for n in range(32) if n % 8 >= 5}),
    ],
)
def test_every_code_and_high_phase_protection(top, codes, invalid):
    main = load(TRACE / (top + ".csv"))
    sweep = load(TRACE / (top + ".readback.csv"))
    d, _ = q.design(top)

    def value(sample, bus):
        return int(
            "".join(
                bit
                for bit, pin in zip(sample.drive[:-1], d.inputs, strict=True)
                if pin.split("[")[0] == bus
            )[::-1],
            2,
        )

    for phase in [
        "fill_edge",
        "disabled_edge",
        "overwrite_edge",
        "retain_edge",
        "final_sweep",
        "neighbor",
    ]:
        assert {value(s, "addr") for s in main if s.phase == phase} == set(range(codes))
    assert [value(s, "addr") for s in sweep] == [*range(codes), 0]
    if top == "rom_to_ram":
        assert {value(s, "index") for s in main if s.phase == "fill_edge"} == set(
            range(16)
        )
        assert {
            value(s, "index") for s in main if s.phase == "invalid_rom_edge"
        } == invalid
        assert len({value(s, "mask") for s in main}) >= 16
    for before, after in itertools.pairwise(main):
        if after.phase == "fill_high_hold":
            assert (
                before.drive[-1] == after.drive[-1] == "1"
                and before.drive != after.drive
            )
            assert before.expected_q == after.expected_q
        if after.phase == "disabled_edge" or value(after, "addr") in invalid:
            assert before.expected_q == after.expected_q
    for s in sweep:
        if value(s, "addr") in invalid:
            assert not s.expected.strip("0")


def test_indirect_commit_uses_old_address_and_ignores_unimplemented_row():
    rows = load(TRACE / "indirect.csv")
    updates = [
        (p, n) for p, n in itertools.pairwise(rows) if n.phase == "concurrent_edge"
    ]
    assert len(updates) == 8
    for old_target, (before, after) in enumerate(updates):
        old_q = int(before.expected_q[::-1], 2)
        q_word = int(after.expected_q[::-1], 2)
        slot = old_target % 4
        assert (old_q >> (3 * slot)) & 7 == old_target
        assert (q_word >> (3 * slot)) & 7 == (old_target + 1) % 8
        if old_target < 7:
            assert (q_word >> (12 + old_target * 5)) & 31 == 10 ^ old_target
        else:
            assert old_q >> 12 == q_word >> 12


def test_inline_images_are_unpacked_per_instance():
    d = macro_rtl.split(q.RTL / "inline_memory.sv", "inline_memory", [])
    first, second, ram = d.instances
    assert first.module == second.module == "rededa_rom"
    assert first.words == (1, 4, 9, 3, 12) and second.words == (2, 3, 1)
    assert not first.state and not second.state and len(ram.state) == 16
    assert ram.words == () and d.clock == "bus_clk"
    for row in range(4):
        for code in range(8):
            data = q.bits(1 | (code << 1) | (row << 4), len(d.inputs))
            state = dict.fromkeys(d.state_bits, 0)
            y, updated = settle(d, [], data, state)
            key = [2, 3, 1, 0][row] * 5
            assert int(y[::-1], 2) == key
            post, _ = settle(d, [], data, updated)
            assert int(post[::-1], 2) == [1, 4, 9, 3, 12, 0, 0, 0][code]


def test_inline_lookup_all_codes():
    d = macro_rtl.split(q.RTL / "inline_lookup.sv", "inline_lookup", [])
    assert not d.clock and not d.state_bits
    assert d.instances[0].words == (1, 4, 9, 3, 12)
    for code in range(16):
        y, _ = settle(d, [], q.bits(code, 4), {})
        expect = [1, 4, 9, 3, 12, 0, 0, 0][(code & 7) ^ 1] ^ (15 if code >= 8 else 0)
        assert int(y[::-1], 2) == expect


@pytest.mark.parametrize("digit", ["x", "z", "X", "Z"])
def test_inline_unknown_init_is_rejected(tmp_path, digit):
    src = tmp_path / "top.sv"
    src.write_text(
        "module top(input a,output q);"
        f"rededa_rom #(.DEPTH(2),.WIDTH(1),.INIT(2'b0{digit})) bad(a,q);endmodule"
    )
    with pytest.raises(ValueError, match="bad.INIT.*X/Z"):
        macro_rtl.split(src, "top", [])


def test_wide_initialization_same_shape_distinct_images(tmp_path):
    src = tmp_path / "top.sv"
    values = [(i * 93 + 33) & 511 for i in range(21)]
    init = sum(v << (9 * i) for i, v in enumerate(values))
    src.write_text(
        "module top(input [4:0] addr, output [8:0] a,b);"
        f"rededa_rom #(.DEPTH(21),.WIDTH(9),.INIT(189'h{init:x})) table_a(addr,a);"
        "rededa_rom #(.DEPTH(21),.WIDTH(9),.INIT('1)) table_b(addr,b);endmodule"
    )
    a, b = macro_rtl.split(src, "top", []).instances
    assert a.words == tuple(values) and b.words == (511,) * 21


@ICARUS
def test_inline_models_against_icarus_all_addresses(tmp_path):
    # This independent packed-select reference also works before a physical
    # implementation of the generic ROM has been installed.
    reference = """module rededa_rom #(
        parameter integer DEPTH=16, WIDTH=8,
        parameter [DEPTH*WIDTH-1:0] INIT=0
    ) (input wire [$clog2(DEPTH)-1:0] addr, output wire [WIDTH-1:0] data);
        assign data = (addr < DEPTH) ? INIT[addr*WIDTH +: WIDTH] : {WIDTH{1'b0}};
    endmodule
    """
    bench = """module tb;
        reg [4:0] pins;
        reg clk;
        wire [3:0] lookup, loaded;
        inline_lookup a(pins[2:0],pins[3],lookup);
        inline_memory b(clk,1'b1,pins[2:0],pins[4:3],loaded);
        integer i;
        initial begin
            clk=0;
            for (i=0;i<32;i=i+1) begin
                pins=i;
                #1 clk=1;
                #1 $display("%h %h %h %h",lookup,b.key,b.ram.mem[pins[4:3]],loaded);
                clk=0;
                #1;
            end
        end
    endmodule"""
    (tmp_path / "models.sv").write_text(
        getattr(q.macrogen, "GENERIC_ROM", reference) + "\n" + q.macrogen.GENERIC_RAM
    )
    (tmp_path / "bench.sv").write_text(bench)
    sources = [q.RTL / "inline_lookup.sv", q.RTL / "inline_memory.sv"]
    subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-s",
            "tb",
            "-o",
            "bench.vvp",
            "bench.sv",
            "models.sv",
            *sources,
        ],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
    log = subprocess.run(
        ["vvp", "bench.vvp"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    first, second, _ = macro_rtl.split(sources[1], "inline_memory", []).instances
    table = macro_rtl.split(sources[0], "inline_lookup", []).instances[0]
    assert len(log.stdout.splitlines()) == 32
    for i, line in enumerate(log.stdout.splitlines()):
        index = i & 7
        row = i >> 3
        key = second.words[row] if row < second.depth else 0
        value = first.words[index] if index < first.depth else 0
        direct = table.words[index ^ 1] if (index ^ 1) < table.depth else 0
        assert [int(v, 16) for v in line.split()] == [
            direct ^ (15 if i & 8 else 0),
            key,
            value ^ (key * 5),
            value,
        ]


@pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")
def test_multiple_inline_images_survive_yosys_blackbox_elaboration(tmp_path):
    (tmp_path / "boxes.sv").write_text(macro_rtl.blackboxes([]))
    shutil.copyfile(q.RTL / "inline_memory.sv", tmp_path / "top.sv")
    (tmp_path / "stub.ys").write_text(
        "read_verilog -sv boxes.sv top.sv\n"
        "hierarchy -check -top inline_memory\nproc\nwrite_json stub.json\n"
    )
    subprocess.run(
        [shutil.which("yosys"), "-s", "stub.ys"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=60,
    )
    cells = json.loads((tmp_path / "stub.json").read_text())["modules"][
        "inline_memory"
    ]["cells"]
    for m in macro_rtl.split(q.RTL / "inline_memory.sv", "inline_memory", []).instances:
        params = cells[m.path]["parameters"]
        assert int(params["WIDTH"], 2) == m.width and int(params["DEPTH"], 2) == m.depth
        if m.kind == "rom":
            assert int(params["INIT"], 2) == sum(
                word << (i * m.width) for i, word in enumerate(m.words)
            )
