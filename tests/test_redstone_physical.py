"""Movement safety and timing tests independent of the local Minecraft client."""

from __future__ import annotations
from copy import deepcopy
import itertools
import json
import random
import pytest
from minechip.paths import PROCESS
from rededa import (
    activity_route,
    checkpoint,
    chunk_fit,
    fabric,
    legalize,
    lvs,
    negotiated,
    optimize,
    photo,
    track_split,
    voxel,
    weave,
)


def test_exact_chunk_offsets_match_full_search_including_negative_coordinates():
    rng = random.Random(42)
    for _ in range(10):
        points = {(rng.randrange(-60, 80), rng.randrange(-40, 48)) for j in range(100)}
        costs = {
            (i, j): len({((x + i) // 16, (z + j) // 16) for x, z in points})
            for i, j in itertools.product(range(16), repeat=2)
        }
        r = chunk_fit.search(points)
        assert costs[0, 0] == r["before"]
        assert costs[tuple(r["offset"])] == r["after"] == min(costs.values())
    with pytest.raises(ValueError):
        chunk_fit.search([])


def test_real_board_period_remains_on_frontier_even_with_higher_static_delay():
    a = dict(area=12198, volume=1100000, blocks=36243, active=12001, delay_rt=620, period_gt=1408)
    b = dict(area=13572, volume=1480000, blocks=41174, active=13001, delay_rt=669, period_gt=1376)
    for r in (a, b):
        r["score"] = optimize.score(r, "throughput")
    assert optimize.rank(b, "throughput") < optimize.rank(a, "throughput")
    optimize.pareto([a, b])
    assert a["pareto"] and b["pareto"]
    assert optimize.score(a, "speed") < optimize.score(b, "speed")


class Seed(negotiated.Packed):
    def solve(self, iters, verbose):
        self.coord = dict.fromkeys(self.keys, 0)
        self.coord.update(self.fixed)
        self.spans = {k: self.span(k) for k in self.keys}
        self.place_unused()
        self.collisions = len(legalize.conflicts(self))
        self.length = sum(s.hi - s.lo + 1 for s in self.spans.values())


@pytest.mark.parametrize("ordered", [False, True])
def test_orthogonal_track_split_keeps_inverting_launch_and_ledger(ordered):
    c = fabric.Circuit(inputs={"a": 1, "b": 2}, state={}, clock=None)
    c.gates = {3: fabric.Gate((1, 2)), 4: fabric.Gate((1, 2), True)}
    c.outputs = {"s": 3, "t": 4}
    p = Seed(fabric.plan(c), 4, 4, padding=0, diagnose=True)
    saved = deepcopy(p.coord)
    q = track_split.split(p, ordered=ordered)
    assert p.collisions and saved == p.coord and not q.collisions
    assert q.split_count > 0 and q.split_rounds >= 2
    q.validate()
    grid = checkpoint.encode(q, "factor", "early", 0)
    check = negotiated.Packed(p.plan, *grid["grid"], checkpoint=grid)
    chip = voxel.Chip(check, json.loads(PROCESS.read_bytes()))
    result = lvs.extract(vars(chip), chip.blocks)
    for a, b in itertools.product(range(2), repeat=2):
        assert result.values(dict(a=a, b=b))["outputs"] == dict(s=a & b, t=1 - (a & b))


def test_profile_is_steady_state_and_tracks_real_flip_flops():
    c = fabric.Circuit(inputs={"run": 1}, state={"q": 2}, clock="clk")
    c.gates = {3: fabric.Gate((1, 2), True)}
    c.outputs = {"y": 2}
    c.next = {"q": 3}
    assert activity_route.profile(c, 18) == {1: 0, 2: 18, 3: 18}
    assert activity_route.profile(c, 18, "0") == {1: 0, 2: 1, 3: 0}
    for bad in (None, 0, True, 65537):
        with pytest.raises(ValueError):
            activity_route.profile(c, bad)
    with pytest.raises(ValueError):
        activity_route.profile(c, 4, "10")


def test_camera_samples_changes_once_and_preserves_reference():
    v1 = "1" + "0" * 23
    v2 = "0" * 24
    cfg = photo.clocked_plan(
        {"views": {"outputs": [1] * 5, "console": [2] * 5, "pins": [3] * 5}},
        {"inputs": "00", "expected": [{"out": x} for x in (v2, v1, v1, v2, v2)]},
    )
    assert [v["edge"] for v in cfg["views"]] == [0, 0, 2, 4]
    assert all("inputs" not in v for v in cfg["views"])


def test_registered_pixel_bus_end_to_end_with_clocked_readout(tmp_path):
    source = tmp_path / "console_demo.sv"
    source.write_text(
        """
      module console_demo(input wire clk, reset, prog, input wire [1:0] slot,
                       input wire [3:0] nibble, output reg [23:0] led);
      always @(posedge clk)
        if (reset) led <= 0;
        else if (prog) led <= {led[19:0],nibble};
        else led <= {led[21:0],slot};
      endmodule
    """,
        encoding="ascii",
    )
    from rededa.toolchain import compiler_command

    try:
        compiler_command()
    except OSError:
        pytest.skip("needs a local C++ toolchain")
    opts = dict(lamp_panel="4x6", clock_source="ring", effort="fast", activity_edges=12)
    result = weave.build(
        source,
        frontend="native",
        offline=True,
        physical=opts,
        out=tmp_path / "board",
        auto_inputs="01101011",
        cycles=5,
    )
    c = result["closure"]
    assert c["lamp_panel"]["size"] == [4, 6] and c["pads"]["contacts"] == 34
    assert c["dust"] == 0 and c["status"] == "LAYOUT_PROVED"
    report = result["report"]
    assert report["formal"]["proof_engine"] == "redproof-native"
    activity = report["core"]["activity"]
    assert activity["after"]["weighted_steps"] <= activity["before"]["weighted_steps"]
    assert activity["before"]["switched_steps"] > 0
    assert report["core"]["chunk_fit"]["phases"] == 256
    from rededa.evidence_audit import required_chunks

    commands = (tmp_path / "board" / "place.mcfunction").read_text(encoding="utf8").splitlines()
    assert report["core"]["chunk_fit"]["after"] == len(required_chunks(commands))
    repeat = weave.build(
        source,
        frontend="native",
        offline=True,
        physical=dict(opts, activity_edges=0, floorplan=str(tmp_path / "board" / "route.json")),
        out=tmp_path / "copy",
        auto_inputs="01101011",
        cycles=5,
    )
    assert repeat["closure"]["physical_graph_sha256"] == c["physical_graph_sha256"]
    assert repeat["closure"]["lamp_panel"] == c["lamp_panel"]
