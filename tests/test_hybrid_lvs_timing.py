"""The independent path pass may not accept a forged delay or dropped arc."""

import pytest

from rededa.pnr.clocktree import ring
from rededa.verify import hybrid_timing, lvs
from test_near_bank import _mixed


def _ring():
    board, _, _ = _mixed()
    pad = board.inputs[board.clock]
    for mapping in (board.blocks, board.classes, board.tags):
        del mapping[pad]
    ring(board, 20, 20, -4, 1, 110)
    board.put((20, 21, -4), "redstone_torch")
    board.solid((20, 22, -4), "clock")
    board.put((20, 23, -4), "redstone_torch")
    e = lvs.Extractor(vars(board), board.blocks)
    return e, e.extract()


def test_second_clock_sweep_matches_each_physical_bound():
    e, result = _ring()
    second = hybrid_timing.audit(e, result)
    tree = result.stats["cts"]
    assert second["insertion_rt"] == tree["insertion_rt"] == 29
    assert second["feedback_rt"] == tree["feedback_rt"]
    assert second["delay_rt"] == result.stats["delay_rt"]
    assert second["min_hold_rt"] == min(
        r["hold_rt"] for r in e.reg.values() if r["hold_rt"] is not None
    )
    assert second["min_half_rt"] == tree["min_half_rt"]
    for key in ("shortest_hold", "longest_setup"):
        path = second[key]
        assert path["steps"] and path["arrival_rt"] - path["start_rt"] == sum(
            step[-1] for step in path["steps"]
        )


@pytest.mark.parametrize(
    "fault", ("zero-return", "missing-driver", "early-data", "long-hold", "clock")
)
def test_path_cross_check_fails_closed(fault):
    e, result = _ring()
    pair = next(r for r in e.reg.values() if "master" in r)
    if fault == "zero-return":
        e.delay[pair["q"]] = 0
    elif fault == "missing-driver":
        q = next(p for p in e.order if len(e.inputs_by_device[p]) > 1)
        e.inputs_by_device[q] = e.inputs_by_device[q][1:]
    elif fault == "early-data":
        e.arr[pair["d"]] -= 1
    elif fault == "long-hold":
        r = next(r for r in e.reg.values() if r["hold_rt"] is not None)
        r["hold_rt"] += 1
    else:
        result.stats["cts"]["feedback_rt"] -= 1
    with pytest.raises(lvs.RuleError, match="HYBRID.TIMING"):
        hybrid_timing.audit(e, result)


def _registered_rom():
    """Two real master/slave returns, a staggered input and four editable digits."""
    from types import SimpleNamespace
    from rededa.pnr import hex_program
    from rededa.pnr.clocktree import straight
    from rededa.pnr.die import Geometry
    from rededa.synth import registers

    cell = Geometry(clock="edge", base=50)
    cell.depth, cell.top, cell.pins = 2, 58, {}
    cell.plan.c = SimpleNamespace(state={"left": 1, "right": 2}, outputs={})
    registers.close(cell)
    for z in (0, 4):
        cell.solid((0, 58, z), "input")
        cell.solid((0, 50, z), "register")
        cell.put((1, 58, z), "lever[face=wall,facing=east]")
        cell.inputs[f"x{z}"] = (1, 58, z)
    for x in (-3, -7):
        point = x, 58, 1
        cell.blocks[point] = cell.blocks[point].replace("delay=1", "delay=3")

    def reflect(p):
        return 24 - p[0], p[1], p[2]

    board = Geometry(clock=cell.clock, base=50)
    for p, raw in cell.blocks.items():
        board.put(
            reflect(p),
            raw.replace("facing=east", "facing=tmp")
            .replace("facing=west", "facing=east")
            .replace("facing=tmp", "facing=west"),
        )
    board.registers = {
        name: {k: reflect(p) for k, p in r.items()} for name, r in cell.registers.items()
    }
    board.inputs = {name: reflect(p) for name, p in cell.inputs.items()}
    pins = dict(x=0, y=50, address_z=[0, 6], data_z=[12, 14, 16, 18])
    tile = hex_program.make([0, 15, 8, 2], balanced=True, **pins)
    for x, y, z, raw, *_ in tile["blocks"]:
        board.put((x, y, z), raw)
    for z in (4, 6):
        board.solid((12, 50, z), "input")
    straight(board, (24, 50, 0), (0, 50, 0))
    straight(board, (24, 50, 4), (12, 50, 4))
    straight(board, (12, 50, 4), (12, 50, 6))
    straight(board, (12, 50, 6), (0, 50, 6))
    board.blocks[1, 50, 6] = board.blocks[1, 50, 6].replace("delay=1", "delay=3")
    for i, (x, y, z) in enumerate(tile["outputs"]):
        p = x - 1, y, z
        board.diode(p, (-1, 0), "support_io")
        board.outputs[f"out{i}"] = p
    layout = board.layout("registered_table")
    layout.update(
        distributed_io=True,
        program_rom=dict(
            **pins,
            hex=tile["hex"],
            size=tile["size"],
            direct=True,
            address_q=list(cell.plan.c.state),
            address_probes=[(1, 50, 0), (1, 50, 6)],
        ),
    )
    return layout


def test_address_phase_is_derived_at_final_signoff_only(tmp_path):
    from rededa.verify import hybrid_rom

    layout = _registered_rom()
    original = lvs.extract(layout)
    proof = hybrid_rom.certify(layout, tmp_path / "good")
    assert proof == hybrid_rom.certify(layout, tmp_path / "good", replay=True)
    phase = proof["address_phase"]
    assert phase["offsets_rt"] == [0, 3]
    assert phase["first_rt"][1] - phase["first_rt"][0] == 3
    assert phase["selectors"] == 4
    # Removing exactly one RT retains every Boolean endpoint. Initial LVS
    # must still succeed so that the placement phase optimizer can run.
    for site in ((1, 50, 6), (-2, 54, 11)):
        broken = lvs.layout_blocks(layout)
        broken[site] = broken[site].replace("delay=3", "delay=2")
        other = lvs.extract(layout, broken)
        assert other.graph["nodes"] == original.graph["nodes"]
        with pytest.raises(lvs.RuleError, match="HYBRID.TIMING"):
            hybrid_rom.certify(layout, tmp_path / "bad", blocks=broken)
        with pytest.raises(lvs.RuleError, match="HYBRID.TIMING"):
            hybrid_rom.certify(layout, tmp_path / "good", blocks=broken, replay=True)


def test_address_phase_planner_repairs_a_physical_endpoint_once(tmp_path):
    from types import SimpleNamespace
    from rededa.pnr import hex_phase
    from rededa.verify import hybrid_rom

    layout = _registered_rom()
    expected = lvs.layout_blocks(layout)
    blocks = expected.copy()
    pos = 1, 50, 6
    blocks[pos] = blocks[pos].replace("delay=3", "delay=1")
    board = SimpleNamespace(**dict(layout, blocks=blocks))
    changed = hex_phase.apply(board)
    assert changed["changed_repeaters"] == 1 and changed["extra_devices"] == 0
    assert changed["after_rt"][1] - changed["after_rt"][0] == 3
    assert board.blocks == expected
    assert hex_phase.apply(board)["changed_repeaters"] == 0
    assert hybrid_rom.certify(layout, tmp_path, blocks=board.blocks)["address_phase"]["selectors"] == 4
