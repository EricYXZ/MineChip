"""External-port tests use physical placements, including corruptions with valid labels."""

import copy
import json
from pathlib import Path

import pytest

from rededa import anvil, lvs, padcheck, rom, sram

ROOT = Path(__file__).resolve().parents[1]


def cell(layout, point):
    return next(row for row in layout["blocks"] if tuple(row[:3]) == tuple(point))


def pad(layout, kind):
    return next(p for p in layout["pads"] if p["kind"] == kind)


def array(depth, width):
    p = sram.make(depth, width)
    return {
        "inputs": p.inputs,
        "outputs": p.outputs,
        "registers": p.registers,
        "sram": p.sram,
        "clock": p.clock,
        "pads": p.pads,
        "blocks": [[*q, b] for q, b in p.blocks.items()],
    }


@pytest.mark.parametrize(
    "name,width,count", [("hex_font16.mem", 8, 12), ("display64.hex", 32, 38)]
)
def test_rom_pin_banks_from_blocks(name, width, count):
    layout = rom.make(rom.read_mem(ROOT / "examples/memory/rom" / name, width), width)
    # Even plausible-looking metadata must have no influence on the final check.
    for row in layout["blocks"]:
        row[4:] = ["IN.forced", "pad_out"]
    before = copy.deepcopy(layout)
    result = lvs.extract(layout)
    report = padcheck.verify(layout, result)
    assert layout == before
    assert report["status"] == "PASS" and report["contacts"] == count
    assert not report["nc"] and report["outputs"] == width
    assert all(
        p["reaches"] == ["output"] and len(p["loads"]) == 2
        for p in report["pins"]
        if p["kind"] == "input"
    )
    assert all(
        p["connection"] == "driven" and len(p["drivers"]) == 1
        for p in report["pins"]
        if p["kind"] == "output"
    )


@pytest.mark.parametrize("depth,width", [(4, 4), (8, 8), (16, 8), (32, 8)])
def test_sram_clock_and_separate_data_pins(depth, width):
    layout = array(depth, width)
    report = padcheck.verify(layout)
    assert report["contacts"] == 2 + depth.bit_length() - 1 + 2 * width
    assert report["clocks"] == 1 and report["run"] == 0 and not report["nc"]
    pins = {p["name"]: p for p in report["pins"]}
    assert pins["clk"]["connection"] == "control" and len(pins["clk"]["loads"]) == 2
    assert pins["we"]["reaches"] == ["next"]
    assert pins["din[0]"]["reaches"] == ["next"]
    assert pins["addr[0]"]["reaches"] == ["output", "next"]
    assert all(
        pins[f"dout[{i}]"]["socket"] == pins[f"dout[{i}]"]["contact"]
        for i in range(width)
    )


def test_unconnected_input_is_not_a_package_failure():
    all_zero = rom.make([0] * 8, 3)
    report = padcheck.verify(all_zero)
    assert report["status"] == "PASS" and report["connected_inputs"] == 0
    assert report["nc"] == [f"addr[{i}]" for i in range(3)]
    partly_used = rom.make([0, 1] * 4, 1)
    report = padcheck.verify(partly_used)
    assert report["connected_inputs"] == 1 and report["nc"] == ["addr[1]", "addr[2]"]


def test_native_block_map_and_serialized_layout_agree():
    chip = sram.make(4, 4)
    raw = vars(chip)
    result = lvs.extract(raw, chip.blocks)
    assert (
        padcheck.verify(raw, result)
        == padcheck.verify(raw)
        == padcheck.verify(array(4, 4))
    )


def test_no_pads_is_legacy_but_declared_incomplete_list_fails():
    assert padcheck.verify({})["status"] == "SKIP"
    layout = rom.make([0, 1], 1)
    layout["pads"] = []
    with pytest.raises(lvs.RuleError, match="PAD.MISSING"):
        padcheck.verify(layout)


