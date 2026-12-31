"""Public MineChip API, real reusable masters and the loopback catalogue."""

import base64
import hashlib
import json
import shutil
import threading
from http.client import HTTPConnection
from contextlib import closing

import pytest

import minechip
from rededa import formal, masterbook as book, runtime, studio, showcase

STOCK = book.DEFAULT


def test_stock_is_real_rtl_ready():
    records = book.records(STOCK)
    assert {m["kind"] for m in records.values()} == set(book.KINDS)
    assert all(
        len({(m["width"], m["depth"]) for m in records.values() if m["kind"] == k}) >= 2
        for k in book.KINDS
    )
    templates = book.templates()
    assert len(templates) == len(records)
    assert (
        book.bundle_digest(STOCK, records)
        == hashlib.sha256((STOCK / "exports/macros.zip").read_bytes()).hexdigest()
    )
    for m in templates:
        _, source, _ = studio.validate({k: m[k] for k in ("top", "source", "options")})
        assert book.bindings(source) == (STOCK / m["id"],)
        assert (STOCK / "use" / (m["top"] + ".sv")).read_text() == source
    for card in book.artwork():
        assert len(base64.b64decode(card["data"])) == 7 * card["blocks"]
        assert card["files"]["use/" + card["top"] + ".sv"]
        assert sum(card["counts"].values()) == card["blocks"]
        assert not card["counts"].get("redstone_wire")


@pytest.fixture(scope="module")
def custom(tmp_path_factory):
    path = tmp_path_factory.mktemp("masters")
    lib = path / "build" / "memory-pdk"
    specs = [
        minechip.MemorySpec("sram_2r1w", 3, 2, "left3"),
        minechip.MemorySpec("rom", 3, 2, "font3", (2, 1, 3)),
    ]
    # Exercise tampering of the historical proof.smt2 catalogue.
    minechip.generate_library(specs, lib, proof_engine="yosys-z3")
    from rededa import macrogen

    macrogen.bundle(lib)
    cards = book.render(lib, reprove=True)
    assert [c["proof"] for c in cards] == [10, 2]
    return path


@pytest.fixture
def stock_import(tmp_path):
    tmpl = next(m for m in book.templates() if m["id"] == "sram_2r1w_5x3")
    rtl = tmp_path / (tmpl["top"] + ".sv")
    rtl.write_text(tmpl["source"], encoding="utf8")
    stock = book.records(STOCK)[tmpl["id"]]
    manifest = book.checked(STOCK, stock)
    proof = "formal/equivalence.json"
    data = book.local(STOCK / tmpl["id"] / proof, manifest["files"][proof])
    return rtl, stock, formal.engine_for(json.loads(data))


def test_minechip_hard_macro_is_imported(tmp_path, stock_import):
    # Slang binds the existing master. Its default proof engine can differ
    # from the one used to build the local catalogue.
    rtl, stock, engine = stock_import
    result = minechip.build(
        rtl, out=tmp_path / "assembly", offline=True, physical={"effort": "fast"},
        frontend="slang", proof_engine=engine,
    )
    d = result["directory"]
    imported = json.loads((d / "library.json").read_bytes())["masters"][0]
    assert imported["source"] == "imported"
    assert imported["manifest_sha256"] == stock["manifest_sha256"]
    assert formal.engine_for(json.loads((d / "formal/equivalence.json").read_bytes())) == engine
    assert result["closure"]["formal"]["checked_bits"] == 21
    assert result["closure"]["status"] == "LAYOUT_PROVED"
    layout = json.loads((d / "layout.json").read_bytes())
    assert layout["brand"] == "MineChip"
    assert not list(d.glob("*.zip"))
    assert "MineChip" in (d / "index.html").read_text(encoding="utf8")


def test_imported_hard_macro_rejects_conflicting_engine(tmp_path, stock_import):
    rtl, _, engine = stock_import
    other = "yosys-z3" if engine != "yosys-z3" else "redproof-native"
    out = tmp_path / "wrong-engine"
    with pytest.raises(ValueError, match=f"proof engine differs: requested {other}, found {engine}"):
        minechip.build(rtl, out=out, offline=True, frontend="slang", proof_engine=other)
    assert not (out / "signoff.json").exists()


def test_identifiers_do_not_override_explicit_rtl(custom):
    path = custom / "build" / "memory-pdk"
    assert (
        book.bindings("module left3(input a); left3 row(.a(a)); endmodule", path) == ()
    )
    assert book.bindings(
        "module f(input a); left3 bank (.a(a)); font3 table_a(.a(a)); endmodule", path
    ) == (path / "left3", path / "font3")
    assert book.bindings("notleft3 bank(.clk(clk));", path) == ()
    assert book.bindings("module f(input a); integer left3; endmodule", path) == ()
    assert book.templates(custom / "empty") == []


@pytest.mark.parametrize(
    "file",
    ["left3.lib", "abstract.json", "macro.html", "formal/proof.smt2", "manifest.json"],
)
def test_changed_master_cannot_bind(custom, tmp_path, file):
    lib = tmp_path / "bad"
    shutil.copytree(custom / "build/memory-pdk", lib)
    with (lib / "left3" / file).open("ab") as out:
        out.write(b" ")
    with pytest.raises(ValueError, match="changed memory view"):
        book.bindings("left3 x(.clk(clk));", lib)


