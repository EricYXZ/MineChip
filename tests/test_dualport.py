"""Check 1R1W memory at the physical pin, word, netlist and library boundaries."""

from __future__ import annotations

import itertools
import json
import random
import shutil
from pathlib import Path

import pytest

from rededa import (
    assembly,
    dualport,
    formal,
    lvs,
    macro_rtl,
    macrogen,
    memrtl,
    padcheck,
)

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/macros/rtl/scratchpad.sv"
PDK = json.loads((ROOT / "src/minechip/pdk/weave26.json").read_text(encoding="utf8"))
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")


def bus(stem, bits):
    return [stem] if bits == 1 else [f"{stem}[{k}]" for k in range(bits)]


def bits(word, pins):
    return {name: (word >> k) & 1 for k, name in enumerate(pins)}


def physical(depth, width):
    spec = macrogen.Spec("sram_1r1w", depth, width)
    master = dualport.make(spec)
    fixture = macrogen.fixture(master)
    circuit = lvs.extract(vars(fixture), fixture.blocks)
    return master, fixture, circuit


@pytest.mark.parametrize(
    "depth,width", [(2, 1), (3, 1), (4, 3), (5, 4), (8, 4), (13, 7), (16, 8)]
)
def test_two_addresses_share_the_original_footprint_and_one_physical_q(depth, width):
    master, fixture, circuit = physical(depth, width)
    original = macrogen.make(macrogen.Spec("sram", depth, width))
    aw = (depth - 1).bit_length()
    assert master.low == (0, 0, 0)
    assert master.size == original.size == [4 * (aw + width) + 9, 21, 4 * depth + 16]
    assert master.registers == original.registers
    assert list(master.registers) == memrtl.state_names(depth, width)
    q = {reg["q"] for reg in master.registers.values()}
    assert len(q) == depth * width
    assert all(master.blocks[p].startswith("repeater[") for p in q)
    assert master.sram["mode"] == "1R1W"
    assert not master.pads
    assert all(
        b.split("[")[0] not in {"lever", "redstone_lamp", "redstone_wire"}
        for b in master.blocks.values()
    )
    assert list(master.inputs) == [
        "we",
        *bus("waddr", aw),
        *bus("din", width),
        *bus("raddr", aw),
        "clk",
    ]
    assert list(master.outputs) == bus("dout", width)
    assert all(y == z == 0 for x, y, z in master.inputs.values())
    assert all(y == 20 and z == master.high[2] for x, y, z in master.outputs.values())
    assert len(set(master.inputs.values())) == len(master.inputs)
    for r, w in zip(bus("raddr", aw), bus("waddr", aw), strict=True):
        assert master.inputs[r][0] == master.inputs[w][0] + 2
    for stem, y in (("waddr", 6), ("raddr", 13)):
        for bit, name in enumerate(bus(stem, aw)):
            for polarity in (0, 1):
                x = master.inputs[name][0] + 2 * polarity
                last = max(r for r in range(depth) if (r >> bit) & 1 == polarity)
                tip = max(
                    p[2]
                    for p, tag in master.tags.items()
                    if tag == "IN." + name and p[:2] == (x, y)
                )
                assert tip == 14 + 4 * last
                assert master.blocks[x, y + 1, tip] == "redstone_torch"
    assert circuit.stats["clocked_bits"] == depth * width
    assert circuit.stats["cts"]["banks"] == 1
    assert len(circuit.stats["cts"]["pulse_sources"]) == 1
    assert circuit.stats["cts"]["pulse_width_rt"] == 8
    assert padcheck.verify(vars(fixture), circuit)["status"] == "PASS"


def test_cones_prove_read_and_write_buses_are_physically_independent():
    depth, width = 5, 3
    _, _, circuit = physical(depth, width)
    g = circuit.graph
    cones = {node: {pin} for pin, node in {**g["inputs"], **g["state"]}.items()}
    for node in circuit.order:
        if node not in cones:
            cones[node] = set().union(
                *(cones[source] for source in g["nodes"][node][1])
            )
    for k in range(width):
        out = g["outputs"][f"dout[{k}]"]
        assert cones[out] == {
            *bus("raddr", 3),
            *(f"mem[{r}][{k}]" for r in range(depth)),
        }
        for r in range(depth):
            state = f"mem[{r}][{k}]"
            assert cones[g["next"][state]] == {
                "we",
                *bus("waddr", 3),
                f"din[{k}]",
                state,
            }


