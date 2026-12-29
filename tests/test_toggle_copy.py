"""Exercise the level-restoring copper return independently of the CPU."""

import json

import pytest

from rededa import clock_preflight, evidence_audit, formal, lvs
from rededa.pnr import near_bank, toggle_copy
from rededa.pnr.clocktree import EAST
from rededa.pnr.die import Geometry
from rededa.verify import levels, preview


def _tile():
    master = near_bank.make_toggle()
    p = Geometry(clock="clk", base=17)
    offset = 8, 0, 1

    def pos(q):
        return lvs.shift(q, offset)

    for point, block in master.blocks.items():
        p.put(pos(point), block)
    for name, socket in master.inputs.items():
        pin = lvs.shift(pos(socket), lvs.SIDE["north"])
        p.put(pin, "lever[face=wall,facing=north]")
        p.inputs[name] = pin
    p.registers["q"] = {
        k: pos(v) if isinstance(v, tuple) else v for k, v in master.registers["q"].items()
    }
    tap = toggle_copy.attach(p, pos(master.outputs["dout"]), 17)
    assert tap == (12, 17, 11)
    p.diode((13, 17, 11), EAST)
    p.outputs["dout"] = (14, 17, 11)
    p.put(p.outputs["dout"], lvs.LAMP)
    layout = dict(p.layout("memory_boundary"), near_banks={"toggle": {"offset": offset}})
    return master, json.loads(json.dumps(layout))


def test_auxiliary_load_is_the_only_socket_crossing_and_has_no_state(tmp_path):
    master, layout = _tile()
    e = lvs.Extractor(layout)
    phy = e.extract()
    assert list(phy.graph["state"]) == ["q"] and phy.stats["clocked_bits"] == 1
    link = phy.graph["toggle_copies"]["q"]
    assert link["height"] == 26
    assert phy.graph["nodes"][phy.ids[link["receiver"]]][0] == "BUF"
    assert e.arr[link["relay"]] - e.arr[link["primary"]] == 3 + link["height"] + 2
    clock_preflight._bindings(layout, e, json.loads(json.dumps(phy.stats)))
    report = near_bank.prove(master, tmp_path / "tile", extractor=e, offset=(8, 0, 1))
    assert report["binding"]["loads"]["dout"] == [link["source"]]
    assert near_bank.replay(tmp_path / "tile", extractor=e) == report
    # Prove the actual lower tap independently, including the whole shaft.
    source = tmp_path / "tile" / "boundary.sv"
    proof = formal.prove(
        source, "memory_boundary", phy.graph, tmp_path / "whole", proof_engine="redproof-native"
    )
    assert proof["status"] == "PROVED" and proof["checked_bits"] == 2
    formal.replay_redproof(tmp_path / "whole", phy.graph, proof, [source])


@pytest.mark.parametrize("initial", [0, 1])
def test_only_lit_transitions_reach_the_receiver_and_the_next_deck(initial):
    _, layout = _tile()
    e = lvs.Extractor(layout)
    e.extract()
    link = e.toggle_copies["q"]
    state = {"q": initial}
    values = levels.settled(e, {}, state)
    levels.passive_levels(e, values)
    for key in ("primary", "primary_read", "source", "receiver", "reader", "relay"):
        assert values[link[key]] == initial
    endpoints = [link[k] for k in ("primary", "source", "receiver", "reader", "relay")]
    trace = preview.preview(layout, inputs={"toggle": 1}, state=state, steps=2, probes=endpoints)
    assert not trace["warning_counts"] and not trace["pending"]
    first = trace["hold_gt"] + 12

    def changes(p):
        key = ",".join(map(str, p))
        frames = trace["samples"]
        return [
            (b["gt"], b["signals"][key] // 15)
            for a, b in zip(frames, frames[1:])
            if a["signals"][key] != b["signals"][key]
        ]

    for point, offset in zip(endpoints, (0, 6, 58, 60, 62), strict=True):
        assert changes(point) == [
            (first + offset, 1 - initial),
            (first + 2 * trace["hold_gt"] + offset, initial),
        ]
    assert trace["final_outputs"] == {"dout": initial}
    quiet = preview.preview(layout, inputs={"toggle": 0}, state=state, steps=2, probes=endpoints)
    assert not quiet["warning_counts"] and quiet["final_outputs"] == {"dout": initial}
    assert all(row["signals"]["9,17,11"] == 15 * initial for row in quiet["samples"])


def test_java_probes_observe_the_copy_comparator_and_restored_level():
    _, layout = _tile()
    circuit = evidence_audit.Circuit(layout)
    start = ("00", "0", "0")
    trial = [("10", "0", "0"), ("11", "1", "1"), ("10", "1", "1"), ("11", "0", "0")]
    predicted = circuit.predict(trial, start)
    assert predicted.samples == ["000", "fff", "fff", "000"]
    with pytest.raises(ValueError, match="internal probe"):
        predicted.check_probe(1, "0ff", "bad receiver")
    e = lvs.Extractor(layout)
    stats = json.loads(json.dumps(e.extract().stats))
    ev = layout["events"].pop()
    with pytest.raises(ValueError, match="auxiliary"):
        clock_preflight._bindings(layout, e, stats)
    layout["events"].append(ev)
    layout["cells"].pop()
    with pytest.raises(ValueError, match="copy probe"):
        clock_preflight._bindings(layout, e, stats)


@pytest.mark.parametrize(
    "site, mutation, error",
    [
        ((9, 17, 11), "waxed_copper_bulb[lit=true]", "COPY.INIT"),
        ((9, 28, 11), "observer[facing=down]", "COPY"),
        ((10, 28, 11), "observer[facing=west]", "COPY.FANOUT"),
        ((9, 44, 11), "iron_trapdoor[facing=west]", "COPY.ACTUATOR"),
        ((11, 17, 11), "repeater[facing=west,delay=2]", "COPY.RECEIVER"),
        ((8, 43, 11), "redstone_wall_torch[facing=south]", "GEOM.TORCH"),
    ],
)
def test_receiver_or_launch_mutation_cannot_hide_behind_the_primary_q(site, mutation, error):
    _, layout = _tile()
    blocks = lvs.layout_blocks(layout)
    blocks[site] = mutation
    with pytest.raises(lvs.RuleError, match=error):
        lvs.extract(layout, blocks)


def test_extra_driver_at_middle_inverter_is_rejected():
    _, layout = _tile()
    blocks = lvs.layout_blocks(layout)
    blocks[7, 42, 11] = "repeater[facing=west]"
    blocks[7, 41, 11] = "glass"
    blocks[6, 42, 11] = "yellow_concrete"
    blocks[5, 42, 11] = "lever[face=wall,facing=west]"
    layout["inputs"]["extra"] = [5, 42, 11]
    with pytest.raises(lvs.RuleError, match="COPY.LAUNCH"):
        lvs.extract(layout, blocks)
