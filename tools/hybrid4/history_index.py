"""Collect raw diagnostic transcripts, including failures and invalid host runs.

These supplementary logs are for provenance. Only the independently replayed
receipts can establish qualification. Preserve a digest of every original
file and keep path-normalized copies separate from the original directory.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re

from tools.weave3_micro.meter import digest, require
from . import lab_io as io


def redact(text):
    text = re.sub(r"(?i)[A-Z]:[\\/]Project[\\/]MineChip(?:-weave4)?(?=[\\/\s'\"]|$)",
                  "<workspace>", text)
    text = re.sub(r"(?i)[A-Z]:[\\/]Users[\\/][^\\/\r\n'\" ]+", "<profile>", text)
    text = re.sub(r"(?i)/(?:home|Users)/[^/\r\n'\" ]+", "<profile>", text)
    return text.replace("\x00", "")


def _decode(content):
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf16")
    for codec in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(codec)
        except UnicodeDecodeError:
            pass
    return content.decode("utf8", errors="replace")


def collect(root, folder, *, prefixes, excluded=()):
    root, folder = Path(root), Path(folder)
    subjects = sorted(p for p in (root / "logs").glob("*.txt") if p.name.startswith(tuple(prefixes)))
    require(subjects and not any(p.is_symlink() for p in subjects), "no regular source transcripts")
    folder.mkdir(parents=True, exist_ok=False)
    copy = folder / "transcripts"
    copy.mkdir()
    rows = {}
    for path in subjects:
        before = digest(path)
        record = dict(original_sha256=before, bytes=path.stat().st_size)
        if path.name in excluded or "external-local" in path.name:
            record["reason"] = "host diagnostics remain local"
        else:
            content = path.read_bytes()
            clean = redact(_decode(content))
            dest = copy / path.name
            with dest.open("xb") as out:
                out.write(clean.encode())
            require(digest(path) == before and len(content) == record["bytes"], "log grew during copy")
            record.update(public_sha256=digest(dest), lines=len(clean.splitlines()))
        rows[path.name] = record
    report = dict(format="minechip/history-copies-1", status="HISTORY", base=io.BASE,
                  prefixes=prefixes, transcripts=rows)
    io.freeze(folder / "result.json", report, False)
    return check(folder)


def check(folder):
    folder = Path(folder)
    report = io.read(folder / "result.json")
    require(report["format"] == "minechip/history-copies-1" and report["base"] == io.BASE
            and report["status"] == "HISTORY" and report["transcripts"], "incorrect history")
    corpus = folder / "transcripts"
    expected = set()
    for name, rec in report["transcripts"].items():
        require(Path(name).name == name and name.endswith(".txt")
                and name.startswith(tuple(report["prefixes"]))
                and re.fullmatch("[a-f0-9]{64}", rec["original_sha256"])
                and type(rec["bytes"]) is int and rec["bytes"] >= 0, "invalid original commitment")
        if "reason" in rec:
            require(rec["reason"] == "host diagnostics remain local"
                    and "public_sha256" not in rec, "wrong disclosure class")
        else:
            expected.add(name)
            p = corpus / name
            require(not p.is_symlink() and digest(p) == rec["public_sha256"]
                    and len(p.read_text(encoding="utf8").splitlines()) == rec["lines"],
                    "changed transcript")
    require(expected == {p.name for p in corpus.iterdir()}, "missing or unregistered log")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--prefixes", nargs="+", required=True)
    parser.add_argument("--exclude", nargs="*", default=[])
    args = parser.parse_args(argv)
    report = collect(args.root, args.folder, prefixes=args.prefixes, excluded=args.exclude)
    print("HISTORY", len(report["transcripts"]), "original commitments")


if __name__ == "__main__":
    main()
