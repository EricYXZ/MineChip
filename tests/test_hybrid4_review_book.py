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
    for i, order in enumerate(("ABBA", "ABBA", "BAAB")):
        runs = [dict(board=k, elapsed_ns=10, changes=20, neighbor_calls=200, peak=5, clean=i>0,
                     ticks=j+1, edges=9, take=f"read-{i}-{j}", start_utc="time", end_utc="time")
                for j, k in enumerate(order)]
        attempts.append(dict(id=str(i), valid=i>0, runs=runs, jitter={"A": .02, "B": .03}))
    row = dict(**totals({}, attempts), last_utc="finish", groups=attempts, header_sha256="f")
    first = review._timing({"mode": "baseline"}, row)
    assert len(first["attempts"]) == 3 and first["metrics"]["sum"] == 20
    assert first["status"] == "REDESIGN" and not first["attempts"][0]["valid"]
    row["metrics"]["sum"] = 30
    with pytest.raises(ValueError, match="unsubstantiated"):
        review._timing({"mode": "baseline"}, row)


def test_wrong_trial_digest_cannot_be_displayed(tmp_path):
    from zipfile import ZipFile

    with ZipFile(tmp_path / "read.zip", "x") as z:
        z.writestr("run/result.json", b"{}")
    with ZipFile(tmp_path / "read.zip") as z:
        with pytest.raises(ValueError, match="substituted"):
            review._body(z, "run/result.json", "0"*64)
        with pytest.raises(ValueError, match="unsafe"):
            review._body(z, "../other.json", "0"*64)
