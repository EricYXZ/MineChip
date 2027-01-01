"""Bind the offline display to published measurements rather than rounded readouts."""

from copy import deepcopy
from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from tools.hybrid4 import acceptance_matrix, generation_table, published_cpu, published_tables
from tools.hybrid4 import review_book as review
from tools.weave3_micro.meter import digest

REPORT, SUMMARY = generation_table.publication_paths()


def _pair(name="current", *, default=True, grade="PASS", trial="1", fields="abcd"):
    a, b, c, d = (v * 64 for v in fields)
    devices = dict(bare=dict(signoff_sha256=a, archive_sha256=b),
                   package=dict(signoff_sha256=c, archive_sha256=d))
    timing = dict(header=trial * 64, status=grade, receipt_sha256=sha256(trial.encode()).hexdigest())
    return dict(name=name, kit="lab", default=default, top="circuit", role="medium", grade=grade,
                family="microcontroller",
                devices=devices, trials=dict(packaging=timing))


def _catalog(tmp_path, monkeypatch, *pairs):
    ledger = dict(base=review.io.BASE, trials={}, links={p["name"]: p for p in pairs})
    path = tmp_path / "lab.zip"
    with ZipFile(path, "x") as z:
        body = json.dumps(ledger).encode()
        z.writestr("trials.json", body)
        files = {"trials.json": {"sha256": sha256(body).hexdigest()}}
        header = json.dumps(dict(files=files, baseline=review.io.BASE, commit="f"*40)).encode()
        z.writestr("manifest.json", header)
    volume = dict(sha256=digest(path), manifest_sha256=sha256(header).hexdigest(),
                  file=path.name, draft=False, baseline=review.io.BASE, commit="f"*40,
                  bytes=path.stat().st_size, members=2)
    catalog = tmp_path / "player" / "catalog.json"
    catalog.parent.mkdir()
    review.io.freeze(catalog, dict(archives={"lab": volume}), False)
    # These minimal pairs exercise only product identity and history. Crossed
    # timing and release completeness have independent matrix fixtures.
    monkeypatch.setattr(review, "_board", lambda z, ledger, spec, alias, key, files: spec)
    monkeypatch.setattr(acceptance_matrix, "summarize", lambda db: {})
    return catalog


def _product(folder, name, row):
    folder.mkdir(exist_ok=True)
    path = folder / (name + ".zip")
    worlds = review._worlds(row)
    with ZipFile(path, "x") as z:
        z.writestr("manifest.json", json.dumps(dict(format="minechip/two-worlds-1", status="CLOSED",
                                                    base=review.io.BASE, boards=worlds)))
    review.io.freeze(path.with_suffix(".sha256.json"), dict(boards=worlds, sha256=digest(path)), False)


def test_user_labels_cannot_cut_the_embedded_record_short():
    marker = "</script><img src=x onerror=alert(1)>"
    page = review.render({"name": marker}).decode()
    assert marker not in page
    assert "@@FONT@@" not in page and "@@STYLE@@" not in page and "@@SCRIPT@@" not in page
    encoded = page.split('id="data" type="application/json">')[1].split("</script>")[0]
    assert json.loads(encoded) == {"name": marker}
    assert "font/woff2;base64" in page and "data:image/svg+xml;base64" in page
    assert "https://" not in page and "http://" not in page


def test_all_observations_are_recomputed_before_they_become_a_chart(monkeypatch):
    def totals(header, groups):
        return dict(status="REDESIGN", gates={"speed": False},
                    metrics={"sum": sum(r["ticks"] for row in groups for r in row["runs"]
                                        if row["valid"])})

    monkeypatch.setattr(review.chip_lab, "aggregate", totals)
    attempts = []
    header = dict(mode="baseline", orders=["ABBA", "BAAB"], max_attempts=12, max_jitter="1/10")
    for i, order in enumerate(("ABBA", "ABBA", "BAAB")):
        runs = [dict(board=k, elapsed_ns=10, changes=20, neighbor_calls=200, peak=5, clean=i>0,
                     ticks=100, edges=9, take=f"read-{i}-{j}", start_utc="time", end_utc="time",
                     order=j, period_gt=10, chunks=1)
                for j, k in enumerate(order)]
        attempts.append(dict(id=f"{order}-{(2 if i == 1 else 1):03d}",
                             **review.chip_lab.group(order, runs)))
    row = dict(**totals({}, attempts), last_utc="finish", groups=attempts, header_sha256="f")
    first = review._timing(header, row)
    assert len(first["attempts"]) == 3 and first["metrics"]["sum"] == 800
    assert first["status"] == "REDESIGN" and not first["attempts"][0]["valid"]
    attempts[0]["runs"][0]["clean"] = True
    assert not review._timing(header, row)["attempts"][0]["valid"]
    for r in attempts[0]["runs"]:
        r["clean"] = True
    with pytest.raises(ValueError, match="classification"):
        review._timing(header, row)
    attempts[0]["runs"][0]["clean"] = False
    attempts[1]["jitter"]["A"] = 0.11
    with pytest.raises(ValueError, match="jitter"):
        review._timing(header, row)
    attempts[1]["jitter"]["A"] = 0.0
    row["metrics"]["sum"] = 30
    with pytest.raises(ValueError, match="unsubstantiated"):
        review._timing(header, row)


