import json

import pytest

from rededa import anvil, weave


@pytest.mark.parametrize("preset,expected", [("", True), (" = 1'b0", True), (" = 1'b1", False)])
def test_late_matrix_data_repeater_starts_at_settled_level(tmp_path, preset, expected):
    src = tmp_path / "toggle.sv"
    src.write_text(
        f"module toggle(input clk,output reg q{preset});always @(posedge clk) q<=~q;endmodule"
    )
    project = tmp_path / "built"
    weave.build(
        src,
        out=project,
        physical=dict(mapper="factor", topology="matrix", clock_source="external"),
        return_path="wall",
    )
    layout = json.loads((project / "layout.json").read_bytes())
    x, y, z = layout["registers"]["q"]["d"]
    feeder = next(b[3] for b in layout["blocks"] if b[:3] == [x - 1, y, z])
    _, flags = anvil._parse(feeder)
    assert flags.get("powered", "false") == str(expected).lower()
    late = (project / "place.mcfunction").read_text().split("# @settle")[-1]
    assert f"setblock {x - 1} {y} {z} minecraft:{feeder}" in late
