"""Cross-check the programmable, two-piece SERV display workload."""

import json
import shutil

import pytest

from examples.falling import generate as falling

ICARUS = pytest.mark.skipif(
    not all(shutil.which(program) for program in ("iverilog", "vvp")),
    reason="requires Icarus RTL simulator",
)


def test_source_program_and_pixel_order():
    files = falling.sources()
    assert len(files) == 18
    assert files[-1].name == "serv_falling.sv"
    assert all(p.parent.name == "rtl" for p in files[:-1])
    code = falling.firmware(*falling.DEFAULT)
    assert len(code) == 22
    assert [code[i][0] for i in (0, 1, 2, 9, 10, 11, 20, 21)] == [
        0x03100093,
        0x10102023,
        0x00409093,
        0x10102423,
        0x0C400093,
        0x10102223,
        0x10002623,
        0xFADFF06F,
    ]
    alt = falling.firmware(*falling.PATCHED)
    changed = [i for i, pair in enumerate(zip(code, alt, strict=True)) if pair[0] != pair[1]]
    assert changed == [0, 10]
    assert falling.rows(0x800001) == ["#...", "....", "....", "....", "....", "...#"]
    assert falling.program_switches(*falling.PATCHED) == [0x83, 0xC7, 0x2B, 0x3F, 0x01]


def test_firmware_shifts_and_conditionally_clears():
    model = falling.reference()
    slow = falling.reference(width=1)
    assert [w["led"] for w in slow["writes"]] == [w["led"] for w in model["writes"]]
    assert len(slow["switches"]) == 1469
    assert [w["edge"] + 1 for w in model["writes"]] == [
        22,
        59,
        96,
        133,
        170,
        199,
        236,
        273,
        310,
        347,
        366,
        413,
    ]
    assert [w["led"] for w in model["writes"]] == [
        0x31,
        0x310,
        0x3100,
        0x31000,
        0x310000,
        0x3100C4,
        0x310C40,
        0x31C400,
        0x3D4000,
        0xF50000,
        0x500000,
        0x31,
    ]
    assert [w["edge"] + 1 for w in model["writes"] if w["cleared"]] == [366]
    assert [f["pc"] for f in model["fetches"]] == [*range(0, 88, 4), 0, 4]
    no_line = falling.reference(patches=(0x11, 0x22))
    assert not any(w["cleared"] for w in no_line["writes"])
    assert no_line["writes"][10]["led"] == no_line["writes"][9]["led"] == 0x330000


@pytest.mark.parametrize(
    "width,patches,stores", [(0, None, 12), (4, (-1, 0), 12), (4, (0, 256), 12), (1, None, 0)]
)
def test_rejects_impossible_stimulus(width, patches, stores):
    with pytest.raises(ValueError):
        falling.reference(width, patches, stores)


@ICARUS
@pytest.mark.parametrize("patches", [None, falling.PATCHED, (0x11, 0x22)])
def test_serv_real_bus_and_display(tmp_path, patches):
    report = falling.generate(tmp_path, patches=patches)
    trace = json.loads((tmp_path / "edges.json").read_text())
    assert report["frontend_crosscheck"] == report["firmware_crosscheck"] == "PASS"
    assert report["metrics"]["output_bits"] == 24
    assert report["metrics"]["input_bits"] == 8
    assert len(trace) == report["rising_edges"] == (417 if patches else 413)
    assert len(report["q_order"]) == report["metrics"]["state_bits"]
    assert all(len(row["q_after"]) == len(report["q_order"]) for row in trace)
    assert report["writes"][10]["cleared"] == (patches != (0x11, 0x22))
    assert report["writes"][0]["led"] == report["writes"][-1]["led"]
    assert report["writes"][0]["led"] == (patches or falling.DEFAULT)[0]
    assert report["fetches"][10]["word"] == f"{(patches or falling.DEFAULT)[1] << 20 | 0x93:08x}"


@ICARUS
def test_rejects_fault_at_recorded_pin_or_bus(tmp_path):
    falling.generate(tmp_path, stores=1)
    log = (tmp_path / "simulation.log").read_text()
    model = falling.reference(stores=1)
    g = falling.read_design(falling.sources(), falling.TOP)
    for original, changed, reason in (
        ("FETCH 1 00000000 03100093", "FETCH 1 00000004 03100093", "wrong transaction"),
        ("RF 3 01 1", "RF 3 01 0", "wrong transaction"),
        ("STORE 21 00000100", "STORE 21 00000104", "wrong transaction"),
        ("EDGE 0 00000000", "EDGE 0 10000000", "program pins differ"),
        ("DONE 22", "", "incomplete simulation"),
    ):
        assert original in log
        with pytest.raises(ValueError, match=reason):
            falling.replay(log.replace(original, changed, 1), g, model)