def test_hardware_signoff_does_not_erase_different_measurements():
    matched = {}
    first = _pair("early", default=False)
    review._record(matched, first)
    review._record(matched, dict(first, default=True, name="public"))
    review._record(matched, _pair("later", default=False, trial="2"))
    records = matched[tuple(v * 64 for v in "abcd")]
    assert [r["name"] for r in records] == ["public", "later"]
    assert records[0]["aliases"] == [{"kit": "lab", "name": "early"}]
    assert [r["trials"]["packaging"]["header"] for r in records] == ["1"*64, "2"*64]


@pytest.mark.parametrize("fields", ["ebcd", "aecd", "abed", "abce"])
def test_every_half_of_both_worlds_is_binding(tmp_path, monkeypatch, fields):
    history = _pair("previous", default=False, fields=fields, grade="REDESIGN")
    live = _pair()
    catalog = _catalog(tmp_path, monkeypatch, history, live)
    products = tmp_path / "products"
    _product(products, "now", live)
    report = review.books(catalog, products, require_products=True)
    assert not report["unmatched_products"]
    missing, = report["unmatched_boards"]
    assert missing["name"] == "previous" and missing["grade"] == "REDESIGN"
    assert missing["boards"] == review._worlds(history)
    assert [r["name"] for r in report["boards"] if "product" in r] == ["current"]
    _product(products, "before", history)
    both = review.books(catalog, products, require_products=True)
    assert {r["name"]: r["product"]["file"] for r in both["boards"]} == {
        "current": "now.zip", "previous": "before.zip"}
    assert not both["unmatched_boards"]


def test_no_fallback_to_a_different_world_or_duplicate_zip(tmp_path, monkeypatch):
    pair = _pair()
    catalog = _catalog(tmp_path, monkeypatch, pair)
    products = tmp_path / "products"
    _product(products, "other", _pair(fields="abce"))
    preview = review.books(catalog, products)
    assert preview["unmatched_products"] == ["other.zip"]
    assert preview["unmatched_boards"][0]["name"] == "current"
    with pytest.raises(ValueError, match="lab/current.*other.zip"):
        review.books(catalog, products, require_products=True)
    _product(products, "copy1", pair)
    _product(products, "copy2", pair)
    with pytest.raises(ValueError, match="duplicate product"):
        review.books(catalog, products)


def test_index_rejects_missing_or_malformed_archives():
    worlds = review._worlds(_pair())
    for value in (None, "", "x" * 64, 15, "f" * 63):
        worlds["packaged"]["archive"] = value
        with pytest.raises(ValueError, match="digest"):
            review._world_key(worlds)
    del worlds["packaged"]["archive"]
    with pytest.raises(ValueError, match="digest"):
        review._world_key(worlds)
    del worlds["packaged"]
    with pytest.raises(ValueError, match="pair"):
        review._world_key(worlds)


@pytest.mark.parametrize("mode,side", [("reference", "B"), ("finished", "B"),
                                       ("packaging", "A"), ("packaging", "B"),
                                       ("meter", "A"), ("meter", "B")])
def test_display_rejects_measuring_a_different_closed_world(mode, side):
    releases = _pair()["devices"]
    boards = {"A": releases["bare"], "B": releases["bare" if mode == "reference" else "package"]}
    review._check_meter_worlds(mode, boards, releases)
    boards[side] = dict(boards[side], archive_sha256="9"*64)
    with pytest.raises(ValueError, match="wrong board or world"):
        review._check_meter_worlds(mode, boards, releases)


def test_wrong_trial_digest_cannot_be_displayed(tmp_path):
    with ZipFile(tmp_path / "read.zip", "x") as z:
        z.writestr("run/result.json", b"{}")
    with ZipFile(tmp_path / "read.zip") as z:
        with pytest.raises(ValueError, match="substituted"):
            review._body(z, "run/result.json", "0"*64)
        with pytest.raises(ValueError, match="unsafe"):
            review._body(z, "../other.json", "0"*64)


