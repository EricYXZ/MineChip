from pathlib import Path
from shutil import copyfile

from tools.check_docs import CURRENT, check


def test_current_guides_and_negative_examples(tmp_path):
    assert not check()
    docs = tmp_path / "docs"
    docs.mkdir()
    for name in (*CURRENT, "implementation"):
        source = Path(__file__).resolve().parents[1] / "docs" / f"{name}.md"
        copyfile(source, docs / source.name)
    with (docs / "cells.md").open("a", encoding="utf8") as f:
        f.write("\n默认需要 Yosys。\n")
    (docs / "implementation.md").write_text("", encoding="utf8")
    issues = check(tmp_path)
    assert any("cells.md:" in e for e in issues)
    assert any("Java 1.20.4" in e for e in issues)
