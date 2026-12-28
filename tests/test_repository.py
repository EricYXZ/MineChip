"""Guard the source-only Git boundary, independent of local delivery bundles."""

import io
import subprocess
from zipfile import ZipFile

import pytest

from tools import check_repository as check

PROOF = "examples/board/board-proofs.zip"


def fixture(filename, data):
    output = io.BytesIO()
    with ZipFile(output, "w") as z:
        z.writestr(filename, data)
    return output.getvalue()


@pytest.mark.parametrize(
    "name",
    [
        "dist/MineChip-kit.zip",
        "build/q/rtl.sv",
        "examples/level.dat",
        "src/minechip/lab/saves/test/region/r.0.0.mca",
        "docs/catalog.md",
        "benchmarks/compaction/data/regfile-wall.zip",
        "benchmarks/activity/evidence.zip",
        "examples/credentials.json",
        "src/.env",
        "examples/mystery.jar",
    ],
)
def test_never_publish_local_outputs(name):
    with pytest.raises(ValueError):
        check.inspect_file(name, b"test")


@pytest.mark.parametrize(
    "member",
    [
        "level.dat",
        "save/region/r.0.0.mca",
        "../outside.txt",
        "mods/probe.jar",
        "private/session.lock",
        "world/place.mcfunction",
        "credentials.json",
    ],
)
def test_even_allowed_fixtures_must_be_source_only(member):
    with pytest.raises(ValueError):
        check.inspect_file(PROOF, fixture(member, b"private"))


def test_reject_nested_archives_and_sensitive_values():
    assert check.inspect_file(PROOF, fixture("proof/report.json", b"{}")) == 1
    with pytest.raises(ValueError, match="archive"):
        check.inspect_file(PROOF, fixture("proof/opaque.data", fixture("level.dat", b"fixture")))
    value = b"ghp_" + b"0" * 36
    with pytest.raises(ValueError, match="credential") as error:
        check.inspect_file(PROOF, fixture("proof/raw.txt", value))
    assert value.decode() not in str(error.value)


def test_markdown_links_resolve_in_repository_only():
    check._check_links("docs/a.md", "[source](../src/a.py)", {"src/a.py"})
    with pytest.raises(ValueError, match="Broken local"):
        check._check_links("docs/a.md", "[save](../build/chip/index.html)", {"docs/a.md"})


def test_audit_reads_index_not_the_current_worktree(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    page = tmp_path / "README.md"
    page.write_text("[private](dist/kit.zip)", encoding="utf8")
    git("add", "README.md")
    page.write_text("public", encoding="utf8")
    with pytest.raises(ValueError, match="Broken local"):
        check.audit(tmp_path)
    git("add", "README.md")
    assert check.audit(tmp_path) == (1, 0)
