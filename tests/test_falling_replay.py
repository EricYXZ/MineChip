"""Independent compact-board relation, offline replay, and switch-assistant tests."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import struct
import zlib

import pytest

from examples.falling import compare, generate as cpu, replay


@pytest.fixture()
def camera(tmp_path, request):
    """Tiny synthetic camera receipts, with a pause only in the qualification."""
    from rededa.photo import clocked_plan

    folder = tmp_path / "frames"
    folder.mkdir()
    archive = b"synthetic world identity"
    digest = hashlib.sha256(archive).hexdigest()
    bits = getattr(request, "param", 24)
    top = "serv_well8" if bits == 128 else cpu.TOP
    (tmp_path / f"{top}.zip").write_bytes(archive)
    scene = {"views": {key: [0, 0, 0, 0, 0] for key in ["outputs", "console", "pins"]}}
    scene["capture_size"] = [960, 1080] if bits == 128 else [1280, 800]
    (tmp_path / "showcase.json").write_text(json.dumps(scene))
    obs, expected, trace = {}, [], []
    final = 1 << (bits - 1)
    for i, word in enumerate((0, 1, 1, final, final)):
        lamps = f"{word:0{bits}b}"[::-1]
        rise = 10 + i * 40 + (120 if i >= 3 else 0)
        obs[i] = [word, rise + 32, 0, None]
        expected.append({"q": "00", "out": lamps})
        trace.append(
            f"{i},{'run' if i < 3 else 'resume'},PASS,000000000,{rise},{rise + 32},{lamps},{lamps},00,00"
        )
    (tmp_path / "run-trace.csv").write_text(
        "edge,segment,status,inputs,rise_gt,sample_gt,expected,observed,observed_q,expected_q\n"
        + "\n".join(trace)
    )
    spec = dict(period_gt=40, sampleDelay=32, expected=expected, pauseAfter=3, inputs="000000000")
    closure = dict(
        top=top,
        status="CLOSED",
        game="PASS",
        archive_sha256=digest,
        clock=dict(status="PASS", physical_replay=True, period_gt=40, sample_delay_gt=32, edges=5),
    )
    views = clocked_plan(scene, spec, full=True)
    width, height = views["width"], views["height"]
    (folder / "photo-views.json").write_text(json.dumps(views))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes((1 + (width + 7) // 8) * height)))
        + chunk(b"IEND", b"")
    )
    images, saved = {}, []
    for view in views["views"]:
        name = view["name"] + ".png"
        (folder / name).write_bytes(png)
        images[name] = hashlib.sha256(png).hexdigest()
        edge = view["edge"]
        rec = dict(
            file="screenshots\\" + name,
            bytes=len(png),
            width=width,
            height=height,
            edge=edge,
            elapsed_gt=130,
        )
        if edge:
            rec.update(lamps=expected[edge - 1]["out"], sample_gt=3000 + (edge - 1) * 40 + 32)
        saved.append(rec)
    capture = dict(
        take="photo_012345abcd",
        archive_sha256=digest,
        images=images,
        replay=None,
        status=dict(
            status="PASS",
            detail="saved and decoded all PNG files",
            saved=saved,
            tick=800,
            total_views=len(saved),
        ),
    )

    def check():
        (folder / "photo-capture.json").write_text(json.dumps(capture))
        return replay._capture(
            tmp_path, folder, closure, spec, {"observed": obs}, [f"led[{i}]" for i in range(bits)]
        )

    return capture, folder, check


@pytest.mark.parametrize("camera", [128], indirect=True)
def test_clocked_twin_album_preserves_last_pixel(camera):
    from examples.falling import replay8

    capture, _, check = camera
    metadata, images = check()
    assert [x["led"] for x in metadata["entries"]] == [None, None, 1, 1 << 127, 1 << 127]
    receipt = capture["status"]["saved"][-1]
    assert (receipt["width"], receipt["height"]) == (960, 1080)
    data = replay8.encode_pixels(
        {"top": "serv_well8", "camera": metadata, "embeddedPNG": images, "runs": []}
    )
    html = replay8.render(data)
    assert html.count('type="text/plain" id="photo-') == 5
    assert '"led":"80000000000000000000000000000000"' in html
    assert "余烬双井 · 8×16" in html
    receipt["lamps"] = "0" * 128
    with pytest.raises(ValueError, match="lamp word"):
        check()


def test_camera_independent_timestamps_and_inline_images(camera):
    capture, folder, check = camera
    metadata, images = check()
    assert metadata["firstRiseGT"] == 3000 and len(images) == 5
    assert [x["edge"] for x in metadata["entries"]] == [0, 0, 2, 4, 4]
    page = replay.render({"camera": metadata, "embeddedPNG": images})
    assert page.count('type="text/plain" id="photo-') == 5
    assert str(folder) not in page and "embeddedPNG" not in page
    with pytest.raises(ValueError, match="--game"):
        replay.dataset(frames=folder)


@pytest.mark.parametrize(
    "field,value",
    [("edge", 1), ("sample_gt", 3100), ("lamps", "0" * 24), ("file", "../panel.png"), ("bytes", 1)],
)
def test_camera_rejects_modified_receipt(camera, field, value):
    capture, _, check = camera
    capture["status"]["saved"][2][field] = value
    with pytest.raises(ValueError):
        check()


def test_camera_rejects_archive_or_image_substitution(camera):
    capture, folder, check = camera
    path = folder / "edge-00002.png"
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + b"x")
    with pytest.raises(ValueError, match="SHA-256"):
        check()
    path.write_bytes(raw)
    capture["archive_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="archive"):
        check()


@pytest.mark.parametrize("width", [1, 4])
def test_inductive_board_equivalence(width):
    base, compact = [
        cpu.read_design(cpu.sources(flag), name, parameters={"W": width}, case_style="parallel")
        for flag, name in ((False, cpu.TOP), (True, cpu.COMPACT))
    ]
    result = compare.prove(base, compact, width)
    assert result["checked_endpoints"] == len(base.next_bits) + 24
    assert result["truth_table_matches"] > 0
    assert result["invariant_zero"] == (["remaining[4]", "remaining[5]"] if width == 4 else [])
    # Alter the observed bit, and independently break the reset invariant.
    lamp = "led[3]"
    compact.outputs[lamp] *= -1
    with pytest.raises(ValueError, match="unproved output"):
        compare.prove(base, compact, width)
    if width == 4:
        compact.outputs[lamp] *= -1
        base.next_bits["remaining[4]"] = 1
        with pytest.raises(ValueError, match=r"unproved next\.remaining\[4\]"):
            compare.prove(base, compact, width)


def test_game_flag_needs_a_project():
    with pytest.raises(ValueError, match="requires --project"):
        replay.dataset(game=True)


def test_template_does_not_execute_metadata():
    body = {"revision": "</script><img src=unsafe>&"}
    page = replay.render(body)
    assert "@@DATA@@" not in page
    assert "<img src=unsafe>" not in page
    encoded = page.split('id="data">')[1].split("</script>", 1)[0]
    assert json.loads(encoded) == body
    assert "connect-src 'none'" in page
    assert "SIL Open Font License" in page


@pytest.mark.parametrize("manual", [False, True])
def test_annotates_only_actual_observations(tmp_path, monkeypatch, manual):
    # Emulate one measured poststate and a second RTL-only sample. Scramble
    # both pin orders to catch accidental indexing by probe position.
    pins = [f"led[{i}]" for i in reversed(range(24))]
    q_order = [f"x1[{i}]" for i in reversed(range(32))]
    summary = {"q_order": q_order}
    payload = {"samples": [[0x31, 3, 0x31, 0], [0x31, 2, 0x10, 0]], "observed": {}}
    measured = dict(
        edge="0", tick="181", sample_gt="181", observed=f"{0x31:024b}", observed_q=f"{0x31:032b}"
    )
    monkeypatch.setattr(
        replay.audit, "records", lambda path: [{}, measured, {}] if manual else [measured]
    )
    (tmp_path / "osc.json").write_text("{}")

    def annotate():
        replay._observations(
            tmp_path, payload, summary, manual=manual, pins=pins, q_names=q_order, source="reloaded"
        )

    annotate()
    assert payload["observed"] == {0: [0x31, 181, 0x31, None]}
    measured["observed"] = "0" * 24
    with pytest.raises(ValueError, match="game and CPU"):
        annotate()


@pytest.fixture(scope="module")
def player(tmp_path_factory):
    if any(shutil.which(cmd) is None for cmd in ("iverilog", "vvp")):
        pytest.skip("requires Icarus")
    folder = tmp_path_factory.mktemp("falling-replay")
    data = replay.dataset(compact=True)
    page = folder / "offline.html"
    page.write_text(replay.render(data), encoding="utf8")
    return data, page


def test_measured_rtl_and_no_fake_world_rows(player):
    data, path = player
    boot, edited = data["runs"]
    assert data["top"] == cpu.COMPACT and data["board"] == {}
    assert all(not r["observed"] for r in (boot, edited))
    assert len(boot["samples"]) == 413 and len(edited["samples"]) == 417
    assert boot["samples"][21][0] == 0x31 and edited["samples"][25][0] == 0xC8
    assert boot["fetches"][1][3] == 0x31
    assert boot["rf"][:2] == [[3, 1, 1], [4, 1, 3]]
    assert edited["rf"][:2] == [[7, 1, 8], [8, 1, 12]]
    for run in data["runs"]:
        assert len(run["writes"]) == 12
        assert run["writes"][10][4] and run["writes"][0][3] == run["writes"][-1][3]
    page = path.read_text(encoding="utf8")
    assert "@@" not in page and "<script src=" not in page
    if shutil.which("node"):
        script = page.split("<script>")[-1].split("</script>", 1)[0]
        subprocess.run(["node", "--check"], input=script.encode(), check=True, timeout=15)


def test_browser_controls_and_programming(player):
    """Opt in on machines with a local Chrome. No network or visible window."""
    if os.getenv("MINECHIP_REPLAY_BROWSER") != "1":
        pytest.skip("set MINECHIP_REPLAY_BROWSER=1 for headless player interaction")
    sync = pytest.importorskip("playwright.sync_api")
    data, path = player
    errors = []
    with sync.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900}, offline=True)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(path.resolve().as_uri())
            assert page.locator("#source").inner_text() == "RTL 仿真"
            assert page.locator(".bulb").count() == 24
            assert page.locator(".scene").count() == 12
            assert page.locator("#led").inner_text() == "0x31C400"
            page.locator("#home").click()
            page.locator("#next").click()
            assert page.locator("#at").inner_text() == "2"
            page.locator("#nextWrite").click()
            assert page.locator("#at").inner_text() == "22"
            page.locator("#play").click()
            # Poll the actual counter without inline eval under the offline CSP.
            import re
            sync.expect(page.locator("#at")).to_have_text(re.compile(r"^(?:2[4-9]|[3-9]\d|\d{3,})$"))
            page.locator("#play").click()
            assert page.locator("#playLabel").inner_text() == "播放"
            page.locator("#seek").fill("366")
            assert page.locator("#led").inner_text() == "0x500000"
            page.locator("#patch").click()
            assert page.locator("#led").inner_text() == "0x0000C8"
            page.locator("#custom").click()
            page.locator("#tileA button").first.click()
            assert page.locator("#byteA").inner_text() == "0xC9"
            assert page.locator("#source").inner_text() == "本地预测"
            assert page.locator("#flips").inner_text() == "—"
            with page.expect_download() as download:
                page.locator("#worksheet").click()
            assert "A=0xC9" in Path(download.value.path()).read_text(encoding="utf-8-sig")
            page.locator("#restore").click()
            page.locator("#cpuTab").click()
            page.locator("#seek").fill("26")
            assert page.locator("#led").inner_text() == "0x000031"
            for width in (1440, 768, 390):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert not errors
        finally:
            browser.close()