@pytest.fixture(scope="module")
def measurement():
    """Only the small source-checkout receipts, never a private build directory."""
    directory = published_cpu.DEFAULT
    publication = review.io.read(directory / "summary.json")
    with ZipFile(directory / "take-0.zip") as z:
        package = json.loads(z.read("compile/compile.json"))["packaged"]["package"]
    heads, trials, results = {}, {}, {}
    for n, mode in enumerate(("reference", "packaging", "finished"), 1):
        with ZipFile(directory / f"take-{n}.zip") as z:
            data = z.read(mode + "/result.json")
            header = json.loads(z.read(mode + "/header.json"))
        heads[mode] = header["boards"]
        results[mode] = json.loads(data)
        trials[mode] = dict(review._timing(header, results[mode]), receipt_sha256=sha256(data).hexdigest())
    base, bare, finished = heads["reference"]["A"], heads["reference"]["B"], heads["finished"]["B"]
    geometry = dict(frame=package["frame_blocks"], bare=package["bare"], finished=package["finished"],
                    wired=dict(blocks=package["functional_blocks"], loaded_chunks=finished["chunks"]))
    row = dict(name="cpu", kit="issued", family="rv32", role="full", top=bare["top"], default=True,
               devices={"bare": bare, "package": finished}, trials=trials, geometry=geometry,
               contacts=finished["io_contacts"], pins=[{}]*finished["io_contacts"], y=finished["pin_y"][0],
               identifiers=publication["result"]["identifiers"], repeat=publication["result"]["hash_seeds"][1],
               views=dict.fromkeys(("plan", "side", "elevation")), scale=3.125, shapes=False,
               blind={"status": "PASS", "edges": 40}, grade="REDESIGN",
               _evidence=((base, bare, finished), results))
    return row, publication


def _cpu_report(row):
    head, matrix = generation_table._matrix(published_cpu.REPORT.read_bytes())
    chips, results = row["_evidence"]
    matrix[6][5] = f"{results['reference']['metrics']['B']['hz']:.6f}"
    first = ["| " + " | ".join(cells) + " |" for cells in [head, ["---"] * 7, *matrix]]
    geom = row["geometry"]
    pkg = dict(geom, frame_blocks=geom["frame"], functional_blocks=geom["wired"]["blocks"])
    tables = [first, published_tables.geometry(chips, pkg), published_tables.census(chips),
              *published_tables.timings(results)]
    return "\n\n".join("\n".join(lines) for lines in tables).encode()


def _second(row, *, same_world=False, same_metrics=False):
    older = deepcopy(row)
    older["kit"] = "prior"
    if not same_world:
        older["devices"]["package"].update(signoff_sha256="e"*64, archive_sha256="e"*64)
    if not same_metrics:
        # The older measurement is deliberately faster than the published one.
        older["trials"]["reference"]["metrics"]["B"]["hz"] += 1
    for mode, trial in older["trials"].items():
        trial.update(header=review.io.sha(["old", mode]), receipt_sha256=review.io.sha(["receipt", mode]))
        for group in trial["attempts"]:
            for run in group["rows"]:
                run["take"] = "old-" + run["take"]
    return older


def _editions(tmp_path, monkeypatch, pairs, publication, *, fault=None):
    """Exercise ZIP membership, digest chain, current selection and real matrix counting."""
    monkeypatch.setattr(review, "ROOT", tmp_path)
    by_key = {row["kit"]: row for row in pairs}
    monkeypatch.setattr(review, "_board", lambda z, ledger, spec, alias, key, files: deepcopy(by_key[key]))
    name = REPORT
    volumes = {}
    for key, row in by_key.items():
        archive = tmp_path / (key + ".zip")
        ledger = dict(base=review.io.BASE, trials={}, links={row["name"]: {}})
        bodies = {"trials.json": json.dumps(ledger).encode(), name: _cpu_report(row)}
        if key == "prior":
            if fault == "omit":
                del bodies[name]
            if fault == "stale":
                bodies[name] = _cpu_report(by_key["issued"])
        files = {p: dict(bytes=len(raw), sha256=sha256(raw).hexdigest()) for p, raw in bodies.items()}
        if key == "prior" and fault == "digest":
            files[name]["sha256"] = "a"*64
        header = json.dumps(dict(files=files, baseline=review.io.BASE, commit="a"*40)).encode()
        with ZipFile(archive, "x") as z:
            z.writestr("manifest.json", header)
            for path, value in bodies.items():
                z.writestr(path, value)
        volumes[key] = dict(file=archive.name, draft=False, baseline=review.io.BASE, commit="a"*40,
                            sha256=digest(archive), manifest_sha256=sha256(header).hexdigest(),
                            bytes=archive.stat().st_size, members=1+len(files))
    catalog = tmp_path / "player/catalog.json"
    catalog.parent.mkdir()
    review.io.freeze(catalog, dict(archives=volumes), False)
    report = tmp_path / name
    report.parent.mkdir()
    report.write_bytes(b"# Repository edition\n\n" + _cpu_report(by_key.get("issued", pairs[0])))
    summary = tmp_path / SUMMARY
    summary.parent.mkdir(parents=True)
    review.io.freeze(summary, publication, False)
    return catalog, tmp_path / "products"


