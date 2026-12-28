"""The extra RTL simulator must reject ambiguous pins, unknowns and swapped state."""

import csv
import shutil
import subprocess
from pathlib import Path

import pytest

from benchmarks.studio import replay


def test_uses_physical_port_order_and_named_bit_indices():
    assert replay.port_bindings(("a[0]", "c", "a[1]"), "p") == [
        ".a({p[0],p[2]})",
        ".c(p[1])",
    ]
    for names in (("a[1]",), ("a", "a[0]"), ("a", "a"), ("bad.pin",)):
        with pytest.raises(ValueError):
            replay.port_bindings(names, "p")
    with pytest.raises(ValueError, match="probe"):
        replay.bench(replay.Ports("top", ("clk",), ("y",), ("u.mem[0];",), "clk"))


def test_first_mismatch_identifies_physical_port_or_register():
    ports = replay.Ports("my_top", ("clk",), ("y",), ("a[1]", "b"), "clk")
    sample = replay.Reading("0", "0", "11")
    for event, bit in [
        (replay.Reading("0", "1", "11"), "y"),
        (replay.Reading("0", "0", "10"), "b"),
        (replay.Reading("0", "0", "x1"), "a[1]"),
        (replay.Reading("0", "z", "11"), "y"),
    ]:
        with pytest.raises(ValueError) as error:
            replay.match(ports, "ring", [sample, event], [sample, sample])
        assert "my_top ring #2 " + bit in str(error.value)
    with pytest.raises(ValueError):
        replay.match(ports, "cold", [sample], [])
    with pytest.raises(ValueError):
        replay.match(ports, "cold", [sample], [replay.Reading("0", "0", "1")])


def test_clock_is_pulsed_and_reset_only_once_for_both_segments():
    controls = {"en": [1, 3, 2], "reset": [5, 3, 2], "clock": [6, 3, 2]}
    samples = [replay.Reading("100", "1", "0")] * 3
    expected = ["100", "101", "100", "101", "100", "101", "100"]
    assert replay.clock_program(samples, controls, None) == expected
    assert replay.clock_program(samples, controls, controls["reset"]) == [
        "110",
        "111",
        "110",
        *expected,
    ]
    with pytest.raises(ValueError, match="reset"):
        replay.clock_program(samples, controls, [8, 0, 1])
    with pytest.raises(ValueError, match="static"):
        replay.clock_program(
            samples + [replay.Reading("010", "1", "1")], controls, None
        )


@pytest.mark.skipif(
    not shutil.which("iverilog") or not shutil.which("vvp"), reason="requires Icarus"
)
def test_simulate_actual_nontrivial_pin_and_q_order(tmp_path):
    ports = replay.Ports(
        "latch_pair", ("d[0]", "d[1]", "clk"), ("y[1]", "y[0]"), ("q[0]", "q[1]"), "clk"
    )
    (tmp_path / "dut.sv").write_text(
        "module latch_pair(input [1:0] d, input clk, output [1:0] y);\n"
        "reg [1:0] q;\nalways @(posedge clk) q <= d;\nassign y=q;\nendmodule\n"
    )
    (tmp_path / "test.sv").write_text(replay.bench(ports))
    subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-s",
            "minechip_probe",
            "-o",
            "test.vvp",
            "dut.sv",
            "test.sv",
        ],
        cwd=tmp_path,
        check=True,
    )
    words = ["100", "101", "100", "010", "011", "010"]
    results = replay.run(tmp_path, words)
    assert [s.lamps for s in results] == ["00", "01", "01", "01", "10", "10"]
    assert [s.state for s in results] == ["00", "10", "10", "10", "01", "01"]


@pytest.mark.skipif(
    not shutil.which("iverilog") or not shutil.which("vvp"), reason="requires Icarus"
)
def test_corrupted_observed_lamp_is_detected_even_with_matching_expected_column(
    tmp_path,
):
    root = Path(__file__).resolve().parents[1]
    original = root / "build/template-validation/full_adder"
    if not (original / "full_adder.zip").is_file():
        pytest.skip("optional template campaign")
    folder = tmp_path / "full_adder"
    shutil.copytree(original, folder, ignore=shutil.ignore_patterns("*.png"))
    source = (root / "examples/full_adder.sv").read_text(encoding="utf8").encode()
    data = folder / "placed.csv"
    with data.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert replay.replay(folder, source)["samples"] == 2 * len(rows)
    lamps = rows[1]["observed"]
    rows[1]["expected"] = rows[1]["observed"] = str(1 - int(lamps[0])) + lamps[1:]
    with data.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match="full_adder placed #2 sum"):
        replay.replay(folder, source)
    (folder / "formal/rtl/gold.sv").write_bytes(source + b" ")
    with pytest.raises(ValueError, match="compilation unit"):
        replay.replay(folder, source)
