"""Decode the standalone layer drawing without its JavaScript viewer."""

import base64
import json
import re
import struct

import pytest

from rededa import delivery, structure_nbt


def payload(folder):
    text = (folder / "layers.html").read_text(encoding="utf8")
    assert "__MC_MARK__" not in text and "fetch(" not in text
    assert "connect-src 'none'" in text
    return json.loads(
        re.search(r'<script id="layout" type="application/json">(.*?)</script>', text)[1]
    )


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_physical_layers_and_origin_survive_rotation(tmp_path, angle, monkeypatch):
    monkeypatch.delenv("MINECHIP_DESKTOP", raising=False)
    layout = dict(
        top="Sheet",
        inputs={"<a></script>": [-5, 73, 0]},
        blocks=[
            [-5, 73, 0, "lever[facing=north]"],
            [14, 73, 2, "repeater[delay=3,facing=east]"],
            [0, 80, 1, "comparator[facing=west]"],
            [0, 72, 1, "white_concrete"],
        ],
    )
    (tmp_path / "layout.json").write_text(json.dumps(layout))
    record = delivery.export(tmp_path, rotate=angle, at=(-75, 90, 30))
    folder = tmp_path / "exports"
    sheet = payload(folder)
    assert sheet["origin"] == [-75, 90, 30] and sheet["rotation"] == angle
    assert sheet["pins"] == record["ports"]
    assert sheet["size"] == record["size"]
    assert [l["y"] for l in sheet["sections"]] == [0, 1, 8]
    cells = {}
    for layer in sheet["sections"]:
        rows = list(struct.iter_unpack("<III", base64.b64decode(layer["data"])))
        assert layer["count"] == len(rows)
        for x, z, index in rows:
            cells[x, layer["y"], z] = sheet["palette"][index]
    assert cells == structure_nbt.read(folder / "sheet.nbt")["blocks"]
    assert len(cells) == sheet["total"] == 4
    assert len(sheet["signals"]) == 1
    delivery.export(tmp_path, rotate=angle, at=(-80, 90, 30))
    assert payload(folder)["id"] != sheet["id"]


def test_desktop_uses_native_floor_renderer(tmp_path, monkeypatch):
    monkeypatch.setenv("MINECHIP_DESKTOP", "1")
    (tmp_path / "layout.json").write_text('{"top":"m","blocks":[[0,64,0,"stone"]]}')
    delivery.export(tmp_path)
    assert not (tmp_path / "exports/layers.html").exists()
    assert delivery.audit(tmp_path)["blocks"] == 1
