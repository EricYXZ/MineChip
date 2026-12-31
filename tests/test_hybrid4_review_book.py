"""Bind the offline display to published measurements rather than rounded readouts."""

import json

import pytest

from tools.hybrid4 import review_book as review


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
    first = dict(name="early", kit="medium", default=False, trials={"packaging": [1]},
                 devices={"package": {"signoff_sha256": "fingerprint"}})
    review._record(matched, first)
    review._record(matched, dict(first, default=True, name="public"))
    review._record(matched, dict(first, name="later", trials={"packaging": [2]}))
    records = matched["fingerprint"]
    assert [r["name"] for r in records] == ["public", "later"]
    assert records[0]["aliases"] == [{"kit": "medium", "name": "early"}]
    assert [r["trials"]["packaging"] for r in records] == [[1], [2]]


def test_wrong_trial_digest_cannot_be_displayed(tmp_path):
    from zipfile import ZipFile

    with ZipFile(tmp_path / "read.zip", "x") as z:
        z.writestr("run/result.json", b"{}")
    with ZipFile(tmp_path / "read.zip") as z:
        with pytest.raises(ValueError, match="substituted"):
            review._body(z, "run/result.json", "0"*64)
        with pytest.raises(ValueError, match="unsafe"):
            review._body(z, "../other.json", "0"*64)