@pytest.mark.parametrize(
    "damage,code",
    [
        ("move_switch", "LEVER"),
        ("move_lamp", "LAMP"),
        ("spin_switch", "MOUNT"),
        ("floor", "MOUNT"),
        ("input_glass", "SOCKET"),
        ("output_glass", "SOCKET"),
        ("unsupported_socket", "SOCKET"),
        ("remove_driver", "DRIVER"),
        ("spin_driver", "DRIVER"),
        ("short_driver", "DRIVER"),
        ("short_switch", "DRIVER"),
        ("missing", "MISSING"),
        ("duplicate", "ALIAS"),
        ("relabel", "BIND"),
        ("bad_norm", "FACE"),
        ("blocked", "BLOCKED"),
        ("inset", "EXTERIOR"),
        ("bad_xyz", "POSITION"),
        ("port_alias", "ALIAS"),
        ("bad_declaration", "MAP"),
        ("graph_swap", "GRAPH"),
        ("missing_first_stage", "LOAD"),
    ],
)
def test_reject_damaged_package_even_with_stale_extraction(damage, code):
    layout = rom.make([0, 1, 2, 3], 2)
    result = lvs.extract(layout)
    inlet = pad(layout, "input")
    outlet = pad(layout, "output")
    contact = inlet["contact"]
    block = cell(layout, contact)
    socket = cell(layout, inlet["socket"])
    output = cell(layout, outlet["contact"])
    driver = cell(layout, result.deps[tuple(outlet["contact"])][0])
    if damage == "move_switch":
        block[1] += 10
    elif damage == "move_lamp":
        output[1] += 10
    elif damage == "spin_switch":
        block[3] = "lever[face=wall,facing=east]"
    elif damage == "floor":
        block[3] = "lever[face=floor,facing=west]"
    elif damage == "input_glass":
        socket[3] = "glass"
    elif damage == "output_glass":
        cell(layout, outlet["socket"])[3] = "yellow_stained_glass"
    elif damage == "unsupported_socket":
        outlet["socket"] = list(inlet["socket"])
    elif damage == "remove_driver":
        layout["blocks"].remove(driver)
    elif damage == "spin_driver":
        driver[3] = "repeater[facing=east]"
    elif damage == "short_driver":
        x, y, z = outlet["contact"]
        layout["blocks"].extend(
            [[x, y - 1, z, "redstone_torch"], [x, y - 2, z, "lime_concrete"]]
        )
    elif damage == "short_switch":
        x, y, z = inlet["socket"]
        layout["blocks"].extend(
            [[x, y - 1, z, "redstone_torch"], [x, y - 2, z, "lime_concrete"]]
        )
    elif damage == "missing":
        layout["pads"].remove(outlet)
    elif damage == "duplicate":
        layout["pads"].append(inlet)
    elif damage == "relabel":
        inlet["name"] = "another_port"
    elif damage == "bad_norm":
        inlet["facing"] = "up"
    elif damage == "blocked":
        x, y, z = contact
        layout["blocks"].append([x - 1, y, z, "glass"])
    elif damage == "inset":
        x, y, z = contact
        layout["blocks"].append([x - 2, y, z, "glass"])
    elif damage == "bad_xyz":
        inlet["contact"] = [1, 2, 3.0]
    elif damage == "port_alias":
        layout["outputs"][outlet["name"]] = contact
    elif damage == "bad_declaration":
        del inlet["facing"]
    elif damage == "graph_swap":
        result.graph["inputs"][inlet["name"]] = result.graph["inputs"]["addr[1]"]
    elif damage == "missing_first_stage":
        for p, deps in result.deps.items():
            if tuple(contact) in deps:
                layout["blocks"].remove(cell(layout, p))
    else:
        raise AssertionError(damage)
    with pytest.raises(lvs.RuleError, match="PAD." + code):
        padcheck.verify(layout, result)


def test_output_direct_socket_rejects_an_unpowered_lamp():
    layout = array(4, 4)
    result = lvs.extract(layout)
    p = pad(layout, "output")
    loc = result.deps[tuple(p["contact"])][0]
    cell(layout, loc)[3] = "glass"
    with pytest.raises(lvs.RuleError, match="PAD.DRIVER"):
        padcheck.verify(layout, result)


@pytest.mark.parametrize(
    "name,contacts",
    [("bcd_counter", 7), ("shift_lights", 11), ("hex_font16", 12), ("display64", 38)],
)
def test_optional_real_release_zip(name, contacts):
    folder = ROOT / "build" / "v2" / name
    archive = folder / f"{name}.zip"
    if not archive.is_file() or not (folder / "layout.json").is_file():
        pytest.skip("optional real Java release artifact is not present")
    layout = json.loads((folder / "layout.json").read_text(encoding="utf8"))
    actual = anvil.read_blocks(
        archive, tuple(layout["low"]), tuple(layout["high"]), margin=0
    )
    graph = lvs.extract(layout, actual)
    # Replace every design block by what the Anvil region actually stores.
    report = padcheck.verify(
        {**layout, "blocks": [[*q, b] for q, b in actual.items()]}, graph
    )
    assert (
        report["status"] == "PASS"
        and report["contacts"] == contacts
        and not report["nc"]
    )
    if name in {"bcd_counter", "shift_lights"}:
        assert report["clocks"] == report["run"] == 1
        assert {p["kind"] for p in report["pins"] if p["connection"] == "control"} == {
            "clock",
            "run",
        }