@pytest.mark.parametrize(
    "field,value",
    [
        ("module", "../x"),
        ("path", "../x"),
        ("depth", True),
        ("width", 0),
        ("kind", "none"),
        ("module", "a/b"),
    ],
)
def test_untrusted_catalogue_is_not_a_path(custom, tmp_path, field, value):
    lib = custom / "build/memory-pdk"
    data = json.loads((lib / "library.json").read_bytes())
    data["masters"][0][field] = value
    (tmp_path / "library.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        book.records(tmp_path)


def test_book_replay_and_xss(custom):
    lib = custom / "build/memory-pdk"
    cards = book.render(lib, check=True)
    cards[0]["name"] = "</script><h1>bad</h1>"
    html = book.page(cards)
    assert "</script><h1>bad</h1>" not in html
    assert "__MEMORY_DB__" not in html and "data:font/woff2;base64" in html


def test_lookups_over_http(custom):
    w = studio.Workspace(custom)

    def get(url):
        with closing(
            HTTPConnection("127.0.0.1", server.server_port, timeout=6)
        ) as conn:
            conn.request("GET", url)
            r = conn.getresponse()
            return r.status, r.headers, r.read()

    with studio.StudioServer(w) as server:
        t = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.03}
        )
        t.start()
        try:
            assert len(json.loads(get("/api/masters")[2])["masters"]) == 2
            r, _, page = get("/memory/index.html")
            assert r == 200 and b"left3" in page and b"MineChip" in page
            r, h, page = get("/memory/left3/macro.html")
            assert r == 200 and "sandbox" in h["Content-Security-Policy"]
            assert get("/memory/left3/fixture.json")[0] == 404
            assert get("/memory/left3/font3.sv")[0] == 404
            assert get("/memory/left3/image.hex")[0] == 404
            assert get("/memory/font3/image.hex")[0] == 200
            assert get("/memory/../rededa/studio.html")[0] == 404
            assert b"left3 bank" in get("/memory/use/chip_left3.sv")[2]
            packet = json.loads(get("/memory/bundle")[2])
            assert (
                base64.b64decode(packet["payload"])
                == get("/memory/exports/macros.zip")[2]
            )
            assert (
                hashlib.sha256(base64.b64decode(packet["payload"])).hexdigest()
                == packet["sha256"]
            )
            assert not w.jobs
        finally:
            server.shutdown()
            t.join()
            w.close()


def test_camera_names_and_capture_binding(tmp_path):
    (tmp_path / "cabinet.png").write_bytes(b"image")
    (tmp_path / "other.png").write_bytes(b"image")
    cap = dict(
        archive_sha256="a",
        status=dict(
            status="PASS",
            saved=[
                {"file": "screenshots\\cabinet.png", "bytes": 5},
                {"file": "other.png", "bytes": 5},
            ],
        ),
    )
    (tmp_path / "photo-capture.json").write_text(json.dumps(cap))
    assert studio.gallery(tmp_path, "/api", "b") == []
    assert studio.gallery(tmp_path, "/api", "a") == [
        {"id": "cabinet", "label": "操作面板", "url": "/api/photos/cabinet"}
    ]
    (tmp_path / "cabinet.png").write_bytes(b"")
    assert not studio.gallery(tmp_path, "/api", "a")


def test_cabinet_title_has_a_guard_band():
    layout = dict(brand="MineChip", console_version=3)
    stage = showcase._Stage((0, 60, -10), (50, 190, 60))
    records = [
        dict(pin=(x, 70, -10), kind="output", facing="north") for x in range(1, 31, 4)
    ]
    showcase._cabinet_title(stage, layout, records)
    assert len(stage.cells) == 31 * 7
    assert all(
        pos[2] == -12 and pos[1] >= 74 and block in showcase.INERT
        for pos, block in stage.cells.items()
    )
    for altered in ({"brand": "legacy"}, {"console_version": 1}):
        st = showcase._Stage(stage.lo, stage.hi)
        showcase._cabinet_title(st, {**layout, **altered}, records)
        assert not st.cells


def test_settings_legacy_and_precedence(monkeypatch):
    monkeypatch.delenv("MINECHIP_INSTANCE", raising=False)
    monkeypatch.setenv("REDSTONEEDA_INSTANCE", "old")
    assert runtime._setting("INSTANCE") == "old"
    monkeypatch.setenv("MINECHIP_INSTANCE", "new")
    assert runtime._setting("INSTANCE") == "new"


def test_parallel_studio_sees_a_live_external_job_without_gaining_authority(tmp_path):
    import os

    w = studio.Workspace(tmp_path)
    key = "s_" + "a" * 24
    path = w.studio / key
    path.mkdir()
    meta = path / "studio.json"
    meta.write_text(json.dumps(dict(top="meter", status="running", action="build")))
    try:
        record = w.project(key)
        assert record["status"] == "running" and not record["canRelease"]
        os.utime(meta, (0, 0))
        assert w.project(key)["status"] == "failed"
    finally:
        w.close()


def test_one_command_masterbook_and_check(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            [dict(kind="rom", module="mask7", depth=3, width=3, words=[1, 4, 7])]
        )
    )
    dest = tmp_path / "lib"
    book.main(["--spec", str(spec), "--out", str(dest)])
    assert (dest / "exports/macros.zip").is_file()
    assert (dest / "use/chip_mask7.sv").is_file()
    book.main(["--out", str(dest), "--check"])
    with pytest.raises(SystemExit):
        book.main(["--spec", str(spec), "--out", str(dest)])
    (dest / "exports/macros.zip").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="invalid memory archive"):
        book.main(["--out", str(dest), "--check"])
