"""Community cells carry real, editable voxel data. A declaration grants no proof status."""

import json

import pytest

from minechip import cli
from minechip.circuit_sim import Circuit
from rededa import anvil, closure, weave
from rededa.verify import community


def read(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def sample(tmp_path):
    src = tmp_path / "example.sv"
    src.write_text("module example(input aa,bb,output digit);assign digit=aa^bb;endmodule")
    project = tmp_path / "base"
    weave.build(src, out=project, physical={"mapper": "compound"})
    file = tmp_path / "xor.cell.json"
    assert cli.main(["pdk", "pack", str(project), "--out", str(file)]) == 0
    return file


def test_cell_round_trip_rebinds_labels_and_rederives_arcs(sample, tmp_path):
    data = read(sample)
    assert data["function"] == "XOR2"
    assert data["timing"]["delay_rt"] == 7
    assert len(data["timing"]["arcs"]) == 2
    assert data["size"] == [7, 6, 5]
    assert data["keepout"]["low"] == [0, 0, 0]
    for block in data["blocks"]:
        if block[3] == "lime_concrete":
            block[3] = "purple_wool"
    sample.write_text(json.dumps(data))
    out = tmp_path / "accepted"
    assert cli.main(["pdk", "accept", str(sample), "--out", str(out)]) == 0
    assert read(out / "closure.json")["status"] == "LAYOUT_PROVED"
    assert read(out / "report.json")["game"]["status"] == "NOT_RUN"
    assert read(out / "report.json")["materials"]["purple_wool"] == 2
    layout = read(out / "layout.json")
    blocks = {tuple(row[:3]): row[3] for row in layout["blocks"]}
    errors = []

    def check_controls():
        anvil._controls(
            layout,
            lambda q: anvil._parse(blocks.get(q, "air")),
            lambda key, *rest, **kw: errors.append(key),
        )

    check_controls()
    assert errors == []
    contact = next(p for p in layout["pads"] if p["kind"] == "input")
    blocks[tuple(contact["socket"])] = "black_terracotta"
    check_controls()
    assert errors == ["socket_material"]
    assert read(out / "signoff.json")["bindings"]["submitted-cell.json"]
    assert Circuit.load(out).evaluate({"a": 1})["outputs"] == {"y": 1}
    assert read(out / "submitted-cell.json") == data
    source = tmp_path / "rebound.sv"
    source.write_text("module rebound(input high,low,output y); assign y=high!=low; endmodule")
    linked = tmp_path / "linked"
    assert cli.main([str(source), "--cell", str(sample), "--out", str(linked)]) is None
    assert read(linked / "report.json")["materials"]["purple_wool"] == 2
    assert Circuit.load(linked).evaluate({"high": 1, "low": 1})["outputs"] == {"y": 0}
    assert closure.preflight(linked)["submitted_cell"]["function"] == "XOR2"
    data["timing"]["arcs"][0]["path_rt"] += 1
    (linked / "submitted-cell.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="cell|timing"):
        closure.preflight(linked)


@pytest.mark.parametrize(
    "fault", ["delay", "function", "hidden", "support", "pin", "keepout", "command", "duplicate"]
)
def test_invalid_submission_fails_before_java(sample, tmp_path, fault, monkeypatch):
    data = read(sample)
    if fault == "delay":
        data["timing"]["delay_rt"] -= 1
    elif fault == "function":
        data["function"] = "XNOR2"
    elif fault == "hidden":
        data["status"] = "CLOSED"
    elif fault == "support":
        row = next(b for b in data["blocks"] if b[3].startswith("comparator"))
        data["blocks"].remove(
            next(b for b in data["blocks"] if b[:3] == [row[0], row[1] - 1, row[2]])
        )
    elif fault == "pin":
        data["pins"][0]["facing"] = "south"
    elif fault == "keepout":
        data["keepout"]["high"][1] += 1
    elif fault == "command":
        data["blocks"][0][3] = "glass\nsetblock 0 0 0 air"
    else:
        data["blocks"].append(data["blocks"][0])
    sample.write_text(json.dumps(data))
    monkeypatch.setattr(
        weave, "release", lambda *_a, **_kw: pytest.fail("Java ran on invalid input")
    )
    out = tmp_path / "rejected"
    assert cli.main(["pdk", "accept", str(sample), "--out", str(out), "--lab"]) == 1
    assert not (out / "closure.json").exists()


def test_explicit_wrong_truth_and_custom_process_are_checked(sample, tmp_path):
    wrong = tmp_path / "wrong.sv"
    wrong.write_text("module wrong(input a,b,output y);assign y=a|b;endmodule")
    with pytest.raises(ValueError, match="function"):
        weave.build(wrong, out=tmp_path / "wrong", cell=sample)
    process = read(weave.PDK)
    process["cells"]["diode"]["delay_rt"] = 0
    pdk = tmp_path / "process.json"
    pdk.write_text(json.dumps(process))
    assert (
        cli.main(["pdk", "accept", str(sample), "--pdk", str(pdk), "--out", str(tmp_path / "bad")])
        == 1
    )
    with pytest.raises(ValueError, match="duplicate"):
        community.read_bytes(b'{"function":"XOR2","function":"GT1"}')


def test_custom_cell_selection_and_memory_master_wrapper(tmp_path):
    process = read(weave.PDK)
    process["process"] = "Two-tone / Java 26.4"
    process["palette"]["gate"] = "orange_wool"
    pdk = tmp_path / "two-tone.json"
    pdk.write_text(json.dumps(process))
    target = tmp_path / "catalog"
    cells = ["pdk", "--pdk", str(pdk), "--cell", "XOR2", "--out", str(target)]
    assert cli.main(cells) == 0 and cli.main([*cells, "--check"]) == 0
    first = read(target / "pdk/cells/book.json")["cells"]
    assert len(first) == 1 and first[0]["bom"]["orange_wool"] > 0
    assert not (target / "memory-pdk").exists()
    process["palette"]["gate"] = "redstone_torch"
    pdk.write_text(json.dumps(process))
    with pytest.raises(ValueError, match="electrical"):
        weave.load_process(pdk)

    lib = tmp_path / "library.json"
    lib.write_text(
        json.dumps([dict(name="codes", kind="rom", width=2, depth=4, words=[2, 1, 3, 0])])
    )
    mem = ["pdk", "--library-spec", str(lib), "--out", str(target)]
    assert cli.main(mem) == 0 and cli.main([*mem, "--check"]) == 0
    out = tmp_path / "wrapper"
    assert (
        cli.main(["pdk", "accept-macro", str(target / "memory-pdk/codes"), "--out", str(out)]) == 0
    )
    assert read(out / "closure.json")["macros"]["status"] == "PASS"
    assert read(out / "library.json")["masters"][0]["source"] == "imported"
    assert read(out / "report.json")["game"]["status"] == "NOT_RUN"


def test_characterization_recomputes_maximum_instead_of_trusting_the_claim(sample, tmp_path):
    original = read(sample)
    for row in original["blocks"]:
        if row[3].startswith("repeater"):
            row[3] = row[3].replace("delay=1", "delay=2")
    sample.write_text(json.dumps(original))
    edited = tmp_path / "new.cell.json"
    assert cli.main(["pdk", "characterize", str(sample), "--out", str(edited)]) == 0
    assert read(edited)["timing"]["delay_rt"] > original["timing"]["delay_rt"]
    assert cli.main(["pdk", "accept", str(edited), "--out", str(tmp_path / "characterized")]) == 0
