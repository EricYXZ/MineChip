"""Read-only Playwright checks of MineChip's archive and local workbench.

Pass --snapshots to keep screenshots. Both paths exercise real project data.
No fabrication request is allowed and no Java process is started.
"""

from __future__ import annotations
import argparse
import csv
import json
from contextlib import contextmanager
from pathlib import Path
import threading
import tempfile
from rededa import studio

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def workbench():
    w = studio.Workspace(ROOT)
    # Do not display or read the user's working projects in release screenshots.
    with (
        tempfile.TemporaryDirectory(prefix="minechip-check-") as tmp,
        studio.StudioServer(w) as server,
    ):
        w.studio = Path(tmp)
        worker = threading.Thread(
            target=server.serve_forever, kwargs=dict(poll_interval=0.05)
        )
        worker.start()
        try:
            yield server.origin + "/"
        finally:
            server.shutdown()
            worker.join()
            w.close()
            assert not w.jobs


def exercise(browser, url, snapshots, *, offline):
    from playwright.sync_api import expect

    p = browser.new_page(
        locale="zh-CN", viewport=dict(width=1440, height=945), accept_downloads=True
    )
    p.set_default_timeout(22000)
    err = []
    p.on("pageerror", lambda e: err.append(str(e)[:220]))
    p.on("console", lambda m: err.append(m.text[:220]) if m.type == "error" else None)

    def guard(route):
        r = route.request
        if r.method != "GET" or (
            r.url.startswith(("http:", "https:"))
            and (offline or not r.url.startswith(url))
        ):
            err.append("unexpected request " + r.method + " " + r.url[:90])
            return route.abort()
        return route.continue_()

    p.route("**/*", guard)

    def see(sel):
        p.locator(sel).first.wait_for()

    def click(sel):
        p.locator(sel).first.click()

    def shot(tag):
        p.wait_for_timeout(260)
        assert p.evaluate("document.documentElement.scrollWidth<=innerWidth"), tag
        if snapshots and (not offline or tag in ("overview", "mobile")):
            name = ("offline-" if offline else "") + tag + ".png"
            p.screenshot(path=str(snapshots / name))

    def select(top):
        click('[data-project="v2_' + top + '"]')
        expect(p.locator("#title")).to_have_text(top)

    def tab(key):
        click("[data-tab=" + key + "]")

    try:
        p.goto(url)
        see("#sample")
        assert p.locator("[data-project^=v2_]").count() == len(
            json.loads((ROOT / "build/v2/catalog.json").read_bytes())
        )
        p.frame_locator("#mini").locator("#model").wait_for()
        assert p.locator("#title").inner_text() == "behavioral_cpu"
        expect(p.locator("#sound")).to_have_attribute("aria-pressed", "false")
        click("#sound")
        expect(p.locator("#sound")).to_have_attribute("aria-pressed", "true")
        click("#sound")
        p.locator("#sample").fill("5")
        expect(p.locator("#bits b")).to_have_text("0x01")
        shot("overview")
        click('[data-act="compareLayouts"]')
        see("#compareScatter")
        project = ROOT / "build/v2/behavioral_cpu"
        rows = studio.search_summary(
            project, json.loads((project / "report.json").read_bytes())
        )["rows"]
        expect(p.locator("#compareRows tr[data-candidate]")).to_have_count(len(rows))
        click('#compareRows tr[data-candidate="2"] button')
        shot("compare")
        click('#compareAxis [data-axis="volume"]')
        p.select_option("#compareFilter", "pareto")
        keep = sum(r["pareto"] for r in rows)
        expect(p.locator("#compareRows tr[data-candidate]")).to_have_count(keep)
        with p.expect_download() as ev:
            click("#compareExport")
        with ev.value.path().open(encoding="utf-8-sig", newline="") as stream:
            assert len(list(csv.DictReader(stream))) == keep
        p.keyboard.press("Escape")
        expect(p.locator("#layoutCompare")).not_to_be_visible()
        for width, height in [
            (1366, 768),
            (1024, 800),
            (768, 920),
            (390, 844),
            (320, 722),
        ]:
            p.set_viewport_size(dict(width=width, height=height))
            shot("mobile" if width == 390 else "screen-" + str(width))
        p.set_viewport_size(dict(width=1440, height=945))
        tab("layout")
        p.frame_locator("#workspace iframe").locator("#model").wait_for()
        shot("layout")
        tab("macro")
        p.frame_locator("#workspace iframe").locator("#diagram").wait_for()
        shot("floorplan")
        tab("memory")
        see("#portActivity")
        shot("coverage")
        tab("signoff")
        see("#clockChart")
        shot("clock")
        assert "278 GT" in p.locator("#workspace").text_content()
        with p.expect_download() as ev:
            click("#saveReceipt")
        assert json.loads(ev.value.path().read_bytes()) == json.loads(
            (ROOT / "build/v2/behavioral_cpu/closure.json").read_bytes()
        )
        tab("pads")
        see("#sprint")
        expect(p.locator("#pinScrub")).to_have_value("5")
        lamp0 = p.locator('#pinRows [data-pin="led[0]"] .padSignal')
        switch = p.locator('#pinRows [data-pin="RUN"] .padSignal')
        expect(lamp0).to_have_attribute("data-bit", "1")
        expect(lamp0).to_have_attribute("data-changed", "1")
        expect(switch).to_have_attribute("data-bit", "1")
        shot("pads")
        p.locator("#pinScrub").fill("92")
        expect(switch).to_have_attribute("data-bit", "0")
        click("[data-act=pinNext]")
        expect(switch).to_have_attribute("data-bit", "1")
        expect(p.locator("#pinStage")).to_contain_text("恢复运行")
        p.locator("#pinScrub").fill("0")
        click("[data-act=viewSample]")
        expect(p.locator("#sample")).to_have_value("0")
        tab("edit")
        see("#code")
        shot("editor")
        assert "module behavioral_cpu" in p.locator("#code").input_value()
        if not offline:
            select("bcd_counter")
            tab("edit")
            p.select_option("#returnPath", "critical")
            expect(p.locator("#wallBudget")).to_be_visible()
            expect(p.locator("#banks")).to_be_hidden()
            p.fill("#wallBudget", "0")
            assert p.locator("#wallBudget").evaluate("e=>e.validity.valid")
            p.fill("#wallBudget", "-1")
            assert not p.locator("#wallBudget").evaluate("e=>e.validity.valid")
            p.fill("#wallBudget", "2")
            p.select_option("#returnPath", "auto")
            expect(p.locator("#wallBudget")).to_be_disabled()
            expect(p.locator("#banks")).to_be_visible()
            p.select_option("#returnPath", "critical")
            expect(p.locator("#wallBudget")).to_have_value("2")
            shot("budget")
        select("digit_history")
        tab("overview")
        see("#sevenSegment")
        with (ROOT / "build/v2/digit_history/run-trace.csv").open(
            encoding="utf-8-sig", newline=""
        ) as stream:
            trace = list(csv.DictReader(stream))
        for i, s in enumerate(trace):
            p.locator("#sample").fill(str(i))
            lit = p.locator("#sevenSegment [data-segment].lit").evaluate_all(
                "items=>items.map(e=>Number(e.dataset.bit))"
            )
            assert sorted(lit) == [k for k, b in enumerate(s["observed"]) if b == "1"]
            if i == 15:
                shot("digit")
        tab("pads")
        expect(p.locator("#sprint code")).to_have_text("/tick sprint 8380")
        select("alu")
        tab("pads")
        see("#pinScrub")
        p.locator("#pinScrub").fill("3")
        expect(p.locator('#pinRows [data-pin="a[0]"] .padSignal')).to_have_attribute(
            "data-bit", "1"
        )
        p.select_option("#pinKind", "high")
        assert p.locator("#pinRows .padSignal").count() >= 1
        assert p.locator('#pinRows .padSignal[data-bit="0"]').count() == 0
        p.set_viewport_size(dict(width=320, height=720))
        shot("pin-mobile")
        p.set_viewport_size(dict(width=1440, height=945))
        select("serv_hybrid")
        tab("pads")
        expect(p.locator("#sprint code")).to_have_text("/tick sprint 40980")
        assert "37 条关键" in p.locator("#workspace").inner_text()
        select("march_bist")
        tab("pads")
        expect(p.locator("#sprint code")).to_have_text("/tick sprint 17124")
        tab("overview")
        see("#sample")
        click('[data-act="photo"]')
        see("#photoOriginal")
        cap = json.loads((ROOT / "build/v2/march_bist/photo-capture.json").read_bytes())
        for index in range(len(cap["images"])):
            path = p.locator("#photoOriginal").get_attribute("href")
            if path.endswith(("/cabinet", "/cabinet.png")):
                see("#photoDeck img")
                p.locator("#photoDeck img").first.evaluate("e=>e.decode()")
                shot("cabinet")
                break
            click('[data-act="photoNext"]')
        else:
            raise AssertionError("missing cabinet camera")
        click("#photoDeck [data-act=pinFrame]")
        expect(p.locator("#sample")).to_have_value(str(cap["replay"]["sample"] - 1))
        expect(p.locator("#bits b")).to_have_text("0xB6")
        expect(p.locator("#evidence [data-mode=manual]")).to_have_attribute(
            "aria-pressed", "true"
        )
        shot("replay")
        tab("pads")
        expect(p.locator("#pinScrub")).to_have_value("97")
        expect(p.locator("#pinRows [data-pin=fault] .padSignal")).to_have_attribute(
            "data-bit", "1"
        )
        click("#padReplay [data-mode=clock]")
        expect(p.locator("#pinScrub")).to_have_value("0")
        expect(p.locator("#pinRows [data-pin=fault] .padSignal")).to_have_attribute(
            "data-bit", "0"
        )
        click("#padReplay [data-mode=manual]")
        expect(p.locator("#pinScrub")).to_have_value("97")
        click("[data-act=pinPrev]")
        expect(p.locator("#pinScrub")).to_have_value("96")
        click("#padReplay [data-act=pinFrame]")
        expect(p.locator("#pinScrub")).to_have_value("97")
        link = p.locator("#memorybook").get_attribute("href")
        if not offline:
            click("#create")
            click("[data-act=memory]")
            see("#memoryKind")
            p.select_option("#memoryKind", "two")
            p.fill("#memoryDepth", "13")
            p.fill("#memoryWidth", "7")
            shot("generator")
            click("#memoryRTL")
            see("#code")
            assert "minechip_sram_2r1w" in p.locator("#code").input_value()
        p.goto(Path(ROOT / link).as_uri() if offline else url.rstrip("/") + link)
        see("#model")
        see("#masters a")
        assert p.locator("#masters a").count() == 15
        shot("library")
        p.fill("#filter", "5×3")
        assert p.locator("#masters a").count() == 4
        click("[data-name=sram_2r1w_5x3]")
        expect(p.locator("#name")).to_have_text("sram_2r1w_5x3")
        with p.expect_download() as ev:
            click("#download")
        assert (
            ev.value.path().read_bytes()
            == (ROOT / "build/memory-pdk/exports/macros.zip").read_bytes()
        )
        if offline:
            with p.expect_download() as ev:
                click("#use")
            assert (
                ev.value.path().read_bytes()
                == (ROOT / "build/memory-pdk/use/chip_sram_2r1w_5x3.sv").read_bytes()
            )
        else:
            click("#use")
            see("#code")
            assert "sram_2r1w_5x3 bank" in p.locator("#code").input_value()
        p.goto(
            (ROOT / "build/pdk/cells/index.html").as_uri()
            if offline
            else url + "cells/index.html"
        )
        see("#image")
        assert p.locator("#image").evaluate(
            "async e=>{await e.decode();return e.naturalWidth>0}"
        )
        shot("cellbook")
        click('#list a[href="#AND2"]')
        expect(p.locator("#name")).to_have_text("AND2")
        assert not err, err
        print(
            "PASS",
            "offline" if offline else "studio",
            len(trace),
            "seven-segment frames",
            flush=True,
        )
    finally:
        p.close()


