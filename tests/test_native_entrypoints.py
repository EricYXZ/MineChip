"""Default public flow, workspace-independent bindings and low-impact player IO."""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from minechip import play
from minechip.paths import PDK
from rededa import activity_route, fabric, masterbook, pixel_panel, studio, weave

ROOT = Path(__file__).resolve().parents[1]


def test_default_studio_and_new_projects_are_native(tmp_path):
    options = studio.options({})
    command = studio.project_args("demo", options)
    assert options["frontend"] == command[command.index("--frontend") + 1] == "native"
    with pytest.raises(studio.RequestError):
        studio.options({"mapper": "portfolio"})
    with pytest.raises(studio.RequestError):
        studio.options({"frontend": "guess"})
    comparison = studio.options({"frontend": "slang", "mapper": "portfolio"})
    assert "slang" in studio.project_args("demo", comparison)
    weave.main(
        [
            str(ROOT / "examples/full_adder.sv"),
            "--offline",
            "--out",
            str(tmp_path),
            "--topology",
            "matrix",
            "--effort",
            "fast",
        ]
    )
    recipe = json.loads((tmp_path / "recipe.json").read_bytes())
    proof = json.loads((tmp_path / "formal/equivalence.json").read_bytes())
    assert recipe["frontend"] == "native" and proof["proof_engine"] == "redproof-native"


