"""A family's exact public compilation and collective rename remain paired."""

from pathlib import Path

import pytest

from rededa.frontend.source_set import resolve
from tools.hybrid4 import chip_identity, family_campaign as fleet, lab_io as io
from tools.weave3_identity import rename


def test_multiple_source_directories_are_permuted_as_a_closed_unit(tmp_path):
    src = [tmp_path / "left" / "unit.sv", tmp_path / "right" / "unit.sv"]
    for p, text in zip(src, (
        "module inv(input a, output b); assign b=~a; endmodule\n",
        "module parent(input x, output y); inv u(.a(x), .b(y)); endmodule\n",
    ), strict=True):
        p.parent.mkdir()
        p.write_text(text, encoding="utf8")
    data, mapping, root = chip_identity._permutation(src, 2581)
    assert root == mapping["parent"]
    assert len(data) == 2 and "unit.sv" not in data
    assert (data, mapping, root) == chip_identity._permutation(src, 2581)
    reverse = {v: k for k, v in mapping.items()}
    copies = []
    for path, (filename, raw) in zip(src, data.items(), strict=True):
        assert rename(raw, reverse) == path.read_bytes()
        dest = tmp_path / filename
        dest.write_bytes(raw)
        copies.append(dest)
    assert resolve(copies) == (copies, root)


def test_family_retries_only_a_contaminated_observation(tmp_path, monkeypatch):
    def controlled(entries, project, folder, *, seed, hash_seed):
        assert entries and project == tmp_path
        folder.mkdir()
        io.freeze(folder / "host.json", {"clean": False}, False)
        if folder.name == "rename-01":
            raise ValueError("contaminated cold trial")
        raise ValueError("physical differences under relabeling")

    monkeypatch.setattr(fleet, "clean_record", lambda data: data["clean"])
    monkeypatch.setattr(chip_identity, "run", controlled)
    with pytest.raises(ValueError, match="physical differences"):
        fleet.rename(tmp_path, tmp_path, ["a.sv"], attempts=4)
    assert sorted(f.name for f in tmp_path.iterdir()) == ["rename-01", "rename-02"]


def test_failures_have_their_own_terminal_receipts(tmp_path, monkeypatch):
    monkeypatch.setattr(fleet, "cases", lambda: (("first", ["a"]), ("second", ["b"])))
    monkeypatch.setattr(fleet.chip_cold, "describe", lambda n: {"index": n})

    def refused(home, i, **options):
        assert isinstance(home, Path)
        raise ValueError("no signed placement")

    monkeypatch.setattr(fleet.chip_cold, "compile_case", refused)
    batch = tmp_path / "b"
    rows = fleet.run(tmp_path, batch, [0, 1])
    assert [row["status"] for row in rows] == ["FAILED", "FAILED"]
    assert all(row["step"] == "compile" for row in rows)
    assert io.read(batch / "summary.json") == rows
    for item in rows:
        assert io.read(batch / item["family"] / "terminal.json") == item
    with pytest.raises(FileExistsError):
        fleet.run(tmp_path, batch, [0])
    with pytest.raises(ValueError, match="invalid family"):
        fleet.run(tmp_path, batch / "next", [0, 0])


def test_external_formals_and_local_actuals_have_distinct_scopes(tmp_path):
    from tools.hybrid4.identity_source import scope

    source = tmp_path / "gen.sv"
    raw = (
        "module unit #(parameter WIDTH=1) (input clk, output q);\r\n"
        "  external_cell #(. /*WIDTH*/ WIDTH(WIDTH)) mem(.clk, .q(q)); // .clk\r\n"
        "endmodule\r\n"
        "module top(input clk, output [1:0] q);\r\n"
        "  for (genvar i=0; i<2; i=i+1) begin : bank\r\n"
        "    unit #(.WIDTH(1)) u(.clk, .q(q[i]));\r\n"
        "  end\r\n"
        "endmodule\r\n"
    )
    source.write_bytes(b"\xef\xbb\xbf" + raw.encode())
    data, mapping, top = chip_identity._permutation([source], 15)
    file, body = next(iter(data.items()))
    text = body.decode()
    assert f". /*WIDTH*/ WIDTH({mapping['WIDTH']})" in text
    assert f".clk({mapping['clk']}), .q({mapping['q']})" in text
    assert f".{mapping['WIDTH']}(1)" in text and f".{mapping['clk']}," in text
    assert f"genvar {mapping['i']}" in text and "// .clk\r\n" in text
    assert text.count("\r\n") == raw.count("\r\n") and text.startswith("\ufeff")
    path = tmp_path / file
    path.write_bytes(body)
    assert scope([path])[0] == set(mapping.values())
    assert resolve([path]) == ([path], top)


def test_external_positional_use_never_protects_a_same_spelling_wire(tmp_path):
    source = tmp_path / "in.sv"
    source.write_bytes(b"module top(input u,output x); external u0(u,x); endmodule\n")
    data, mapping, _ = chip_identity._permutation([source], 15)
    text = next(iter(data.values())).decode()
    assert f"external {mapping['u0']}({mapping['u']},{mapping['x']})" in text
