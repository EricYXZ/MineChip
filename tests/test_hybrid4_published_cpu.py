"""A checkout can recheck the reported observations without installing Java."""

from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from tools.hybrid4 import published_cpu as pub


def test_issued_cpu_summary_recalculates_negative_dispositions_and_both_flashes():
    data = pub.verify(pub.DEFAULT)
    assert data["identifiers"] == 247 and len(set(data["hash_seeds"])) == 2
    assert data["closure"] == ["CLOSED"]*3 and data["blind"] == [40, 40]
    assert data["loaded"] == [144, 147, 147]
    assert len(set(data["boards"])) == 3
    assert set(data["comparisons"]) == {"reference", "packaging", "finished"}
    for key, value in data["comparisons"].items():
        assert len(value["scored"]) == 2
        assert value["scored"][0].startswith("ABBA-") and value["scored"][1].startswith("BAAB-")
        assert all(s["worst_jitter"] <= .1 and s["edges"] == 960 for s in value["metrics"].values())
        if key != "packaging":
            assert value["status"] == "REDESIGN" and not value["gates"]["block_target"]
    assert data["comparisons"]["reference"]["metrics"]["B"]["calls_per_cycle"] > 521770


def test_current_paths_are_real_fixtures_not_installation_assets():
    from tools import check_repository

    for item in pub.VOLUMES:
        path = pub.DEFAULT / item
        count = check_repository.inspect_file(path.relative_to(pub.ROOT).as_posix(), path.read_bytes())
        assert count > 0


@pytest.mark.parametrize("label", ["同一口径", "经新检查器核验", "终版对照", "终版裁决"])
def test_printed_totals_cannot_be_replaced_by_an_earlier_batch(label):
    lines = pub.REPORT.read_text("utf-8").splitlines()
    i, = [n for n, line in enumerate(lines) if line.startswith("| " + label + " |")]
    lines[i + 2] += " **"
    chips, values = [], {}
    for n, key in enumerate(pub.physical_delta.COMPARISONS, 1):
        with ZipFile(pub.DEFAULT / f"take-{n}.zip") as archive:
            data = json.loads(archive.read(key + "/header.json"))["boards"]
            if key == "reference":
                chips.extend([data["A"], data["B"]])
            elif key == "packaging":
                chips.append(data["B"])
            values[key] = json.loads(archive.read(key + "/result.json"))
    with ZipFile(pub.DEFAULT / "take-0.zip") as archive:
        package = json.loads(archive.read("compile/compile.json"))["packaged"]["package"]
    with pytest.raises(ValueError, match="observations differ"):
        pub.published_tables.check("\n".join(lines).encode("utf-8"), chips, package, values)


@pytest.mark.parametrize("change", ["activity", "clean", "world", "stream", "raw", "group"])
def test_actual_cpu_take_cannot_be_relabelled_or_credited_twice(change):
    with ZipFile(pub.DEFAULT / "take-1.zip") as bundle:
        report = json.loads(bundle.read("reference/result.json"))
        group = report["groups"][0]
        row = group["runs"][0]
        where = "reference/" + group["id"] + "/0" + row["board"] + "/"
        if change == "activity":
            row["neighbor_calls"] += 1
        elif change == "clean":
            row["clean"] = not row["clean"]
        elif change == "world":
            row["source_sha256"] = "a"*64
        elif change == "stream":
            row["sha256"] = "a"*64
        elif change == "raw":
            row["files"]["raw.json"] = group["runs"][1]["files"]["raw.json"]
        else:
            row["take"] = group["runs"][-1]["take"]
        with pytest.raises(ValueError):
            pub._activity(pub.Reader(bundle.read), where, row)


def test_summary_protects_the_original_bytes_and_rejects_path_aliases():
    files = {"a.json": b"{}"}
    reader = pub.Reader(files.__getitem__)
    assert reader.read("a.json", sha256(b"{}").hexdigest()) == {}
    files["a.json"] = b"{ }"
    with pytest.raises(ValueError, match="changed CPU"):
        reader.read("a.json")
    for bad in ("../a.json", "/a.json", "alias//a.json", "alias:a.json"):
        with pytest.raises(ValueError, match="unsafe"):
            reader.read(bad)