def test_bundled_memory_resolves_from_source_only(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("a previous master catalogue must not be consulted")

    monkeypatch.setattr(masterbook, "records", unexpected)
    source = (ROOT / "examples/macros/rtl/digit_history.sv").read_text(encoding="utf8")
    assert masterbook.bundled_bindings(source) == (PDK / "library.json",)
    own = "module rom_digit_segments();endmodule module t();rom_digit_segments a();endmodule"
    assert masterbook.bundled_bindings(own) == ()


def test_wide_register_escape_assigns_grouped_pins_without_aliases():
    c = fabric.Circuit(inputs={}, state={}, clock="clk")
    c.state = {f"q{i}": i + 1 for i in range(356)}
    c.outputs = {f"lamp{i}": i + 1 for i in range(128)}
    names = pixel_panel.bank_order(c, list(c.state), 16, "8x16")
    assert set(names) == c.state.keys()
    for row in range(16):
        assert names[16 * row + 4 : 16 * row + 12] == [f"q{8 * row + 7 - i}" for i in range(8)]
    c.outputs["lamp127"] = 1
    with pytest.raises(ValueError, match="128 unique"):
        pixel_panel.bank_order(c, list(c.state), 16, "8x16")


def test_extra_fast_walls_respect_both_limits(monkeypatch):
    c = fabric.Circuit(inputs={}, clock="clk", state={"a": 1, "b": 2, "c": 3})
    c.gates = {4: fabric.Gate((1,), True), 5: fabric.Gate((2,), True), 6: fabric.Gate((3,), True)}
    c.next = {"a": 4, "b": 5, "c": 6}
    registers = {name: dict(q=(i, 0, 1)) for i, name in enumerate(c.state)}
    events = [
        dict(kind="column", receiver=(i, 0, 0), source=(i, 50 + i, 0), destination=reg["q"])
        for i, reg in enumerate(registers.values())
    ]
    chip = SimpleNamespace(plan=SimpleNamespace(c=c), registers=registers, events=events, blocks={})
    monkeypatch.setattr("rededa.wallgrid.path", lambda *a: (1,))
    seen = defaultdict(list)
    activity_route.profile(c, 5, state_changes=seen)
    assert sorted(seen.values()) == [list(range(5))] * 3
    pick, report = activity_route.extra_walls(chip, {(0, 0, 0)}, 5, "", 2)
    assert pick == {(0, 0, 0), (2, 0, 0)}
    assert report["combined_peak"] == 2 and report["optional"] == ["c"]
    pick, report = activity_route.extra_walls(chip, {(0, 0, 0)}, 5, "", 3, 1)
    assert pick == {(0, 0, 0)} and report["combined_peak"] == 1


@pytest.mark.parametrize("board,edges", [("serv_well8", 667), ("vex_well8", 94)])
def test_program_console_exports_only_public_io(tmp_path, board, edges):
    def save(name, data):
        (tmp_path / (name + ".json")).write_text(json.dumps(data))

    keys = ["reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4)), "clk"]
    controls = [
        dict(name=k, kind="input" if i < 8 else "clock", contact=[i, 60, 0])
        for i, k in enumerate(keys)
    ]
    lamps = [dict(name=f"led[{i}]", kind="output", contact=[i, 70, 0]) for i in range(128)]
    save(
        "pin-map", dict(pins=controls + lamps + [dict(name="RUN", kind="run", contact=[9, 60, 0])])
    )
    save(
        "osc",
        dict(
            run=[9, 60, 0],
            root=[9, 60, 1],
            clock=[8, 60, 0],
            expected=[{"q": "secret", "out": "preloaded"}],
        ),
    )
    save(
        "closure",
        dict(
            top=board,
            status="CLOSED",
            lamp_panel=dict(size=[8, 16]),
            timing=dict(sample_gt=1600),
            clock=dict(status="PASS", edges=edges, period_gt=1124, sample_delay_gt=1116),
        ),
    )
    save("showcase", dict(views=dict(outputs=[0, 80, -12, 0, 0], spawn=[0, 60, -50, 0, -20])))
    config = play.console_plan(tmp_path, rate=200)
    assert config["edges"] == edges
    assert len(config["lamps"]) == 128 and len(config["switches"]) == 9
    assert config["root"] == [9, 60, 1] and not config["check"]
    assert all(k not in config for k in ("expected", "registers", "q", "trace", "firmware"))
    assert "preloaded" not in json.dumps(config)
    for bad in (100, 3001, True, 1024.5):
        with pytest.raises(ValueError):
            play.console_plan(tmp_path, rate=bad)
    save("pin-map", dict(pins=controls + lamps))
    with pytest.raises(ValueError, match="RUN"):
        play.console_plan(tmp_path)


def test_install_refuses_an_unsigned_board(tmp_path):
    (tmp_path / "report.json").write_text("{}")
    (tmp_path / "closure.json").write_text('{"status":"LAYOUT_PROVED"}')
    with pytest.raises(ValueError, match="CLOSED"):
        weave.install_release(tmp_path)


@pytest.mark.parametrize(
    "name",
    [
        "osc.json",
        "pin-map.json",
        "layout.json",
        "input.sv",
        "lab.json",
        "signoff.json",
        "physical.json",
        "serv_well8.zip",
    ],
)
def test_lightweight_launch_refuses_mutated_files(tmp_path, monkeypatch, name):
    from minechip import verify
    from rededa import closure

    def save(filename, value):
        (tmp_path / filename).write_text(json.dumps(value, indent=2), encoding="utf8")

    stem = "serv_well8"
    archive = tmp_path / (stem + ".zip")
    archive.write_bytes(b"fixture-archive")
    layout = dict(brand="MineChip", world_name="board", blocks=[])
    save("layout.json", layout)
    for item in ["input.sv", "lab.json", "physical.json", "osc.json", "pin-map.json"]:
        save(item, {})
    clock = dict(status="PASS", edges=667)
    game = dict(status="PASS", game="Java 26.4", lab="deadbeef12", autonomous=clock)
    save("report.json", dict(top=stem, game=game))
    contract = dict(top=stem, formal=dict(status="PROVED"), drc="PASS", lvs="PASS")
    save("signoff.json", dict(**contract, bindings=closure._bindings(tmp_path)))
    digest = closure.digest(archive)
    save(
        "closure.json",
        dict(
            **contract,
            status="CLOSED",
            clock=clock,
            game="PASS",
            signoff_sha256=closure.digest(tmp_path / "signoff.json"),
            archive_sha256=digest,
        ),
    )

    def archive_check(out, top, trial, identity, installed):
        assert out == tmp_path and top == stem and trial == game and not installed
        assert identity == dict(brand="MineChip", world_name="board")
        return {"sha256": digest}

    monkeypatch.setattr(verify, "_archive", archive_check)
    assert play.check_release(tmp_path)["archive"]["sha256"] == digest
    with (tmp_path / name).open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError):
        play.check_release(tmp_path)
