"""Physical metamorphic tests. Only spelling and the source filename change."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random
import re

import pytest

from minechip import cli
from rededa import lvs, weave
from rededa.frontend.source_set import resolve
from rededa.pnr import die_shape


CASES = (
    """module core(input wire [2:0] left, right, input wire mode, output wire [3:0] result);
        wire [3:0] added = {1'b0,left} + {1'b0,right};
        wire choose = left[2] ^ right[1];
        assign result = (choose == mode) ? added : {1'b0,left ^ right};
    endmodule""",
    """module core(input wire clk, reset, enable, input wire [2:0] left,
                   output wire [2:0] result);
        reg [2:0] word;
        wire [2:0] next_word = word + left;
        always @(posedge clk)
            if (reset) word <= 0;
            else if (enable) word <= next_word;
        assign result = word;
    endmodule""",
    """module leaf(input wire [1:0] data, input wire mode, output wire [1:0] value);
        assign value = mode ? data : ~data;
    endmodule
    module core(input wire [1:0] left, right, input wire enable, output wire [1:0] result);
        wire [1:0] lane;
        leaf inst(.data(left), .mode(enable), .value(lane));
        assign result = lane ^ right;
    endmodule""",
    """module core(input wire clk, enable, input wire [1:0] addr, left,
                   output wire [1:0] result);
        reg [1:0] store [0:3];
        always @(posedge clk) if (enable) store[addr] <= left;
        assign result = store[addr];
    endmodule""",
)


def _rename(source, seed):
    rng = random.Random(seed)
    names = ("core", "leaf", "inst", "left", "right", "mode", "result", "clk",
             "reset", "enable", "word", "next_word", "choose", "added", "data",
             "value", "lane", "store", "addr")
    mapping = {name: f"p{rng.getrandbits(64):016x}" for name in names}
    return re.sub(r"\b[A-Za-z_]\w*\b", lambda m: mapping.get(m[0], m[0]), source), mapping


def _compile(directory: Path, source: str, top: str):
    directory.mkdir()
    file = directory / "arbitrary_input_name.sv"
    file.write_text(source, encoding="ascii")
    assert cli.main([str(file)]) in (None, 0)
    project = weave.ROOT / "build/v3" / top

    def read(name):
        return json.loads((project / name).read_bytes())

    assert read("closure.json")["status"] == "LAYOUT_PROVED"
    report, layout = read("report.json"), read("layout.json")
    assert report["format"] == layout["format"] == "weave/3"
    assert report["formal"]["status"] == "PROVED"
    assert report["formal"]["proof_engine"] == "redproof-native"
    extracted = lvs.extract(layout)
    shape = die_shape.from_layout(layout)
    geometry = sorted(tuple(row[:4]) for row in layout["blocks"])
    assert (project / "exports" / f"{top}.nbt").is_file()
    assert (project / "exports" / f"{top}.litematic").is_file()
    return (
        shape["size"], shape["volume"], shape["blocks"], shape["section_balance"],
        shape["protrusion_ratio"], report["period_gt"], extracted.stats["delay_rt"],
        extracted.stats["cts"].get("skew_rt"), (layout.get("oscillator") or {}).get("period_gt"),
        Counter(node[0] for node in extracted.graph["nodes"].values()),
        sha256(json.dumps(geometry).encode()).hexdigest(),
    )


@pytest.mark.parametrize("source", CASES, ids=["arithmetic", "registers", "hierarchy", "memory"])
def test_default_cli_is_invariant_under_identifier_permutations(tmp_path, monkeypatch, source):
    monkeypatch.setattr(weave, "ROOT", tmp_path)
    actual = _compile(tmp_path / "original", source, "core")
    for seed in (43, 761):
        renamed, mapping = _rename(source, seed)
        assert _compile(tmp_path / str(seed), renamed, mapping["core"]) == actual


def test_root_is_a_structural_property_and_missing_dependencies_are_unambiguous(tmp_path):
    root = tmp_path / "not_the_top.sv"
    child = tmp_path / "not_the_child.v"
    root.write_text("module top(input x,output y); leaf u(x,y); endmodule")
    child.write_text("module leaf(input x,output y); assign y=x; endmodule")
    assert resolve([root]) == ([root, child], "top")
    assert resolve([child, root]) == ([child, root], "top")
    (tmp_path / "duplicate.sv").write_bytes(child.read_bytes())
    with pytest.raises(ValueError, match="ambiguous module"):
        resolve([root])
    root.write_text("module a(); endmodule module b(); endmodule")
    with pytest.raises(ValueError, match="--top"):
        resolve([root])
