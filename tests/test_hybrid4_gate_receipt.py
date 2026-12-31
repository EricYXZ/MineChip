"""The offline reader interprets original outcomes without rerunning local programs."""

from pathlib import Path

import pytest

from tools.hybrid4 import gate_receipt as ci, lab_io as io


def _suite(count="2"):
    return (f'<testsuites><testsuite tests="{count}" failures="0" errors="0" skipped="1">'
            '<testcase name="ordinary"/><testcase name="needs historical world">'
            '<skipped message="not installed"/></testcase></testsuite></testsuites>')


def test_reconstructing_junit_does_not_hide_skips(tmp_path):
    f = tmp_path / "tests.xml"
    f.write_text(_suite(), encoding="utf8")
    assert ci._junit(f) == dict(tests=2, failures=0, errors=0, passed=1, skipped=1)
    for damaged in (_suite("3"), _suite().replace('skipped="1"', 'skipped="0"'),
                    _suite().replace("<skipped", "<failure/><skipped")):
        f.write_text(damaged, encoding="utf8")
        with pytest.raises(ValueError):
            ci._junit(f)


@pytest.mark.parametrize("code", [0, 1])
def test_whole_snapshot_is_bound_to_every_raw_log(monkeypatch, tmp_path, code):
    folder = tmp_path / "gates"
    monkeypatch.setenv("PYTEST_ADDOPTS", "--last-failed")
    outputs = iter((
        "All checks passed!",
        "PASS | 33 compiler and interface files checked",
        "PASS | 4 native engine guides | 4 target profiles",
        "PASS | 100 staged files | 1000 fixture members | Markdown links checked",
        "Build succeeded.",
        "PASS | Weave 3 | four 240-edge takes | blind flash | three views",
        "1 passed, 1 skipped in 0.11s",
    ))

    def run(args, *, stdout, **options):
        from types import SimpleNamespace

        stdout.write(next(outputs).encode())
        if "pytest" in args:
            assert "PYTEST_ADDOPTS" not in options["env"]
            target = Path(args[-1].split("=", 1)[1])
            assert target == folder / "pytest.xml"
            target.write_text(_suite(), encoding="utf8")
        return SimpleNamespace(returncode=code if "tools.audit_generality" in args else 0)

    monkeypatch.setattr(ci, "_checkpoint", lambda: dict(base=io.BASE, commit="a"*40, tree="b"*40))
    monkeypatch.setattr(ci.subprocess, "run", run)
    result = ci.record(folder)
    assert result["status"] == ("FAILED" if code else "PASS")
    assert result == ci.verify(folder)
    assert result["pytest"]["skipped"] == 1
    pytest_log = folder / "pytest.txt"
    pytest_log.write_text("1 passed, 1 skipped, 91 deselected", encoding="utf8")
    rows = {k: io.read(folder / (k + ".json")) for k in ci.COMMANDS}
    rows["pytest"]["sha256"] = ci.digest(pytest_log)
    assert ci._summary(folder, rows)["gates"]["pytest"] == "FAILED"
    (folder / "docs.txt").write_text("PASS", encoding="utf8")
    with pytest.raises(ValueError, match="changed command"):
        ci.verify(folder)
