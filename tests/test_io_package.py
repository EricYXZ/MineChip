"""Small, routed dual-switch boards for the independent post-route wrapper."""

from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from rededa import lvs
from rededa.pnr import io_package
from rededa.pnr.clocktree import pad, SOUTH
from rededa.pnr.die import Geometry
from rededa.verify import hybrid_package


def _fixture(*, cover=True, geometry=False, lanes=((3, 0), (11, 14))):
    m = Geometry()
    for i, (x, u) in enumerate(lanes):
        name = "source" + str(i)
        p = m.inputs[name] = (x, 64, 0)
        m.put(p, "lever[face=wall,facing=north]")
        m.solid((x, 64, 1), "input")
        pad(m, name, "input", p, (x, 64, 1), "north")
        m.diode((x, 64, 2), SOUTH)
        m.solid((x, 64, 3), "input")
        m.solid((u, 64, 3), "input")
        m.route((x, 64, 3), (u, 64, 3))
        m.up((u, 64, 3), 8)
        m.diode((u, 72, 4), SOUTH)
        out = "result" + str(i)
        lamp = m.outputs[out] = (u, 72, 5)
        m.put(lamp, lvs.LAMP)
        pad(m, out, "output", lamp, lamp, "south")
    # A pre-existing, electrically inert cover reserves the upper clearance.
    if cover:
        m.put((7, 73, 3), "gray_stained_glass")
    if geometry:
        m.stages = [{"stage": 0, "y": 64, "axis": "X", "nets": []}]
        m.refresh()
        return m
    return json.loads(json.dumps(m.layout("fixture")))


def test_real_command_walls_contact_identity_and_roundtrip():
    bare = _fixture()
    original = deepcopy(bare)
    board = io_package.package(bare)
    assert original == bare == io_package.restore(json.loads(json.dumps(board)))
    info = board["io_package"]
    assert {p["contact"][1] for p in board["pads"]} == {72}
    assert info["bare"]["loaded_chunks"] == info["finished"]["loaded_chunks"] == 1
    assert info["bare"]["size"] == info["finished"]["size"] == bare["size"]
    assert info["functional_blocks"] + info["frame_blocks"] == len(board["blocks"])
    assert info["frame_blocks"] == len(info["frame"]) > 0
    assert len(info["links"]) == 2
    audit = hybrid_package.audit(bare, board)
    assert audit["status"] == "PASS" and audit["contacts"] == 4
    assert audit["packaged_delay_rt"] == audit["bare_delay_rt"] + 2
    with pytest.raises(ValueError, match="unpackaged"):
        io_package.package(board)


def test_renaming_and_contact_order_cannot_change_material():
    first = _fixture()
    other = deepcopy(first)
    rename = {p["name"]: f"k_{33 - i}" for i, p in enumerate(other["pads"])}
    for item in other["pads"]:
        item["name"] = rename[item["name"]]
    other["pads"].reverse()
    for role in ("inputs", "outputs"):
        other[role] = {rename[k]: v for k, v in reversed(other[role].items())}
    a, b = map(io_package.package, (first, other))
    assert a["blocks"] == b["blocks"]
    assert a["io_package"]["frame"] == b["io_package"]["frame"]


def test_original_contact_and_functional_support_tampering_fail_closed():
    bare = _fixture()
    board = io_package.package(bare)
    bad = deepcopy(board)
    bad["io_package"]["undo"]["removed"][0][1][3] = "glass"
    with pytest.raises(ValueError, match="hash mismatch"):
        io_package.restore(bad)
    bad = deepcopy(board)
    frame = bad["io_package"]["frame"][0]
    next(row for row in bad["blocks"] if row[:3] == frame)[3] = "redstone_block"
    with pytest.raises(ValueError):
        hybrid_package.audit(bare, bad)
    with pytest.raises(ValueError, match="extents"):
        io_package.package(dict(bare, low=[0, 0, 0]))


