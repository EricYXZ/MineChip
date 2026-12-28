"""The SRAM macro contract covers asynchronous reads and edge-only writes."""

import csv
import itertools
import json
import shutil

import pytest

from examples.memory.sram import qualify
from rededa import memrtl
from rededa.rtl import read_design


@pytest.mark.parametrize(
    "depth,width",
    [(1, 1), (0, 8), (-8, 2), (8, 0), (4, -2), (True, 1), (4, True), (4.0, 2)],
)
def test_reject_bad_dimensions(depth, width):
    for make in (memrtl.source, memrtl.patterns, memrtl.readback, memrtl.state_names):
        with pytest.raises(ValueError):
            make(depth, width)


@pytest.mark.parametrize("name", ["", "3test", "q);endmodule", "a.b", "bad name", None])
def test_reject_bad_module_name(name):
    with pytest.raises(ValueError, match="identifier"):
        memrtl.source(4, 4, name)


def test_reject_unknown_profile():
    with pytest.raises(ValueError, match="profile"):
        memrtl.patterns(4, 4, profile="unknown")


@pytest.mark.parametrize("depth,width", [(2, 1), (2, 5), (4, 1), *qualify.SIZES])
def test_native_port_order_and_sizing(tmp_path, depth, width):
    source = tmp_path / "sram.sv"
    source.write_text(memrtl.source(depth, width))
    g = read_design(source, "sram")
    pins = memrtl.write_workload(tmp_path, depth, width, profile="smoke")
    assert g.clock == "clk"
    assert [*g.inputs, g.clock] == pins["input_order"]
    assert list(g.outputs) == pins["output_order"]
    assert list(g.state_bits) == list(g.next_bits) == pins["state_order"]
    assert len(g.state_bits) == depth * width
    assert len(g.inputs) == 1 + width + (depth.bit_length() - 1)
    assert list(g.state_bits)[-1] == (
        f"mem[{depth - 1}][{width - 1}]" if width > 1 else f"mem[{depth - 1}]"
    )
    assert not g.dead_state and not g.unused_inputs


def test_exhaustive_two_words(tmp_path):
    # Directly evaluate all Q and all input combinations, including addresses
    # whose stored data already match the write bus.
    path = tmp_path / "mem.sv"
    path.write_text(memrtl.source(2, 2))
    g = read_design(path, "sram")
    for old, we, address, data in itertools.product(
        range(16), range(2), range(2), range(4)
    ):
        values = {1: True}
        for pins, value in [
            (g.state_bits, old),
            (g.inputs, we | (address << 1) | (data << 2)),
        ]:
            for bit, node in enumerate(pins.values()):
                values[node] = bool(value >> bit & 1)

        def read(net, values=values):
            return values[abs(net)] ^ (net < 0)

        for node, (kind, args) in g.nodes.items():
            if node not in values:
                assert kind in {"OR", "XOR"}
                values[node] = (
                    any(map(read, args))
                    if kind == "OR"
                    else read(args[0]) ^ read(args[1])
                )

        def integer(pins):
            return sum(read(net) << bit for bit, net in enumerate(pins.values()))

        shift = address * 2
        assert integer(g.outputs) == ((old >> shift) & 3)
        updated = (old & ~(3 << shift)) | (data << shift)
        assert integer(g.next_bits) == (updated if we else old)


@pytest.mark.parametrize(
    "depth,width", [(2, 1), (4, 4), (8, 8), (16, 8), (32, 8), (64, 16)]
)
@pytest.mark.parametrize(
    "profile,retain", list(itertools.product(("smoke", "full"), (False, True)))
)
def test_switch_sequence_and_retention(tmp_path, depth, width, profile, retain):
    aw = depth.bit_length() - 1
    options = {"profile": profile, "retain": retain}
    details = memrtl.write_workload(tmp_path, depth, width, **options)
    drives = memrtl.patterns(depth, width, **options)
    assert json.loads((tmp_path / "memory.json").read_text()) == details
    assert drives[0] == drives[-1] == "0" * (aw + width + 2)
    assert (
        len(drives)
        == details["vectors"]
        == ((22 * depth + 8 * width) if profile == "full" else (4 * depth + 9))
    )
    with (tmp_path / "workload.csv").open(newline="") as f:
        table = list(csv.DictReader(f))
    bank = 0
    previous = 0
    addressed = set()
    high_addresses = set()
    inhibit = set()
    walking = []
    mask = (1 << width) - 1
    for i, (drive, row) in enumerate(zip(drives, table, strict=True)):
        assert drive == row["drive"]
        word = int(drive[::-1], 2)
        we = word & 1
        address = (word >> 1) & (depth - 1)
        din = (word >> (1 + aw)) & mask
        clk = word >> (1 + aw + width)
        shift = address * width
        rising = clk and not previous
        if rising:
            assert drives[i - 1][:-1] == drive[:-1]
            if we:
                bank = (bank & ~(mask << shift)) | (din << shift)
                addressed.add(address)
                if row["phase"] == "walking_one_edge":
                    walking.append(din)
            else:
                inhibit.add(address)
        elif clk:
            assert we and previous
            high_addresses.add(address)
        assert int(row["rising"]) == rising
        assert int(row["expected"][::-1], 2) == ((bank >> shift) & mask)
        assert int(row["expected_q"][::-1], 2) == bank
        previous = clk
    assert addressed == set(range(depth))
    if profile == "full":
        assert high_addresses == inhibit == addressed
        assert walking == [1 << i for i in range(width)]
        assert details["edges"] == 5 * depth + 2 * width
        assert details["writes"] == 4 * depth + 2 * width
    else:
        assert details["edges"] == details["writes"] == depth + 2
    assert bool(bank) == retain
    assert int(details["final_q"][::-1], 2) == bank
    if retain and width >= aw:
        assert len(set(details["retained_words"])) == depth
    with (tmp_path / "readback.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == depth
    for i, (row, (drive, dout)) in enumerate(
        zip(rows, memrtl.readback(depth, width, retain=retain), strict=True)
    ):
        assert row["drive"] == drive and row["expected"] == dout
        assert int(drive[::-1], 2) == i << 1
        assert row["expected_q"] == details["final_q"]
        assert int(dout[::-1], 2) == (bank >> (i * width)) & mask


@pytest.mark.skipif(
    any(shutil.which(exe) is None for exe in ("yosys", "iverilog", "vvp")),
    reason="requires Yosys and Icarus Verilog",
)
@pytest.mark.parametrize("depth,width", qualify.SIZES)
def test_formal_and_independent_icarus(tmp_path, depth, width):
    pytest.importorskip("z3")
    result = qualify.run(tmp_path, depth, width)
    assert result["formal"] == "PROVED"
    assert result["compared_bits"] == (depth + 1) * width
    assert (
        result["icarus_replayed"]
        == result["yosys_replayed"]
        == result["vectors"] + depth
    )
    if (depth, width) == (4, 4):
        assert result["bad_d_pin"] == "COUNTEREXAMPLE"
        cex = json.loads(
            (tmp_path / "sram_4x4" / "defect" / "counterexample.json").read_text()
        )
        assert cex["rtl"]["outputs"] == cex["physical"]["outputs"]
        assert cex["rtl"]["next_state"] != cex["physical"]["next_state"]
