"""Offline macro views only. No game, package downloads or live service."""

import base64
import json
import re
import struct

import pytest

from rededa import macro_view


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8-sig")


def pin(name, pos, sock=None):
    return {
        "name": name,
        "position": pos,
        "socket": pos if sock is None else sock,
        "face": "north",
        "direction": "input",
        "use": "address",
    }


def macro():
    return {
        "format": "rededa/abstract-1",
        "name": "glyph",
        "kind": "rom",
        "size": [9, 4, 3],
        "low": [-3, 61, -2],
        "high": [5, 64, 0],
        "depth": 13,
        "width": 7,
        "address_bits": 4,
        "pins": [
            pin("addr[0]", [-3, 62, -2], [-3, 62, -3]),
            pin("addr[1]", [0, 62, -2]),
        ],
        "timing": {"read_rt": 19},
        "placement": {"orientations": ["R0", "MY"]},
        "behavior": {"read": "asynchronous"},
    }


def chip():
    micro = macro()
    micro.update(
        name="lut",
        master="glyph",
        input_nets={"addr[0]": "a", "addr[1]": "b"},
        orient="MY",
    )
    return {
        "kind": "chip",
        "name": "top",
        "low": [-5, 60, -9],
        "high": [6, 69, 0],
        "die": {"low": [-5, 60, -9], "high": [6, 69, 0]},
        "core": {"low": [-4, 61, -7], "high": [5, 65, 0]},
        "instances": [micro],
        "obstructions": [
            {"low": micro["low"], "high": micro["high"]},
            {"low": [-3, 65, -2], "high": [5, 67, 0]},
        ],
        "pins": [pin("a", [-3, 61, -9])],
        "nets": [
            {
                "name": "a",
                "paths": [
                    [[-3, 61, -9], [-3, 62, -9], [-3, 62, -7], [-3, 62, -3]],
                ],
            },
            {"name": "b", "paths": [[[0, 62, -2]]]},
            {"name": "unused", "paths": [[], []]},
        ],
    }


def unpack(blob, stride):
    return list(struct.iter_unpack("<" + "i" * stride, base64.b64decode(blob)))


def test_single_macro_without_layout_remains_portable_and_safe(tmp_path):
    item = macro()
    item["name"] = '中_文&</script><script>throw "untrusted";</script>__SCENE__'
    save(tmp_path / "abstract.json", item)
    m, points, blocks = macro_view.payload(tmp_path)
    assert m["source"] == "abstract.json"
    assert points == blocks == "" and m["physical"] is None
    assert m["scene"]["low"] == [-3, 61, -3]  # socket outside declared outline
    assert m["size"] == [9, 4, 3]
    assert m["pins"][0]["full"] == "addr[0]"
    assert m["pins"][0]["owner"] == -1
    for k in ("placement", "timing", "behavior", "width", "depth", "address_bits"):
        assert m[k] == item[k]
    path = macro_view.render(tmp_path)
    assert path == tmp_path / "macro.html"
    first = path.read_bytes()
    assert macro_view.render(tmp_path).read_bytes() == first
    page = first.decode("utf8")
    assert "connect-src 'none'" in page and "data:font/woff2;base64," in page
    assert "<script src=" not in page and "<script>throw" not in page
    raw = re.search(r'<script id="data" type="application/json">(.*?)</script>', page)
    assert json.loads(raw[1])["name"] == item["name"]