def check_step(circuit, old, width, we, wr, rd, data):
    depth = len(old)
    aw = (depth - 1).bit_length()
    inputs = {
        "we": we,
        **bits(wr, bus("waddr", aw)),
        **bits(rd, bus("raddr", aw)),
        **bits(data, bus("din", width)),
    }

    def state(rows):
        return {
            name: v
            for row, word in enumerate(rows)
            for name, v in bits(word, bus(f"mem[{row}]", width)).items()
        }

    def read(rows):
        return bits(rows[rd] if rd < depth else 0, bus("dout", width))

    snapshot = circuit.values(inputs, state(old))
    before, following = snapshot["outputs"], snapshot["next"]
    assert before == read(old)
    expected = list(old)
    if we and wr < depth:
        expected[wr] = data
    assert following == state(expected)
    # Keep addresses fixed across the active edge. Once the array settles,
    # same-address accesses expose the newly committed word.
    after = circuit.values(inputs, following)["outputs"]
    assert after == read(expected)


def test_all_512_cases_including_unmapped_addresses_and_disabled_write():
    _, _, circuit = physical(3, 1)
    for state, we, wr, rd, word in itertools.product(
        range(8), range(2), range(4), range(4), range(2)
    ):
        initial = [(state >> j) & 1 for j in range(3)]
        check_step(circuit, initial, 1, we, wr, rd, word)


def test_arbitrary_prior_state_and_bit_lanes():
    _, _, circuit = physical(13, 7)
    rng = random.Random(1104)
    for wr, rd, we in itertools.product(
        (0, 2, 7, 12, 13, 15), (0, 2, 7, 12, 13, 15), range(2)
    ):
        old = [rng.getrandbits(7) for _ in range(13)]
        check_step(circuit, old, 7, we, wr, rd, rng.getrandbits(7))


@YOSYS
def test_generated_fixed_model_exports_reload_and_swapped_address_counterexample(
    tmp_path,
):
    spec = macrogen.Spec("sram_1r1w", 5, 3, "line_store")
    target = tmp_path / spec.name
    manifest = macrogen.generate(spec, target)
    assert manifest["proof"] == "PROVED"
    assert all(
        (target / f"{spec.name}.{extension}").is_file()
        for extension in ["lef", "lib", "blackbox.v", "svg", "sv"]
    )
    assert (target / "macro.html").is_file()
    assert (target / (spec.name + ".sv")).read_text(encoding="utf8") == dualport.model(
        spec.name, 5, 3
    )
    abstract = json.loads((target / "abstract.json").read_text(encoding="utf8"))
    assert all(
        p["use"] == "address"
        for p in abstract["pins"]
        if p["name"].startswith(("waddr", "raddr"))
    )
    ok = json.loads((target / "formal/equivalence.json").read_text(encoding="utf8"))
    assert ok["checked_bits"] == 18 and ok["state_bits"] == 15
    loaded = macrogen.load(target)
    assert loaded.spec == spec
    assert loaded.blocks == dualport.make(spec).blocks
    f = macrogen.fixture(loaded)
    a, b = "raddr[0]", "waddr[0]"
    f.inputs[a], f.inputs[b] = f.inputs[b], f.inputs[a]
    corrupted = lvs.extract(vars(f), f.blocks)
    proof = formal.prove(
        target / (spec.name + ".sv"), spec.name, corrupted.graph, tmp_path / "bad"
    )
    assert proof["status"] == "COUNTEREXAMPLE", proof.get("reason")