def galleries(browser, base, *, offline, snapshots=None):
    """Same-design navigation should preserve the original tab and its draft."""
    from playwright.sync_api import expect

    page = browser.new_page(locale="zh-CN", viewport={"width": 1440, "height": 945})
    page.set_default_timeout(22000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:160]))

    def guard(route):
        r = route.request
        local = r.url.startswith(base) if not offline else r.url.startswith("file:")
        if r.method != "GET" or not (local or r.url.startswith(("data:", "blob:"))):
            errors.append(r.method + " " + r.url[:96])
            return route.abort()
        route.continue_()

    page.context.route("**/*", guard)
    try:
        page.goto(base + ("index.html" if offline else "") + "#chip=micro8")
        expect(page.locator("#title")).to_have_text("micro8")
        jump = page.locator("#switchGallery")
        expect(jump).to_be_visible()
        expect(jump).to_have_attribute(
            "href", ("templates.html" if offline else "/templates") + "#chip=micro8"
        )
        with page.expect_popup() as ev:
            jump.click()
        target = ev.value
        target.on("pageerror", lambda e: errors.append(str(e)[:160]))
        expect(target.locator("#title")).to_have_text("micro8")
        target.locator("#sample").wait_for()
        expect(target.locator(".top .path")).to_have_text("模板实测库")
        expect(target.locator("#switchGallery")).to_have_attribute(
            "href", ("index.html" if offline else "/") + "#chip=micro8"
        )
        expect(
            target.locator("[data-project^=" + ("v2_" if offline else "tpl_") + "]")
        ).to_have_count(len(studio.TEMPLATES))
        target.frame_locator("#mini").locator("#model").wait_for()
        if snapshots and not offline:
            target.wait_for_timeout(420)
            target.screenshot(path=str(snapshots / "templates.png"))
        modal = target.locator("#versionCompare")
        target.locator("[data-act=compareVersions]").click()
        expect(modal.locator(".sourceMatch b")).to_have_text("RTL 文本一致")
        expect(modal.locator("a")).to_have_attribute(
            "href", ("index.html" if offline else "/") + "#chip=micro8"
        )
        photos = modal.locator("img")
        expected_images = sum(
            (ROOT / prefix / "micro8/overview.png").is_file()
            for prefix in ("build/v2", "build/template-validation")
        )
        expect(photos).to_have_count(expected_images)
        for frame in photos.all():
            assert frame.evaluate("async e=>{await e.decode();return e.naturalWidth>0}")
        if expected_images == 2:
            # Each gallery may have many cameras. Offer only the intersection.
            names = []
            for folder in ("v2", "template-validation"):
                project = ROOT / "build" / folder / "micro8"
                digest = json.loads((project / "closure.json").read_bytes())[
                    "archive_sha256"
                ]
                names.append(
                    {item["id"] for item in studio.gallery(project, "", digest)}
                )
            choices = names[0] & names[1]
            if len(choices) > 1:
                select = modal.locator("#pairCamera")
                assert (
                    set(select.locator("option").evaluate_all("a=>a.map(x=>x.value)"))
                    == choices
                )
                for camera in ("iso", "pins"):
                    if camera not in choices:
                        continue
                    select.select_option(camera)
                    for image in photos.all():
                        assert image.get_attribute("src").endswith(
                            "/" + camera + (".png" if offline else "")
                        )
                        assert image.evaluate(
                            "async e=>{await e.decode();return e.naturalWidth>0}"
                        )
                select.select_option("overview")
                modal.locator("[data-act=pairPrev]").click()
                expect(select).not_to_have_value("overview")
                modal.locator("[data-act=pairNext]").click()
                expect(select).to_have_value("overview")
                for image in photos.all():
                    assert image.evaluate(
                        "async e=>{await e.decode();return e.naturalWidth>0}"
                    )
            expect(modal.locator(".frameInfo").last).to_contain_text("手动 #76")
        with target.expect_download() as event:
            modal.locator("#versionCSV").click()
        with event.value.path().open(encoding="utf8", newline="") as data:
            rows = list(csv.DictReader(data))
        assert [r["library"] for r in rows] == ["original", "studio"]
        for item, folder in zip(rows, ("v2", "template-validation"), strict=True):
            directory = ROOT / "build" / folder / "micro8"
            receipt = json.loads((directory / "closure.json").read_bytes())
            assert item["archive_sha256"] == receipt["archive_sha256"]
            assert item["same_rtl_text"] == "true"
            assert int(item["period_gt"]) == receipt["clock"]["period_gt"]
            assert [int(item[k]) for k in ("blocks", "volume", "area")] == [
                receipt[k] for k in ("blocks", "volume", "area")
            ]
        if snapshots and not offline:
            target.screenshot(path=str(snapshots / "versions.png"))
        for w in (1440, 1024, 768, 390, 320):
            target.set_viewport_size(dict(width=w, height=800))
            assert modal.evaluate("e=>e.scrollWidth<=e.clientWidth"), w
            assert target.locator(".measureHead").evaluate(
                "e=>e.scrollWidth<=e.clientWidth"
            ), w
            if snapshots and not offline and w == 390:
                target.screenshot(path=str(snapshots / "versions-mobile.png"))
        target.keyboard.press("Escape")
        expect(modal).not_to_be_visible()
        page.locator("[data-act=compareVersions]").click()
        expect(page.locator("#versionCompare .sourceMatch b")).to_have_text(
            "RTL 文本一致"
        )
        page.locator("[data-act=versionClose]").click()
        if "memory/rom/display64" in studio.TEMPLATES:
            page.locator("[data-project=v2_display64]").click()
            expect(page.locator("#title")).to_have_text("display64")
            page.locator("[data-act=compareVersions]").click()
            expect(page.locator("#versionCompare .sourceMatch b")).to_have_text(
                "RTL 文本不同"
            )
            expect(
                page.locator("#versionCompare tr[data-metric=blocks] td").last
            ).to_have_text("—")
            page.keyboard.press("Escape")
        if "reference/serial_stack" in studio.TEMPLATES:
            page.locator("[data-project=v2_stack20]").click()
            expect(page.locator("#title")).to_have_text("serial_stack")
            expect(jump).to_have_attribute(
                "href",
                ("templates.html" if offline else "/templates") + "#chip=serial_stack",
            )
            page.locator("[data-project=v2_serv_hybrid]").click()
            expect(page.locator("#title")).to_have_text("serv_hybrid")
            expect(page.locator("[data-act=compareVersions]")).to_have_count(0)
            expect(jump).to_have_attribute(
                "href", "templates.html" if offline else "/templates"
            )
        for w in (1024, 768, 390, 320):
            target.set_viewport_size(dict(width=w, height=800))
            assert target.evaluate("document.documentElement.scrollWidth<=innerWidth")
        if "macros/rtl/sweep" in studio.TEMPLATES:
            target.set_viewport_size(dict(width=1440, height=945))
            prefix = "v2_" if offline else "tpl_"
            target.locator("[data-project=" + prefix + "sweep]").click()
            expect(target.locator("#title")).to_have_text("sweep")
            target.locator("[data-tab=pads]").click()
            expect(target.locator("#sprint code")).to_have_text("/tick sprint 5524")
            target.locator("[data-project=" + prefix + "micro8]").click()
            expect(target.locator("#title")).to_have_text("micro8")
            target.set_viewport_size(dict(width=320, height=800))
        target.locator(".top [data-act=search]:visible").first.click()
        expect(target.locator("#phoneGallery")).to_be_visible()
        expect(target.locator("#phoneGallery")).to_have_attribute(
            "href", ("index.html" if offline else "/") + "#chip=micro8"
        )
        assert not errors, errors
        print(
            "PASS", "offline" if offline else "studio", "paired libraries", flush=True
        )
    finally:
        page.context.close()


