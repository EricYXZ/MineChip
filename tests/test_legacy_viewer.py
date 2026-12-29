"""Offline redstone-dust reports use the same local pixel assets as modern boards."""

from __future__ import annotations

import json

from rededa.export import dump, render

ROWS = """tick,inputs,expected,observed,cell_power_hex,status
40,0,1,1,f,PASS
80,1,0,0,0,PASS
120,0,1,1,f,PASS
"""


def design(folder, *, measured=False):
    game = {"status": "NOT_RUN"}
    if measured:
        game = dict(
            status="PASS",
            vectors_per_run=2,
            return_to_zero=True,
            save="private-folder/should-not-be-embedded",
        )
        (folder / "reloaded.csv").write_text(ROWS, encoding="ascii")
    layout = dict(
        top="inverse",
        inputs={"a": [0, 64, 0]},
        outputs={"y": [2, 64, 0]},
        cells=[dict(stage=1, kind="INV", id=1, pos=[1, 64, 0])],
        stages=[dict(stage=0, y=64)],
        size=[3, 1, 1],
        blocks=[
            [0, 64, 0, "lever", "in"],
            [1, 64, 0, "redstone_torch", "INV"],
            [2, 64, 0, "redstone_lamp", "out"],
        ],
    )
    report = dict(
        top="inverse",
        game=game,
        engine="native",
        vectors=2,
        core=dict(gates=1),
        blocks=3,
        materials={"redstone_torch": 1},
        stages=1,
        vias=0,
        period_gt=40,
        delay_rt=1,
        critical_path=[],
    )
    dump(folder / "layout.json", layout)
    dump(folder / "report.json", report)
    dump(folder / "vectors.json", [["0", "1"], ["1", "0"]])


def data(folder):
    render(folder)
    page = (folder / "index.html").read_text(encoding="utf8")
    assert 'class="mc-logo"' in page and "MineChipPixel" in page
    assert "SIL OPEN FONT LICENSE" in page and "data:font/woff2;base64," in page
    assert "connect-src 'none'" in page and "font-src data:" in page
    assert all(
        token not in page
        for token in ("__MC_", "__DEVICE_THEME__", "__FONT__", "__CHIP__", "Geist")
    )
    assert 'src="http' not in page and 'href="http' not in page
    assert "private-folder" not in page
    raw = page.split('<script id="dataset" type="application/json">')[1].split("</script>")[0]
    return json.loads(raw), page


def test_legacy_ui_distinguishes_real_measurements_from_predictions(tmp_path):
    design(tmp_path)
    offline, _ = data(tmp_path)
    assert not offline["trace"]["real"] and not offline["source"] and not offline["layers"]
    assert offline["trace"]["lines"][0] == ["0", "1", None, None, ""]
    design(tmp_path, measured=True)
    (tmp_path / "input.sv").write_text("module inverse;endmodule")
    (tmp_path / "exports").mkdir()
    (tmp_path / "exports/layers.html").write_text("<title>layers</title>")
    live, _ = data(tmp_path)
    assert live["source"] and live["layers"]
    assert live["trace"]["real"] and live["trace"]["restore"]
    assert live["trace"]["lines"][-1] == ["0", "1", "1", 120, "f"]


def test_bad_or_missing_return_sample_never_shows_up_as_game_data(tmp_path):
    design(tmp_path, measured=True)
    trace = tmp_path / "reloaded.csv"
    for samples in (ROWS.rsplit("120,", 1)[0], ROWS.replace("120,0,1,1", "120,0,1,0")):
        trace.write_text(samples, encoding="ascii")
        result, _ = data(tmp_path)
        assert not result["trace"]["real"] and result["trace"]["issues"]
        assert all(
            observed is None and tick is None and not probes
            for _, _, observed, tick, probes in result["trace"]["lines"]
        )


def test_layout_labels_remain_plain_text_and_cannot_expand_theme_tokens(tmp_path):
    design(tmp_path)
    file = tmp_path / "layout.json"
    layout = json.loads(file.read_bytes())
    owner = '</script><svg onload="alert(1)">__DEVICE_THEME__'
    layout["blocks"][0][-1] = owner
    dump(file, layout)
    render(tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf8")
    assert "<svg onload=" not in page and page.count("__DEVICE_THEME__") == 1
    raw = page.split('<script id="dataset" type="application/json">')[1].split("</script>")[0]
    assert json.loads(raw)["layout"]["blocks"][0][-1] == owner