def test_generic_interface_addresses_and_scratchpad_sequence():
    design = macro_rtl.split(DEMO, "scratchpad", [], allow_registers=True)
    assert len(design.instances) == 1
    inst = design.instances[0]
    assert inst.kind == "sram_1r1w" and (inst.depth, inst.width) == (8, 4)
    assert inst.addr == [f"store.raddr[{k}]" for k in range(3)]
    assert design.clock == "clk" and len(design.state_bits) == 40
    master = macrogen.make(macrogen.Spec(inst.kind, inst.depth, inst.width))
    chip, phy = assembly.build(design, {inst.path: master}, PDK, base=74)
    assert chip.memories["mode"] == "1R1W"
    assert len(phy.graph["state"]) == 40
    actual = dict.fromkeys(phy.graph["state"], 0)
    memory = [0] * 8
    phase = 0
    for edge in range(48):
        reset = edge in (16, 33)
        wr = phase & 7
        rd = wr ^ 7
        assert wr != rd
        light = 0 if reset else memory[rd]
        if not reset:
            memory[wr] = phase ^ 11
        phase = 0 if reset else (phase + 1) % 16
        actual = phy.values({"reset": reset}, actual)["next"]
        expected = {
            f"store.mem[{i}][{k}]": word >> k & 1
            for i, word in enumerate(memory)
            for k in range(4)
        }
        expected.update(bits(phase, bus("phase", 4)))
        expected.update(bits(light, bus("led", 4)))
        assert actual == expected
        outputs = phy.values({"reset": reset}, actual)["outputs"]
        assert outputs == bits(light, bus("led", 4))


@YOSYS
def test_parameterized_behavioral_model_matches_the_assembled_circuit(tmp_path):
    design = macro_rtl.split(DEMO, "scratchpad", [], allow_registers=True)
    m = design.instances[0]
    chip, phy = assembly.build(
        design,
        {m.path: macrogen.make(macrogen.Spec(m.kind, m.depth, m.width))},
        PDK,
        base=74,
    )
    assert not any(v.startswith("redstone_wire") for v in chip.blocks.values())
    model = tmp_path / "models.v"
    model.write_text(dualport.GENERIC, encoding="ascii")
    proof = formal.prove([DEMO, model], design.top, phy.graph, tmp_path / "formal")
    assert proof["status"] == "PROVED", proof.get("reason")
    assert proof["state_bits"] == 40 and proof["checked_bits"] == 44


@YOSYS
def test_mirrored_twins_share_a_master_but_never_a_state_bit(tmp_path):
    rtl = tmp_path / "twin.sv"
    rtl.write_text(
        """
        module twin(input clk, side, write, input [2:0] wr, rd, data, output [2:0] lamps);
            wire [2:0] a, b;
            rededa_sram_1r1w #(.DEPTH(5), .WIDTH(3)) ram0 (
                .clk(clk),.we(write && !side),.waddr(wr),.din(data),.raddr(rd),.dout(a)
            );
            rededa_sram_1r1w #(.DEPTH(5), .WIDTH(3)) ram1 (
                .clk(clk),.we(write && side),.waddr(wr),.din(~data),.raddr(rd),.dout(b)
            );
            assign lamps=side?b:a;
        endmodule
        """,
        encoding="ascii",
    )
    d = macro_rtl.split(rtl, "twin", [], allow_registers=True)
    master = macrogen.make(macrogen.Spec("sram_1r1w", 5, 3))
    chip, phy = assembly.build(d, {"ram0": master, "ram1": master}, PDK, base=74)
    assert {inst["orient"] for inst in chip.instances} == {"R0", "MY"}
    assert len({reg["q"] for reg in chip.registers.values()}) == 30
    assert sum(len(inst["pins"]) for inst in chip.instances) == 28
    model = tmp_path / "model.v"
    model.write_text(dualport.GENERIC, encoding="ascii")
    proof = formal.prove([rtl, model], d.top, phy.graph, tmp_path / "formal")
    assert proof["status"] == "PROVED", proof.get("reason")
    assert proof["state_bits"] == 30 and proof["checked_bits"] == 33


def test_invalid_specifications_cannot_silently_change_the_abi():
    with pytest.raises(ValueError):
        dualport.make(macrogen.Spec("sram", 5, 4))
    for args in (("u;bad", 5, 4), ("u", 1, 4), ("u", 3, 0), ("u", 4.5, 1)):
        with pytest.raises(ValueError):
            dualport.model(*args)