def template_decks(browser, base, *, offline, only=()):
    """Walk every camera, replay link, signal row and cross-version dialog.

    This extended check is for the distribution with both libraries and a
    full Java replay on every current board. It does not load a game client.
    """
    from playwright.sync_api import expect

    page = browser.new_page(locale="zh-CN", viewport={"width": 1440, "height": 945})
    page.set_default_timeout(30000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:160]))
    page.on(
        "console", lambda m: errors.append(m.text[:160]) if m.type == "error" else None
    )

    def guard(route):
        r = route.request
        local = r.url.startswith(base) if not offline else r.url.startswith("file:")
        if r.method != "GET" or not (local or r.url.startswith(("data:", "blob:"))):
            errors.append(r.method + " " + r.url[:96])
            return route.abort()
        route.continue_()

    page.route("**/*", guard)
    prefix = "v2_" if offline else "tpl_"
    gallery = ROOT / "build/template-validation"
    catalog = json.loads((gallery / "catalog.json").read_bytes())
    assert len(catalog) == len(studio.TEMPLATES)
    if only:
        catalog = [row for row in catalog if row["name"] in only]
        assert len(catalog) == len(set(only)), "unknown template"
    seen, pins, pairs = 0, 0, 0

    def deck(folder):
        seal = json.loads((folder / "closure.json").read_bytes())
        return studio.gallery(folder, "", seal["archive_sha256"])

    def open_board(row):
        top = row["name"]
        page.locator("[data-project=" + prefix + top + "]").click()
        expect(page.locator("#title")).to_have_text(top)
        page.locator("#sample").wait_for()
        page.locator("[data-act=photo]").first.click()
        place = gallery / top
        saved = json.loads((place / "photo-capture.json").read_bytes())["replay"]
        shots = deck(place)
        assert len(shots) == row["photos"] > 1
        for n, shot in enumerate(shots, 1):
            if n > 1:
                page.locator("#photoDeck [data-act=photoNext]").click()
            expect(page.locator("#photoLabel")).to_have_text(shot["label"])
            img = page.locator("#photoImage")
            assert img.evaluate("async e=>{await e.decode();return e.naturalWidth>0}")
            href = page.locator("#photoOriginal").get_attribute("href")
            assert href == img.get_attribute("src")
            assert href.endswith(shot["id"] + ".png" if offline else shot["url"])
        page.locator("#photoDeck [data-act=pinFrame]").click()
        expect(page.locator("#sample")).to_have_value(str(saved["sample"] - 1))
        if row["automatic_edges"]:
            expect(page.locator("#evidence [data-mode=manual]")).to_have_attribute(
                "aria-pressed", "true"
            )
        bits = saved["observed"][:8]
        expect(page.locator("#bits b")).to_have_text(
            "0x" + format(int(bits[::-1], 2), "0" + str((len(bits) + 3) // 4) + "X")
        )
        page.locator("[data-act=compareVersions]").click()
        dialog = page.locator("#versionCompare")
        expect(dialog.locator(".sourceMatch b")).to_have_text(
            "RTL 文本不同" if top == "display64" else "RTL 文本一致"
        )
        old = ROOT / "build/v2" / ("stack20" if top == "serial_stack" else top)
        common = {s["id"] for s in shots} & {s["id"] for s in deck(old)}
        assert len(common) > 1
        selector = dialog.locator("#pairCamera")
        assert (
            set(selector.locator("option").evaluate_all("a=>a.map(x=>x.value)"))
            == common
        )
        camera = "pins" if "pins" in common else "iso"
        selector.select_option(camera)
        expect(dialog.locator("img")).to_have_count(2)
        for image in dialog.locator("img").all():
            assert image.evaluate("async e=>{await e.decode();return e.naturalWidth>0}")
            assert image.get_attribute("src").endswith(
                "/" + camera + (".png" if offline else "")
            )
        page.keyboard.press("Escape")
        page.locator("[data-tab=pads]").click()
        expect(page.locator("#pinScrub")).to_have_value(str(saved["sample"] - 1))
        table = page.locator("#pinRows tr")
        expect(table).to_have_count(row["contacts"])
        levels = table.evaluate_all(
            """a=>Object.fromEntries(a.map(r=>[r.dataset.pin,r.querySelector('.padSignal')?.dataset.bit??null]))"""
        )
        plan = (place / "test.txt").read_text(encoding="utf8").splitlines()
        contacts = json.loads((place / "pin-map.json").read_bytes())["pins"]
        for k, key in (("in", "inputs"), ("out", "observed")):
            order = [
                list(map(int, r.split()[1:4])) for r in plan if r.startswith(k + " ")
            ]
            names = {tuple(pin["contact"]): pin["name"] for pin in contacts}
            actual = "".join(levels[names[tuple(point)]] for point in order)
            assert actual == saved[key], (top, key, saved[key], actual)
        return len(shots), len(levels), len(common)

    try:
        page.goto(base + ("templates.html" if offline else "templates"))
        page.locator("#sample").wait_for()
        for i, row in enumerate(catalog, 1):
            print("Checking camera deck", i, row["name"], flush=True)
            n, k, pairs_n = open_board(row)
            seen, pins, pairs = seen + n, pins + k, pairs + pairs_n
            assert not errors, errors
        print(
            "PASS",
            "offline" if offline else "studio",
            len(catalog),
            "boards",
            seen,
            "photos",
            pairs,
            "shared angles",
            pins,
            "pads",
            flush=True,
        )
    finally:
        page.close()


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path)
    parser.add_argument(
        "--all-templates",
        action="store_true",
        help="visit all signed template photos and pin replay points",
    )
    parser.add_argument("--browser", default="chrome")
    parser.add_argument("--mode", choices=["both", "offline", "studio"], default="both")
    args = parser.parse_args()
    if args.snapshots:
        args.snapshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        options = {} if args.browser == "chromium" else {"channel": args.browser}
        browser = pw.chromium.launch(
            headless=True, args=["--enable-unsafe-swiftshader"], **options
        )
        try:
            if args.mode != "studio":
                exercise(
                    browser,
                    (ROOT / "index.html").as_uri(),
                    args.snapshots,
                    offline=True,
                )
                if (ROOT / "templates.html").is_file():
                    galleries(
                        browser,
                        ROOT.as_uri() + "/",
                        offline=True,
                        snapshots=args.snapshots,
                    )
                if args.all_templates:
                    template_decks(browser, ROOT.as_uri() + "/", offline=True)
            if args.mode != "offline":
                with workbench() as url:
                    exercise(browser, url, args.snapshots, offline=False)
                    if (ROOT / "templates.html").is_file():
                        galleries(browser, url, offline=False, snapshots=args.snapshots)
                    if args.all_templates:
                        template_decks(browser, url, offline=False)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