def test_open_mask_air_and_full_vertical_access_are_reserved():
    info = dict(address_z=[0], data_z=[4, 6, 8], x=18, y=56)
    sites = io_package._mask({"program_rom": info})
    assert sites == {(x, 61, z) for x in (14, 16) for z in (4, 6, 8)}
    guard = io_package._Access(sites)
    assert (16, 61, 5) in guard and (16, 300, 4) in guard and (16, 59, 4) not in guard


def test_same_y_driver_avoids_extra_wall_head_clearance():
    bare = _fixture(cover=False)
    board = io_package.package(bare)
    assert "bare_bounds" not in board["io_package"]
    assert board["size"] == bare["size"]
    assert all(link["feed"] == "direct" for link in board["io_package"]["links"])
    assert hybrid_package.audit(bare, board)["status"] == "PASS"


def test_close_control_pair_at_an_unloaded_chunk_edge_turns_onto_the_free_face():
    # The old symmetric cross under a raised hinge would need x=15.
    # A straight launch would run into the other shaft four cells away.
    bare = _fixture(cover=False, lanes=((16, 18), (20, 24)))
    board = io_package.package(bare)
    assert board["size"] == bare["size"]
    assert board["io_package"]["finished"]["loaded_chunks"] == 1
    assert all(x >= 16 for x, *_ in board["blocks"])
    assert {p["facing"] for p in board["pads"] if p["kind"] == "input"} == {"west", "north"}
    assert hybrid_package.audit(bare, board)["commands"] == 2


def test_original_underfed_walls_still_replay_and_never_pad_the_frame(monkeypatch):
    from rededa.pnr.io_package_route import Routing

    choices = Routing._launches
    monkeypatch.setattr(Routing, "_launches",
                        lambda *args: (trial for trial in choices(*args) if trial[0] == "below"))
    bare = _fixture(cover=False)
    board = io_package.package(bare)
    meta = board["io_package"]
    assert meta["bare_bounds"] == [bare["low"], bare["high"]]
    assert board["high"][1] == bare["high"][1] + 1
    assert all(point[1] <= bare["high"][1] for point in meta["frame"])
    assert io_package.restore(json.loads(json.dumps(board))) == bare
    assert hybrid_package.audit(bare, board)["status"] == "PASS"


def _signed_pass_through(out, *, display=False):
    """A complete two-lane signed input independent of optimizer candidate choices."""
    from minechip.paths import PROCESS
    from rededa import closure, constraints, formal, optimize, padcheck
    from rededa.export import dump, emission

    out.mkdir()
    source = out / "input.sv"
    source.write_text(
        "module fixture(input source0,source1,output result0,result1);\n"
        "assign result0=source0; assign result1=source1; endmodule\n",
        encoding="ascii",
    )
    geometry = _fixture(geometry=True)
    vectors = [(s, s) for s in ("00", "01", "10", "11")]
    dump(out / "vectors.json", vectors)
    dump(out / "states.json", [""] * len(vectors))
    dump(out / "lab.json", {"maxTicks": 512, "settleTicks": 1024})
    layout = emission.chip_files(geometry, "fixture", out, vectors, 64, display=display)
    layout["idle_outputs"] = dict.fromkeys(layout["outputs"], 0)
    dump(out / "layout.json", layout)
    actual = lvs.extract(layout)
    pins = padcheck.verify(layout, actual)
    dump(out / "pin-map.json", pins)
    dump(out / "physical.json", actual.graph)
    proof = formal.prove([source], "fixture", actual.graph, out / "formal")
    assert proof["status"] == "PROVED"
    recipe = dict(top="fixture", files=[source.name], parameters={}, defines=[], frontend="native",
                  proof_engine="redproof-native", display=display, physical=dict(io="pads"))
    dump(out / "recipe.json", recipe)
    process = json.loads(PROCESS.read_bytes())
    dump(out / "process.json", process)
    request = constraints.prepare(out, "fixture", process, optimize.Options())
    size = layout["size"]
    area = size[0] * size[2]
    core = dict(size=size, area=area, volume=area * size[1], blocks=actual.stats["blocks"],
                stages=0, delay_rt=actual.stats["delay_rt"], topology="grid", mapper="compact")
    report = dict(actual.stats, **{k: core[k] for k in ("size", "area", "volume", "stages")},
                  top="fixture", core=core, clock=None, vias=len(layout["vias"]), registers=0,
                  format="weave/3", objective="balanced", period_gt=64, drc_errors=0, formal=proof,
                  pads={k: v for k, v in pins.items() if k != "pins"}, game=dict(status="NOT_RUN"),
                  vectors=4, coverage="exhaustive", clock_edges=0, return_to_zero=True)
    constraints.finish(out, report, request)
    closure.publish(out, closure.gate(out))


