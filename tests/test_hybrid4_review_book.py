"""Bind the offline display to published measurements rather than rounded readouts."""

from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from tools.hybrid4 import acceptance_matrix, review_book as review
from tools.weave3_micro.meter import digest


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