@pytest.mark.parametrize("same_world", [False, True])
def test_each_cpu_batch_uses_its_own_receipts_and_report(tmp_path, monkeypatch, measurement, same_world):
    now, publication = measurement
    older = _second(now, same_world=same_world)
    catalog, products = _editions(tmp_path, monkeypatch, [older, now], publication)
    _product(products, "current", now)
    if not same_world:
        with pytest.raises(ValueError, match="missing or unmatched default products"):
            review.books(catalog, products, require_products=True)
        _product(products, "older", older)
    db = review.books(catalog, products, require_products=True)
    selected, prior = db["boards"]
    assert selected["kit"] == "issued" and selected["current"] and not prior["current"]
    assert selected["history"]["repository_report_sha256"] == digest(tmp_path / REPORT)
    assert selected["history"]["summary_sha256"] == digest(tmp_path / SUMMARY)
    assert "repository_report_sha256" not in prior["history"]
    assert prior["history"]["report_sha256"] == sha256(_cpu_report(older)).hexdigest()
    assert prior["grade"] == "REDESIGN" and selected["default"] and prior["default"]
    assert (selected["product"] == prior["product"]) is same_world
    assert all("_evidence" not in row for row in db["boards"])
    summary = db["acceptance"]
    assert summary["disposition"] == "REDESIGN" and summary["default_comparisons"] == 6
    expected = sum(len(t["attempts"]) * 4 for r in (older, now) for t in r["trials"].values())
    assert summary["default_launches"] == expected and summary["scored_launches"] == 48


@pytest.mark.parametrize("fault,reason", [
    ("omit", "archived CPU report"), ("digest", "substituted review data"), ("stale", "raw bare"),
])
def test_historical_report_cannot_fall_back_to_checkout(tmp_path, monkeypatch, measurement, fault, reason):
    now, publication = measurement
    catalog, products = _editions(tmp_path, monkeypatch, [now, _second(now)], publication, fault=fault)
    with pytest.raises(ValueError, match=reason):
        review.books(catalog, products)


def test_matching_product_cannot_replace_missing_current_take(tmp_path, monkeypatch, measurement):
    now, publication = measurement
    older = _second(now, same_world=True)
    catalog, products = _editions(tmp_path, monkeypatch, [older], publication)
    _product(products, "same", now)
    assert not review.books(catalog, products)["boards"][0]["current"]
    with pytest.raises(ValueError, match="missing published CPU measurement"):
        review.books(catalog, products, require_products=True)


def test_ambiguous_current_take_cannot_be_elected_by_order(tmp_path, monkeypatch, measurement):
    now, publication = measurement
    other = _second(now, same_world=True, same_metrics=True)
    catalog, products = _editions(tmp_path, monkeypatch, [now, other], publication)
    _product(products, "same", now)
    with pytest.raises(ValueError, match="ambiguous published CPU measurement"):
        review.books(catalog, products, require_products=True)


def test_release_requires_both_checkout_publications(tmp_path, monkeypatch, measurement):
    now, publication = measurement
    catalog, products = _editions(tmp_path, monkeypatch, [now], publication)
    _product(products, "current", now)
    (tmp_path / REPORT).write_bytes(_cpu_report(_second(now)))
    with pytest.raises(ValueError, match="raw bare"):
        review.books(catalog, products, require_products=True)
    (tmp_path / SUMMARY).unlink()
    with pytest.raises(ValueError, match="missing published CPU summary"):
        review.books(catalog, products, require_products=True)


def test_identical_reissue_remains_one_row_and_keeps_both_volume_sources(tmp_path, monkeypatch, measurement):
    now, publication = measurement
    alias = dict(now, kit="reissue")
    catalog, products = _editions(tmp_path, monkeypatch, [now, alias], publication)
    _product(products, "current", now)
    db = review.books(catalog, products, require_products=True)
    selected, = db["boards"]
    assert set(selected["history"]["sources"]) == {"issued", "reissue"}
    assert selected["aliases"] == [{"name": "cpu", "kit": "reissue"}]
    assert db["acceptance"]["default_comparisons"] == 3