def test_untyped_geometry_keeps_all_inner_material_and_respects_explicit_core():
    from rededa.pnr.die import manifest

    raw = _fixture()
    bounds = manifest(raw)["core"]
    assert tuple(bounds["low"]) == (0, 63, 1)
    assert tuple(bounds["high"]) == (14, 73, 4)
    # An actual inner device on the edge must not be mistaken for a terminal.
    raw["blocks"].append([6, 70, 5, "redstone_lamp", "CORE", "x"])
    assert manifest(raw)["core"]["high"][2] == 5
    declared = dict(low=raw["low"], high=raw["high"])
    assert manifest(dict(raw, core=declared))["core"] == declared


def test_standalone_project_replays_original_and_new_proof_and_rejects_swaps(tmp_path):
    from rededa import closure
    from rededa.synth import package_flow

    src, dest = tmp_path / "source", tmp_path / "package"
    _signed_pass_through(src)
    before = {p.relative_to(src): p.read_bytes() for p in src.rglob("*") if p.is_file()}
    result = package_flow.build(src, dest)
    assert result["closure"]["status"] == "LAYOUT_PROVED"
    assert result["report"]["game"] == {"status": "NOT_RUN"}
    assert result["report"]["formal"]["checked_bits"] == 2
    assert before == {p.relative_to(src): p.read_bytes() for p in src.rglob("*") if p.is_file()}
    assert (dest / "test.txt").read_bytes() != before[Path("test.txt")]
    assert package_flow.verify(dest)["io_package"]["audit"]["commands"] == 2
    with pytest.raises(ValueError, match="overlapping"):
        package_flow.build(src, src / "overlay")
    with pytest.raises(ValueError, match="empty"):
        package_flow.build(src, dest)
    evidence = dest / "bare/formal/redproof.trace"
    evidence.write_bytes(evidence.read_bytes() + b"invalid")
    with pytest.raises(ValueError, match="bare evidence"):
        closure.gate(dest)


@pytest.mark.parametrize("display", [False, True])
def test_automatic_uses_only_its_explicit_child_and_leaves_source_signed(tmp_path, display):
    from rededa import closure
    from rededa.synth import package_flow

    src = tmp_path / "chip"
    _signed_pass_through(src, display=display)
    original = closure.gate(src)
    result = package_flow.automatic(src)
    dest = src / "packaged"
    assert result["directory"] == dest.resolve()
    assert result["status"] == "LAYOUT_PROVED"
    assert (dest / "showcase.json").exists() is display
    assert not (dest / "bare/packaged").exists()
    assert closure.gate(src) == original
    assert package_flow.verify(dest)["io_package"]["audit"]["contacts"] == 4
    assert package_flow.automatic(dest)["status"] == "UNSUPPORTED"
    with pytest.raises(ValueError, match="nested|nest into"):
        package_flow.build(dest / "bare", dest / "bare/packaged")


def test_automatic_rejects_a_redirected_child_before_reading_any_rtl(tmp_path):
    from rededa.synth import package_flow

    src = tmp_path / "chip"
    src.mkdir()
    elsewhere = tmp_path / "existing"
    elsewhere.mkdir()
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(src / "packaged"))
    else:
        (src / "packaged").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError, match="redirected"):
        package_flow.automatic(src)
    assert not list(elsewhere.iterdir())
