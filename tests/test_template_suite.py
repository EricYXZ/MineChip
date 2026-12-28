"""Integration tests for the same trusted stock template queue as the UI."""

from contextlib import closing
import json
import shutil

import pytest
from benchmarks.studio import templates
from rededa import studio


@pytest.mark.skipif(
    not shutil.which("yosys"), reason="real template proof requires Yosys"
)
def test_selected_template_compiles_and_detects_drift(tmp_path):
    out = tmp_path / "fresh"
    opts = dict(only=["display64"])
    summary = templates.run(out, build=True, **opts)
    assert summary["count"] == 1 and summary["totals"]["contacts"] == 38
    assert summary["projects"][0]["status"] == "LAYOUT_PROVED"
    assert summary == templates.run(out, build=False, **opts)
    assert not list(out.rglob("studio.json"))
    assert not list(out.rglob("studio-*.log"))
    assert json.loads((out / "templates.json").read_bytes()) == summary
    with pytest.raises(ValueError, match="source differs"):
        with closing(studio.Workspace()) as w:
            # Use the distributed template and independently vary the input.
            entry = next(e for e in w.templates() if e["top"] == "display64")
            templates.check_one(
                {**entry, "source": entry["source"] + "// change\n"}, out / "display64"
            )
    with pytest.raises(ValueError, match="valid verification mode"):
        templates.run(out, build=False, rtl=True, **opts)
    with pytest.raises(FileExistsError):
        templates.run(out, build=True, **opts)


def test_template_target_does_not_replace_jobs(tmp_path):
    src = tmp_path / "job"
    src.mkdir()
    (src / "source.sv").write_text("module top; endmodule")
    (src / "studio.json").write_text("private")
    (src / "studio-build.log").write_text("private")
    with pytest.raises(ValueError):
        templates.save_job(src, src / "other")
    other = tmp_path / "other"
    templates.save_job(src, other)
    assert {p.name for p in other.iterdir()} == {"source.sv"}
    with pytest.raises(ValueError):
        templates.save_job(src, other)


def test_publisher_refuses_incomplete_templates(tmp_path):
    from benchmarks.studio import delivery

    (tmp_path / "build/template-validation").mkdir(parents=True)
    with pytest.raises(ValueError, match="incomplete template"):
        delivery.collect(tmp_path)


def test_companion_gallery_never_replaces_original_catalog(tmp_path, monkeypatch):
    """Independently package a tiny subset of the real current game campaign."""
    import hashlib
    from pathlib import Path
    import zipfile
    from benchmarks.studio import delivery

    root = Path(__file__).resolve().parents[1]
    src = root / "build/template-validation/display64"
    if not (src / "display64.zip").is_file() or not shutil.which("yosys"):
        pytest.skip("optional template release not built")
    old = tmp_path / "index.html"
    old.write_text("main projects")
    (tmp_path / "src/minechip/web").mkdir(parents=True)
    for filename in ("studio.html", "Geist.woff2", "MineChip.woff2"):
        shutil.copyfile(root / "src/minechip/web" / filename, tmp_path / "src/minechip/web" / filename)
    relative = "memory/rom/display64"
    monkeypatch.setattr(studio, "TEMPLATES", (relative,))
    source = Path("examples") / (relative + ".sv")
    (tmp_path / source).parent.mkdir(parents=True)
    shutil.copyfile(root / source, tmp_path / source)
    dst = tmp_path / "build/template-validation/display64"
    shutil.copytree(src, dst)
    jobs, files = delivery.collect(tmp_path)
    assert len(jobs) == 1 and jobs[0].top == "display64"
    assert (
        "templates.html" in files
        and "build/template-validation/display64/display64.zip" in files
    )
    assert "index.html" not in files and old.read_text() == "main projects"
    page = (tmp_path / "templates.html").read_text(encoding="utf8")
    assert (
        "模板实测库" in page
        and "build/template-validation/display64/display64.zip" in page
    )
    assert "build/v2/display64/display64.zip" not in page
    archives = tmp_path / "out"
    delivery.save_world_bundle(archives, jobs)
    h, name = (archives / "SHA256SUMS.txt").read_text().split()
    assert hashlib.sha256((archives / name).read_bytes()).hexdigest() == h
    with zipfile.ZipFile(archives / name) as z:
        assert z.testzip() is None and jobs[0].world + "/level.dat" in z.namelist()
    (tmp_path / source).write_text(
        "module display64(input a,output y); assign y = a; endmodule"
    )
    with pytest.raises(ValueError, match="source differs"):
        delivery.collect(tmp_path)


def test_compare_excludes_unmatched_stimulus_and_detects_wrong_q():
    from benchmarks.studio import compare

    equal = [(("10", "run"), "1", "00"), (("10", "resume"), "1", "01")]
    assert compare.same_trace(equal, equal[:])
    assert not compare.same_trace(equal, equal[1:])
    assert not compare.same_trace(equal, [(("01", "run"), "1", "00"), equal[1]])
    with pytest.raises(ValueError, match="lamp or Q"):
        compare.same_trace(equal, [(equal[0][0], "1", "10"), equal[1]])


def test_compare_has_equal_weight_per_circuit():
    from benchmarks.studio.compare import aggregate

    result = aggregate([(5, 10), (1000, 500), (120, 120)])
    assert (result["n"], result["lower"], result["equal"], result["higher"]) == (
        3,
        1,
        1,
        1,
    )
    assert result["geomean_ratio"] == 1 and result["before"] != result["after"]
    with pytest.raises(ValueError, match="invalid metric"):
        aggregate([(0, 1)])


def test_read_source_only_removes_the_supplied_memory_model(tmp_path):
    from benchmarks.studio.compare import source

    (tmp_path / "input.sv").write_bytes(
        b"module main; endmodule\r\n\r\nmodule m; endmodule\n"
    )
    (tmp_path / "memory-models.v").write_bytes(b"module m; endmodule\r\n")
    assert source(tmp_path) == "module main; endmodule"
    (tmp_path / "memory-models.v").write_bytes(b"module mismatch; endmodule\n")
    with pytest.raises(ValueError, match="suffix"):
        source(tmp_path)