def test_floorplan_precedence_and_two_way_endpoint_matching(tmp_path):
    save(tmp_path / "abstract.json", macro())
    save(tmp_path / "floorplan.json", chip())
    m, blob, _ = macro_view.payload(tmp_path)
    assert m["source"] == "floorplan.json"
    assert m["core"]["size"] == [10, 5, 8]
    assert m["die"]["size"] == [12, 10, 10]
    assert m["instances"][0]["orient"] == "MY"
    assert m["instances"][0]["pinStart"] == 1
    assert m["instances"][0]["pinCount"] == 2
    assert [o["owner"] for o in m["obstructions"]] == [0, -1]
    assert [p["full"] for p in m["pins"]] == ["a", "lut.addr[0]", "lut.addr[1]"]
    assert [p["nets"] for p in m["pins"]] == [[0], [0], [1]]
    assert [n["pins"] for n in m["nets"]] == [[0, 1], [2], []]
    assert all(p["aligned"] for p in m["pins"][1:])
    assert m["vertices"] == 5 and m["draw_vertices"] == 4
    assert m["nets"][0]["length"] == 7
    assert m["nets"][0]["vertical"] == 1
    assert m["nets"][0]["paths"] == [[0, 3]]
    assert m["nets"][1]["paths"] == [[3, 1]]
    assert "high" not in m["nets"][2]
    assert unpack(blob, 3) == [(-3, 61, -9), (-3, 62, -9), (-3, 62, -3), (0, 62, -2)]


def test_never_infer_net_from_name_or_projected_crossing(tmp_path):
    raw = chip()
    raw["nets"][1]["paths"] = [
        [[0, 63, -2]],  # same XZ projection but in another layer
        [[-1, 62, -2], [0, 62, -2], [1, 62, -2]],  # passes through, no endpoint
    ]
    save(tmp_path / "floorplan.json", raw)
    m, _, _ = macro_view.payload(tmp_path)
    assert m["pins"][2]["declared"] == "b"
    assert not m["pins"][2]["aligned"]
    assert m["pins"][2]["nets"] == [] and m["nets"][1]["pins"] == []


def test_physical_materials_roles_and_tags_survive_packing(tmp_path):
    raw = [
        [-3, 62, -2, "minecraft:repeater[facing=west]", "a", "x"],
        [-2, 62, -2, "repeater[facing=east]", "a", "x"],
        [6, 72, -2, "stone"],
    ]
    save(tmp_path / "floorplan.json", chip())
    save(tmp_path / "layout.json", {"blocks": raw})
    m, _, cells = macro_view.payload(tmp_path)
    info = m["physical"]
    assert info["materials"] == {"repeater": 2, "stone": 1}
    assert info["count"] == 3 and m["scene"]["high"] == [6, 72, 0]
    assert m["nets"][0]["tag"] == 0 and m["nets"][1]["tag"] is None
    unpacked = [
        [x, y, z, info["states"][s], info["tags"][t], info["roles"][r]]
        for x, y, z, s, r, t in unpack(cells, 6)
    ]
    assert unpacked == [
        [-3, 62, -2, "repeater[facing=west]", "a", "x"],
        raw[1],
        [6, 72, -2, "stone", "", "other"],
    ]


def test_large_collinear_route_preserves_turns_and_metrics(tmp_path):
    raw = chip()
    line = [[x, 60, -5] for x in range(20_001)]
    tail = [
        [19_999, 60, -5],
        [19_997, 60, -5],
        [19_997, 60, -5],
        [19_998, 61, -4],
        [19_999, 62, -3],
    ]
    raw["nets"] = [{"name": "bus", "paths": [line + tail, [tail[-1]]]}]
    save(tmp_path / "floorplan.json", raw)
    m, paths, _ = macro_view.payload(tmp_path)
    net = m["nets"][0]
    assert m["vertices"] == 20_007
    assert m["draw_vertices"] == 7
    assert net["paths"] == [[0, 6], [6, 1]]
    assert net["length"] == 20_009 and net["vertical"] == 2
    assert net["high"] == [20_000, 62, -3]
    assert unpack(paths, 3) == list(
        map(tuple, [line[0], line[-1], *tail[1:], tail[-1]])
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"size": [9, 4, 4]},
        {"low": [6, 60, -3]},
        {"high": [5, 64.5, 0]},
        {"low": [False, 61, -2]},
        {"pins": [pin("bad", [2**31, 0, 0])]},
    ],
)
def test_bad_geometry_does_not_silently_wrap(tmp_path, patch):
    save(tmp_path / "abstract.json", macro() | patch)
    with pytest.raises(ValueError):
        macro_view.render(tmp_path)
    assert not (tmp_path / "macro.html").exists()


def test_missing_abstract(tmp_path):
    with pytest.raises(FileNotFoundError, match="floorplan"):
        macro_view.render(tmp_path)
