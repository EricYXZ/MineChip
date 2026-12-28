"""Budget enforcement before search, independent signoff and Java release."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import closure, constraints, optimize, qualify, weave
from rededa.export import dump

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
ROM = EXAMPLES / "memory/rom/hex_font16.sv"
SRAM = EXAMPLES / "memory/sram/sram_4x4.sv"
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")


def read(folder, name):
    return json.loads((folder / f"{name}.json").read_bytes())


@pytest.mark.parametrize(
    "key,metric",
    [
        ("max_area", "area"),
        ("max_volume", "volume"),
        ("max_delay", "delay_rt"),
        ("max_period_gt", "period_gt"),
        ("max_blocks", "blocks"),
    ],
)
def test_candidate_budget_is_inclusive_and_typed(key, metric):
    row = {metric: 99}
    constraints.check_candidate(row, SimpleNamespace(**{key: 99}))
    with pytest.raises(ValueError, match="budget exceeded"):
        constraints.check_candidate(row, SimpleNamespace(**{key: 98}))
    with pytest.raises(ValueError, match="invalid measurement"):
        constraints.check_candidate({metric: False}, SimpleNamespace(**{key: 1}))
    for invalid in (-1, 10.5, True, "3"):
        with pytest.raises(ValueError, match=key):
            constraints.check_candidate(row, SimpleNamespace(**{key: invalid}))


def test_no_clock_has_no_oscillator_period():
    with pytest.raises(ValueError, match="oscillator"):
        constraints.check_candidate(
            {"delay_rt": 8, "settle_gt": 20}, SimpleNamespace(max_period_gt=500)
        )


@pytest.mark.parametrize("kind", ["sram", "rom"])
def test_array_preserves_guard_and_rejects_unmodeled_properties(kind):
    tech = weave.load_process(weave.PDK)
    tech["clock_guard_gt"] = 80
    active = constraints.array_process(kind, tech)
    assert active["clock_guard_gt"] == 80 and tech["layer_height"] == 4
    assert active["layer_height"] == (2 if kind == "rom" else 4)
    tech["palette"]["gate"] = "red_concrete"
    with pytest.raises(ValueError, match="palette"):
        constraints.array_process(kind, tech)


def test_cannot_redeclare_hardwired_primitive_delay(tmp_path):
    tech = weave.load_process(weave.PDK)
    tech["cells"]["junction"]["delay_rt"] = 5
    config = tmp_path / "custom.json"
    dump(config, tech)
    with pytest.raises(ValueError, match="cells.junction"):
        weave.load_process(config)


@YOSYS
@pytest.mark.parametrize(
    "src,backend,key",
    [(ROM, "auto", "area"), (SRAM, "sram", "delay"), (ROM, "rom", "volume")],
)
def test_failed_array_cannot_be_resigned_or_released(tmp_path, monkeypatch, src, backend, key):
    out = tmp_path / "over"
    with pytest.raises(ValueError, match=f"{key} budget exceeded"):
        weave.main(
            [
                str(src),
                "--macro",
                backend,
                "--max-" + key,
                "1",
                "--out",
                str(out),
                "--bare",
                "--offline",
            ]
        )
    assert read(out, "constraints")["limits"]["max_" + key] == 1
    assert read(out, "recipe")["physical"]["max_" + key] == 1
    summary = read(out, "report")["constraints"]
    assert summary["status"] == "FAIL" and summary["rules"]["max_" + key]["slack"] < 0
    monkeypatch.setattr(qualify, "run", lambda *a, **kw: pytest.fail("unexpected Java launch"))
    for command in ("signoff", "release"):
        with pytest.raises(ValueError, match=f"{key} budget exceeded"):
            weave.main([command, str(out)])
    assert not (out / "signoff.json").exists()
    assert not (out / "closure.json").exists()


@pytest.fixture(scope="module")
def guard80(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("requires Yosys")
    root = tmp_path_factory.mktemp("guard80")
    tech = weave.load_process(weave.PDK)
    tech["clock_guard_gt"] = 80
    dump(root / "pdk.json", tech)
    return root / "pdk.json"


@pytest.fixture(scope="module")
def bounded_rom(guard80):
    out = guard80.parent / "bounded"
    weave.main(
        [
            str(ROM),
            "--pdk",
            str(guard80),
            "--max-area",
            "1147",
            "--max-blocks",
            "1523",
            "--out",
            str(out),
            "--offline",
            "--bare",
        ]
    )
    return out


def test_standalone_rom_exact_boundary_is_bound_to_signoff(bounded_rom):
    out = bounded_rom
    signed = closure.certify(out)
    assert signed["timing"]["sample_guard_gt"] == 80
    assert read(out, "process")["layer_height"] == 2
    assert read(out, "constraints")["process"]["layer_height"] == 4
    assert signed["constraints"] == read(out, "report")["constraints"]
    assert signed["constraints"]["status"] == "PASS"
    rules = signed["constraints"]["rules"]
    assert set(rules) == {"max_area", "max_blocks"}
    assert rules["max_area"]["slack"] == rules["max_blocks"]["slack"] == 0
    assert read(out, "signoff")["bindings"]["constraints.json"] == closure.digest(
        out / "constraints.json"
    )


@pytest.mark.parametrize("problem", ["missing", "request", "recipe", "report", "guard", "bound"])
def test_cannot_tamper_with_unsealed_request_or_its_results(bounded_rom, tmp_path, problem):
    out = shutil.copytree(bounded_rom, tmp_path / "copy")
    # Even before a first seal the source request and extracted numbers must agree.
    for name in ("signoff.json", "closure.json"):
        (out / name).unlink()
    if problem == "missing":
        (out / "constraints.json").unlink()
    elif problem == "request":
        obj = read(out, "constraints")
        obj["limits"]["max_area"] += 1
        dump(out / "constraints.json", obj)
    elif problem == "recipe":
        obj = read(out, "recipe")
        obj["physical"].pop("max_area")
        dump(out / "recipe.json", obj)
    elif problem == "guard":
        obj = read(out, "process")
        obj["clock_guard_gt"] = 24
        dump(out / "process.json", obj)
    elif problem == "bound":
        # Neither changing the request and its checksum nor retaining a stale
        # PASS report may green-light a layout bigger than the new limit.
        req = read(out, "constraints")
        req["limits"]["max_blocks"] -= 1
        rec = read(out, "recipe")
        rec["physical"]["max_blocks"] -= 1
        rec["constraints_sha256"] = constraints._digest(req)
        dump(out / "constraints.json", req)
        dump(out / "recipe.json", rec)
    else:
        obj = read(out, "report")
        obj["constraints"]["rules"]["max_area"]["slack"] += 1
        dump(out / "report.json", obj)
    with pytest.raises(ValueError, match="constraint|budget exceeded"):
        closure.certify(out)
    assert not (out / "signoff.json").exists()


def test_legacy_contract_replays_without_new_keys(bounded_rom, tmp_path):
    out = shutil.copytree(bounded_rom, tmp_path / "legacy")
    for file in ("constraints.json", "closure.json", "signoff.json"):
        (out / file).unlink()
    r = read(out, "report")
    r.pop("constraints")
    dump(out / "report.json", r)
    recipe = read(out, "recipe")
    recipe.pop("constraints_sha256")
    for key in list(recipe["physical"]):
        if key.startswith("max_"):
            del recipe["physical"][key]
    dump(out / "recipe.json", recipe)
    legacy = closure.gate(out)
    assert "constraints" not in legacy and "constraints.json" not in legacy["bindings"]
    assert closure.gate(out) == legacy
    recipe["physical"]["max_volume"] = 1
    dump(out / "recipe.json", recipe)
    with pytest.raises(ValueError, match="volume budget exceeded"):
        closure.preflight(out)


@pytest.mark.parametrize("backend", ["logic", "sram", "chip", "inferred"])
def test_each_backend_propagates_request_and_guard(tmp_path, guard80, backend):
    inputs = {
        "logic": EXAMPLES / "full_adder.sv",
        "sram": SRAM,
        "inferred": SRAM,
        "chip": EXAMPLES / "macros/rtl/memory_engine.sv",
    }
    opts = {"max_blocks": 50000, "effort": "fast", "mapper": "factor"}
    if backend == "chip":
        opts.update(clock_source="ring", max_period_gt=5000)
    if backend == "logic":
        opts.update(topology="matrix")
    item = weave.build(
        inputs[backend],
        out=tmp_path / "out",
        offline=True,
        macro=backend,
        physical=opts,
        display=False,
        process=guard80,
        auto_edges=4,
        cycles=4,
    )
    c = item["closure"]
    assert c["timing"]["sample_guard_gt"] == 80
    assert c["constraints"]["rules"]["max_blocks"]["actual"] == c["blocks"]
    assert c["constraints"]["rules"]["max_blocks"]["slack"] == 50000 - c["blocks"]
    if backend == "chip":
        period = c["constraints"]["rules"]["max_period_gt"]["actual"]
        assert period == c["timing"]["oscillator_gt"] != c["timing"]["sample_gt"]


@YOSYS
def test_manual_interval_does_not_satisfy_on_board_requirement(tmp_path):
    with pytest.raises(ValueError, match="oscillator"):
        weave.build(ROM, out=tmp_path, offline=True, physical={"max_period_gt": 1000})
    with pytest.raises(ValueError, match="oscillator"):
        closure.certify(tmp_path)
    assert not (tmp_path / "signoff.json").exists()


def test_lamp_panel_cannot_be_silently_dropped_by_array_backend(tmp_path):
    opts = optimize.Options(lamp_panel="4x6")
    with pytest.raises(ValueError, match="lamp panel requires"):
        weave.compile_chip(ROM, ROM.stem, tmp_path, opts, macro="rom")


@pytest.mark.parametrize("fault", [None, "label", "mirror", "stride", "depth", "switch", "order"])
def test_panel_geometry_and_pixel_order_are_relative_to_top_left(fault):
    outputs = {f"led[{i}]": [-65 - 2 * (i % 4), 79 - 2 * (i // 4), 38] for i in range(24)}
    contacts = [
        dict(name=name, kind="output", contact=xyz, facing="north", material="redstone_lamp")
        for name, xyz in outputs.items()
    ]
    contacts.append(dict(name="RUN", kind="run", facing="north"))
    pins = dict(outputs=24, run=1, clocks=1, pins=contacts)
    layout = dict(outputs=outputs, lamp_panel="4x6")
    recipe = dict(physical=dict(lamp_panel="4x6"))
    if fault == "label":
        recipe["physical"].clear()
    elif fault == "mirror":
        for xyz in outputs.values():
            xyz[0] *= -1
    elif fault == "stride":
        outputs["led[4]"][1] -= 1
    elif fault == "depth":
        outputs["led[8]"][2] += 1
    elif fault == "switch":
        contacts[-1]["facing"] = "south"
    elif fault == "order":
        layout["outputs"] = dict(reversed(list(outputs.items())))
    if fault:
        with pytest.raises(ValueError, match="lamp panel"):
            closure._lamp_panel(layout, recipe, pins)
    else:
        result = closure._lamp_panel(layout, recipe, pins)
        assert result["rows"][-1][-1] == "led[23]"
        assert result["top_left"] == [-65, 79, 38]
