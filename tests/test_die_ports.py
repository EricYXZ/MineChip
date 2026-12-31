"""Registered distributed outputs, checked in the DAG and an Anvil image."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from rededa import anvil, delivery, lvs, padcheck
from rededa.pnr.clocktree import SOUTH, pad
from rededa.pnr.die import Geometry
from rededa.synth import registers
from test_anvil import C, I, S, write_fixture


def _die(*, branch=False, initial=0, inverse=False, z_origin=8):
    """One actual wall DFF with a direct or vertically restored Q contact."""
    p = Geometry(clock="clk", base=66)
    p.depth, p.top, p.pins = 2, 74, {}
    p.plan.c = SimpleNamespace(state={"ff": 1}, outputs={})
    registers.close(p)
    r = p.registers["ff"]
    p.solid((0, 66, 0), "register")
    p.solid((0, 74, 0), "input")
    p.inputs["d"] = (1, 74, 0)
    p.put(p.inputs["d"], "lever[face=wall,facing=east]")
    pad(p, "d", "input", p.inputs["d"], (0, 74, 0), "east")
    pad(p, "clk", "clock", p.inputs["clk"], (-5, 72, -5), "north")
    tap = r["q"]
    if inverse:
        p.put((-8, 67, 0), "redstone_torch")
        tap = r["branch"] = (-8, 68, 0)
        p.solid(tap, "register")
    elif branch:
        tap = r["branch"] = p.up(tap, 4, "register")
    pin = lvs.shift(tap, lvs.SIDE["south"])
    p.diode(pin, SOUTH, "support_io")
    p.outputs["external"] = pin
    pad(p, "external", "output", pin, tap, "south")
    # The port is recessed. Its next block must still be empty.
    p.put((-4, 70, 5), "glass")
    if initial:
        slave = r["slave"]
        p.blocks[slave] = p.blocks[slave][:-1] + ",powered=true]"
        p.blocks[p.events[0]["receiver"]] = "waxed_copper_bulb[lit=true]"

    def place(point):
        return list(lvs.shift(point, (12, 0, z_origin)))

    return dict(
        format="weave/2",
        distributed_io=True,
        clock="clk",
        inputs={k: place(p.inputs[k]) for k in ("d", "clk")},
        outputs={"external": place(pin)},
        registers={"ff": {k: place(v) for k, v in r.items()}},
        pads=[
            dict(entry, contact=place(entry["contact"]), socket=place(entry["socket"]))
            for entry in p.pads
        ],
        events=[
            dict(ev, **{k: place(ev[k]) for k in ("source", "receiver", "destination")})
            for ev in p.events
        ],
        blocks=[[*place(q), raw] for q, raw in p.blocks.items()],
        **(dict(initial_state={"ff": 1}, idle_state={"ff": 1}) if initial else {}),
    )


def _output(layout):
    return next(p for p in layout["pads"] if p["kind"] == "output")


def _cell(layout, point):
    return next(row for row in layout["blocks"] if row[:3] == list(point))


def test_logic_terminal_can_drive_a_bare_die_without_a_state_bit():
    from rededa.pnr.near_emit import die_ports

    p = Geometry()
    p.plan.c.outputs = {"result": 12}
    p.inputs["request"] = (-1, 64, 0)
    p.put((-1, 64, 0), "lever[face=wall,facing=west]")
    p.solid((0, 64, 0), "input")
    pad(p, "request", "input", (-1, 64, 0), (0, 64, 0), "west")
    p.put((0, 65, 0), "redstone_torch")
    p.solid((0, 66, 0), "gate")
    p.pins = {12: (0, 66, 0)}
    die_ports(p)
    layout = dict(p.layout("any_name"), distributed_io=True)
    phy = lvs.extract(layout)
    pin = next(p for p in padcheck.verify(layout, phy)["pins"] if p["kind"] == "output")
    assert pin["tap"] == "logic" and "register" not in pin
    for bit in (0, 1):
        assert phy.values({"request": bit}, {})["outputs"] == {"result": 1 - bit}
    phy.graph["nodes"][phy.graph["outputs"]["result"]][0] = "NOT"
    with pytest.raises(lvs.RuleError, match="PAD.GRAPH"):
        padcheck.verify(layout, phy)


@pytest.mark.parametrize("branch", [False, True])
def test_recessed_repeater_has_one_registered_noninverted_source_and_exact_pin_map(
    tmp_path, branch
):
    layout = _die(branch=branch)
    phy = lvs.extract(layout)
    report = padcheck.verify(layout, phy)
    pin = next(p for p in report["pins"] if p["kind"] == "output")
    assert pin["device"] == "repeater" and pin["delay_rt"] == 1
    assert pin["register"] == "ff" and pin["tap"] == ("branch" if branch else "q")
    assert pin["facing"] == "south" and pin["connection"] == "driven"
    assert pin["contact"][2] < max(row[2] for row in layout["blocks"])
    assert len(pin["drivers"]) == 1
    for value in (0, 1):
        frame = phy.values({"d": 1 - value}, {"ff": value})
        assert frame["outputs"] == {"external": value} and frame["next"] == {"ff": 1 - value}
    summary = padcheck.publish(tmp_path, layout, phy)
    assert summary["distributed_io"] is True and summary["outputs"] == 1
    assert json.loads((tmp_path / "pin-map.json").read_bytes()) == report


@pytest.mark.parametrize(
    "fault, rule",
    [
        ("spin", "FACE"),
        ("delay", "REPEATER"),
        ("lamp", "LAMP"),
        ("locked", "LOCK"),
        ("side", "LOCK"),
        ("obstacle", "BLOCKED"),
        ("short", "DRIVER"),
        ("contact", "FACE"),
        ("missing_map", "MAP"),
        ("input_inset", "EXTERIOR"),
        ("float", "SUPPORT"),
        ("graph", "GRAPH"),
        ("false_owner", "REGISTER"),
        ("display", "DISPLAY"),
        ("mode", "MODE"),
    ],
)
def test_a_stale_physical_result_cannot_mask_a_broken_port(fault, rule):
    layout = _die()
    phy = lvs.extract(layout)
    pin = _output(layout)
    x, y, z = pin["contact"]
    cell = _cell(layout, pin["contact"])
    if fault == "spin":
        cell[3] = "repeater[facing=south]"
    elif fault == "delay":
        cell[3] = "repeater[delay=2,facing=north]"
    elif fault == "lamp":
        cell[3] = "redstone_lamp"
    elif fault == "locked":
        cell[3] = "repeater[facing=north,locked=true]"
    elif fault == "side":
        layout["blocks"].append([x + 1, y, z, "repeater[facing=east]"])
    elif fault == "obstacle":
        layout["blocks"].append([x, y, z + 1, "glass"])
    elif fault == "short":
        layout["blocks"].append([x, y - 1, z - 1, "redstone_torch"])
    elif fault == "contact":
        pin["socket"] = layout["pads"][0]["socket"]
    elif fault == "missing_map":
        del layout["pads"]
    elif fault == "input_inset":
        layout["blocks"].append([14, 70, 7, "glass"])
    elif fault == "float":
        layout["blocks"].remove(_cell(layout, (x, y - 1, z)))
    elif fault == "graph":
        phy.graph["nodes"][phy.graph["outputs"]["external"]][0] = "NOT"
    elif fault == "false_owner":
        layout["registers"]["ff"]["q"] = [11, 72, 8]
    elif fault == "display":
        layout["display"] = {"activated": True}
    elif fault == "mode":
        layout["distributed_io"] = 1
    with pytest.raises(lvs.RuleError, match="PAD." + rule):
        padcheck.verify(layout, phy)


def test_reversed_branch_and_implicit_opt_in_are_rejected():
    with pytest.raises(lvs.RuleError, match="PAD.POLARITY"):
        padcheck.verify(_die(inverse=True))
    layout = _die()
    del layout["distributed_io"]
    with pytest.raises(lvs.RuleError, match="PAD.EXTERIOR"):
        padcheck.verify(layout)


def _save(tmp_path, layout, *, change=None):
    blocks = lvs.layout_blocks(layout)
    signals = delivery._park(layout, blocks)
    if change is not None:
        change(blocks)
    entities = [
        C(x=I(x), y=I(y), z=I(z), id=S("minecraft:comparator"), OutputSignal=I(value))
        for (x, y, z), value in signals.items()
    ]
    write_fixture(tmp_path, blocks, entities=entities)
    return anvil.audit(tmp_path, layout)


@pytest.mark.parametrize("branch", [False, True])
@pytest.mark.parametrize("initial", [0, 1])
def test_anvil_reads_output_power_and_its_driving_q_even_without_idle_outputs(
    tmp_path, branch, initial
):
    layout = _die(branch=branch, initial=initial)
    report = _save(tmp_path, layout)
    assert report["status"] == "PASS", report["differences"]
    assert report["idle"]["outputs"] == {"external": initial}
    assert report["idle"]["registers"] == {"ff": initial}

    def flip(blocks):
        pin = tuple(layout["outputs"]["external"])
        blocks[pin] = blocks[pin].replace(
            "powered=" + str(bool(initial)).lower(), "powered=" + str(not initial).lower()
        )

    assert _save(tmp_path, layout, change=flip)["counts"]["registered_output"] == 1
    layout["idle_outputs"] = {"external": 1 - initial}
    assert _save(tmp_path, layout)["counts"]["idle_output"] == 1


def test_anvil_rejects_stale_branch_level_and_forward_blockage(tmp_path):
    layout = _die(branch=True)

    def stale(blocks):
        blocks[4, 67, 8] = "redstone_torch[lit=false]"

    assert _save(tmp_path, layout, change=stale)["counts"]["output_driver_phase"] == 1

    def obstruction(blocks):
        blocks[4, 70, 10] = "glass"

    report = _save(tmp_path, layout, change=obstruction)
    assert report["counts"]["pad_access"] == report["counts"]["pad_electrical"] == 1


def _paired_escape(layout, blocks, initial):
    """Two real inverters restore Q. Only the inner part is negative."""
    pin = _output(layout)
    root = tuple(pin["socket"])

    def at(k):
        return lvs.shift(root, lvs.SIDE["south"], k)

    for offset in (1, 4):
        blocks[at(offset)] = ("redstone_wall_torch[facing=south,lit="
                              + str(bool(initial) ^ (offset == 1)).lower() + "]")
    for offset in (2, 5, 7):
        blocks[at(offset)] = ("repeater[facing=north,delay=1,locked=false,powered="
                              + str(bool(initial) ^ (offset == 2)).lower() + "]")
        blocks[lvs.shift(at(offset), lvs.DOWN)] = "glass"
    for offset in (3, 6):
        blocks[at(offset)] = "white_concrete"
    contact = list(at(7))
    socket = list(at(6))
    route = dict(mode="route", old_contact=pin["contact"], old_socket=pin["socket"],
                 contact=contact, socket=socket, kind="output", delay_rt=5, delta_rt=4,
                 points=[list(at(k)) for k in (0, 3, 6, 7)])
    layout["io_package"] = dict(routes=[route])
    layout["outputs"][pin["name"]] = contact
    pin.update(contact=contact, socket=socket)
    if pin.get("source") != "logic":
        layout["registers"]["ff"]["branch"] = socket
    layout["blocks"] = [[*p, v] for p, v in blocks.items()]
    return [at(k) for k in (1, 2, 4, 5)]


@pytest.mark.parametrize("initial", [0, 1])
@pytest.mark.parametrize("branch", [False, True])
def test_packaged_escape_preserves_each_intermediate_phase(tmp_path, initial, branch):
    # Keep both the exposed pad and its one-block inspection margin in the fixture chunk.
    layout = _die(branch=branch, initial=initial, z_origin=7)
    blocks = lvs.layout_blocks(layout)
    signals = delivery._park(layout, blocks)
    taps = _paired_escape(layout, blocks, initial)
    entities = [
        C(x=I(x), y=I(y), z=I(z), id=S("minecraft:comparator"), OutputSignal=I(value))
        for (x, y, z), value in signals.items()
    ]
    write_fixture(tmp_path, blocks, entities=entities)
    result = anvil.audit(tmp_path, layout)
    assert result["status"] == "PASS", result["differences"]
    for point in taps:
        raw = blocks[point]
        field = "lit" if raw.startswith("redstone_wall_torch") else "powered"
        current = lvs.parse(raw)[1][field]
        stale = "false" if current == "true" else "true"
        altered = dict(blocks)
        altered[point] = raw.replace(f"{field}={current}", f"{field}={stale}")
        write_fixture(tmp_path, altered, entities=entities)
        failure = anvil.audit(tmp_path, layout)
        assert failure["counts"] == {"output_driver_phase": 1}
        assert failure["differences"][0]["position"] == list(point)


@pytest.mark.parametrize("initial", [0, 1])
def test_packaged_logic_escape_reads_the_source_torch_not_the_last_buffer(initial):
    layout = dict(distributed_io=True, registers={}, outputs={"external": [8, 67, 9]},
                  pads=[dict(kind="output", name="external", facing="south",
                             contact=[8, 67, 9], socket=[8, 67, 8], source="logic")])
    data = {(8, 67, 8): "white_concrete", (8, 66, 8): f"redstone_torch[lit={str(bool(initial)).lower()}]"}
    taps = _paired_escape(layout, data, initial)
    problems = []

    def verify(p, prop, want, reason):
        state = lvs.parse(data[p])[1]
        if state[prop] != str(bool(want)).lower():
            problems.append((p, reason))

    def visit():
        anvil._distributed_ports(layout, data, (8, 65, 8), (8, 67, 15), {}, pytest.fail, verify)

    visit()
    assert not problems
    data[taps[1]] = f"repeater[facing=north,powered={str(bool(initial)).lower()}]"
    visit()
    assert problems == [(taps[1], "output_driver_phase")]
