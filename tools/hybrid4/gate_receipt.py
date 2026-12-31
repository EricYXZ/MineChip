"""Record the complete repository gate sequence for one clean development commit.

Replay checks the original logs and JUnit counts. It never runs a compiler,
starts the game, or treats changed output as a passing check.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree

from minechip.paths import ROOT
from tools.weave3_micro.meter import digest, require
from . import lab_io as io


FORMAT = "minechip/whole-repository-checks-1"
COMMANDS = {
    "ruff": ["python", "-m", "ruff", "check", "."],
    "generality": ["python", "-m", "tools.audit_generality"],
    "docs": ["python", "-m", "tools.check_docs"],
    "repository": ["python", "-m", "tools.check_repository"],
    "desktop": ["dotnet", "build", "desktop/MineChip.Desktop/MineChip.Desktop.csproj",
                "-c", "Release", "--disable-build-servers"],
    "baseline": ["python", "-m", "tools.weave3_replay"],
    "pytest": ["python", "-m", "pytest", "-q", "-rs", "--junitxml=pytest.xml"],
}
PATTERNS = {
    "ruff": r"All checks passed!",
    "generality": r"PASS \| \d+ compiler and interface files checked",
    "docs": r"PASS \| \d+ native engine guides \| \d+ target profiles",
    "repository": r"PASS \| \d+ staged files \| \d+ fixture members \| Markdown links checked",
    "desktop": r"(?:Build succeeded\.|已成功生成。)",
    "baseline": r"PASS \| Weave 3 \| four 240-edge takes \| blind flash \| three views",
}


def _junit(file):
    xml = ElementTree.parse(file).getroot()
    require(xml.tag in {"testsuites", "testsuite"}, "missing test report")
    suites = [xml] if xml.tag == "testsuite" else list(xml.iterfind("testsuite"))
    actual = Counter()
    for suite in suites:
        declared = {k: int(suite.get(k)) for k in ("tests", "errors", "failures", "skipped")}
        records = suite.findall("testcase")
        require(len(records) == declared["tests"], "incomplete JUnit suite")
        evidence = Counter()
        for case in records:
            result = [k for k in ("failure", "error", "skipped") if case.find(k) is not None]
            require(len(result) <= 1, "ambiguous JUnit outcome")
            evidence[result[0] if result else "passed"] += 1
        for kind, key in (("skipped", "skipped"), ("errors", "error"), ("failures", "failure")):
            require(evidence[key] == declared[kind], "inconsistent JUnit test count")
        actual.update(evidence)
    require(actual["passed"] > 0, "no successful test cases")
    return dict(tests=sum(actual.values()), passed=actual["passed"], skipped=actual["skipped"],
                failures=actual["failure"], errors=actual["error"])


def _summary(folder, runs):
    require(list(runs) == list(COMMANDS), "incomplete or reordered gate list")
    summary = {}
    previous = None
    for key, command in COMMANDS.items():
        meta = runs[key]
        file = folder / (key + ".txt")
        require(meta["argv"] == command and digest(file) == meta["sha256"]
                and type(meta["code"]) is int, "changed command or raw console log")
        start, end = (datetime.fromisoformat(meta[field]) for field in ("started", "ended"))
        require(start.tzinfo and end.tzinfo and end >= start and (not previous or previous <= start),
                "overlapping gate records")
        previous = end
        log = file.read_text(encoding="utf-8-sig", errors="replace")
        ok = meta["code"] == 0
        if key != "pytest":
            ok &= bool(re.search(PATTERNS[key], log))
        elif (folder / "pytest.xml").is_file():
            tests = _junit(folder / "pytest.xml")
            require(digest(folder / "pytest.xml") == meta["junit"], "different JUnit evidence")
            ok &= not tests["failures"] and not tests["errors"]
            ok &= re.search(r"\b[1-9][0-9]* deselected\b", log) is None
            ok &= bool(re.search(rf"\b{tests['passed']} passed\b", log))
            if tests["skipped"]:
                ok &= bool(re.search(rf"\b{tests['skipped']} skipped\b", log))
        else:
            ok, tests = False, {}
            require(meta["junit"] is None, "lost JUnit evidence")
        summary[key] = "PASS" if ok else "FAILED"
    return dict(status="PASS" if set(summary.values()) == {"PASS"} else "FAILED",
                gates=summary, pytest=tests)


def _git(*argv):
    return subprocess.check_output(["git", *argv], cwd=ROOT).decode("utf8").strip()


def _checkpoint():
    require(not _git("status", "--porcelain", "--untracked-files=normal"),
            "the CI snapshot must contain every source change")
    current = _git("rev-parse", "HEAD")
    require(_git("merge-base", io.BASE, current) == io.BASE, "wrong signed ancestor")
    return dict(base=io.BASE, commit=current, tree=_git("rev-parse", "HEAD^{tree}"))


def _now():
    return datetime.now(timezone.utc).isoformat()


def record(folder):
    folder = Path(folder).resolve()
    snapshot = _checkpoint()
    folder.mkdir(parents=True, exist_ok=False)
    io.freeze(folder / "source.json", snapshot, False)
    runs = {}
    for key, command in COMMANDS.items():
        args = list(command)
        if args[0] == "python":
            args[0] = sys.executable
        if key == "pytest":
            args[-1] = "--junitxml=" + str(folder / "pytest.xml")
        started = _now()
        print(started, "START", key, flush=True)
        target = folder / (key + ".txt")
        with target.open("xb") as output:
            try:
                env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1", DOTNET_CLI_UI_LANGUAGE="en-US")
                env.pop("PYTEST_ADDOPTS", None)
                completed = subprocess.run(
                    args, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT,
                    env=env, check=False,
                )
                code = completed.returncode
            except OSError as exc:
                output.write((io.public(exc) + "\n").encode("utf8"))
                code = -1
        row = dict(argv=command, code=code, started=started, ended=_now(), sha256=digest(target))
        if key == "pytest":
            xml = folder / "pytest.xml"
            row["junit"] = digest(xml) if xml.is_file() else None
        runs[key] = io.freeze(folder / (key + ".json"), row, False)
        print(row["ended"], "EXIT", key, code, flush=True)
    require(snapshot == _checkpoint(), "source changed under running gates")
    meta = _summary(folder, runs)
    return io.freeze(folder / "result.json", dict(
        format=FORMAT, **snapshot, **meta, source=digest(folder / "source.json"),
        records={key: digest(folder / (key + ".json")) for key in COMMANDS},
    ), False)


def verify(folder):
    folder = Path(folder)
    snapshot = io.read(folder / "source.json")
    require(snapshot["base"] == io.BASE and all(re.fullmatch("[0-9a-f]{40}", snapshot[k])
            for k in ("tree", "commit")), "unbound source checkout")
    runs = {key: io.read(folder / (key + ".json")) for key in COMMANDS}
    meta = _summary(folder, runs)
    return io.freeze(folder / "result.json", dict(
        format=FORMAT, **snapshot, **meta, source=digest(folder / "source.json"),
        records={key: digest(folder / (key + ".json")) for key in COMMANDS},
    ), True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    report = verify(args.folder) if args.replay else record(args.folder)
    print(report["commit"], report["gates"], report["pytest"], flush=True)
    if report["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
