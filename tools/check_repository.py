"""Check the actual Git index, including nested archives, before publishing MineChip."""

from __future__ import annotations

import argparse
import io
from pathlib import Path, PurePosixPath
import re
import subprocess
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile

from . import distribute

ROOT = Path(__file__).resolve().parents[1]
ROOTS = {"desktop", "src", "tools", "tests", "examples", "benchmarks", "docs"}
TOP_FILES = {
    "README.md",
    "CONTRIBUTING.md",
    "PRODUCT.md",
    "DESIGN.md",
    "THIRD_PARTY_NOTICES.md",
    "LICENSE",
    ".editorconfig",
    ".gitignore",
    ".gitattributes",
    "pyproject.toml",
    "uv.lock",
    "requirements.txt",
    "MineChip.cmd",
    "打开设计台.cmd",
}
LOCAL_ONLY = {"docs/handbook.md", "docs/catalog.md"}
FORBIDDEN = distribute.GAME_FILES | {
    ".mcfunction",
    ".mcr",
    ".exe",
    ".class",
    ".jar",
    ".dll",
    ".7z",
    ".rar",
    ".tar",
    ".gz",
    ".db",
    ".sqlite",
    ".bin",
    ".vvp",
}
MAX_FILE = 32 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024
MACHINE_PATH = re.compile(
    rb"(?i)(?:\b[A-Z]:[\\/]+(?:Users|Project|Program Files)[\\/]+"
    rb"|(?:^|[\s\"'])/(?:Users|home|mnt/[a-z])/[^/\s]+/)"
)
LINK = re.compile(r"!?\[[^\]\n]*\]\(([^)\s]+)\)")


def _validate_name(name: str) -> None:
    parts = name.split("/")
    if (
        not name
        or "\\" in name
        or ":" in name
        or any(part in {"", ".", ".."} or distribute._private(part) for part in parts)
        or PurePosixPath(name).suffix.lower() in FORBIDDEN
    ):
        raise ValueError(f"Local, generated or unsafe file: {name}")


def inspect_file(name: str, data: bytes, *, depth=0) -> int:
    """Scan only bytes, never extract, import or execute a fixture."""
    _validate_name(name)
    if depth == 0:
        path = Path(name)
        if (
            name in LOCAL_ONLY
            or (name not in TOP_FILES and path.parts[0] not in ROOTS)
            or distribute.source_omit(path)
        ):
            raise ValueError(f"Outside the publishable source tree: {name}")
    if len(data) > MAX_FILE:
        raise ValueError(f"Oversized source input: {name}")
    archive = data.startswith((b"PK\x03\x04", b"PK\x05\x06"))
    if archive or name.lower().endswith(".zip"):
        if depth or not archive or not name.lower().endswith(".zip"):
            raise ValueError(f"Nested or disguised archive: {name}")
        with ZipFile(io.BytesIO(data)) as z:
            items = z.infolist()
            if len(items) > 10000 or sum(i.file_size for i in items) > MAX_EXPANDED:
                raise ValueError(f"Oversized fixture: {name}")
            count = 0
            seen = set()
            for info in items:
                member = info.filename.rstrip("/")
                _validate_name(member)
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError(f"Archive contains a link: {name}")
                if member.casefold() in seen or info.file_size > MAX_FILE:
                    raise ValueError(f"Duplicate or oversized member: {name}")
                seen.add(member.casefold())
                if not info.is_dir():
                    count += inspect_file(member, z.read(info), depth=depth + 1)
            return count
    if data.startswith((b"MZ", b"\x7fELF", b"\x1f\x8b", b"SQLite format 3\0")):
        raise ValueError(f"Unexpected binary data: {name}")
    if distribute.SENSITIVE.search(data):
        raise ValueError(f"Possible credential in {name}. Inspect it locally.")
    if (depth or not name.startswith("tests/")) and MACHINE_PATH.search(data):
        raise ValueError(f"Machine-specific path in {name}")
    return 1 if depth else 0


def _check_links(name: str, text: str, paths: set[str]) -> None:
    import posixpath

    prose = re.sub(r"^```.*?^```[ \t]*$", "", text, flags=re.S | re.M)
    for link in LINK.findall(prose):
        raw = unquote(link.split("#", 1)[0])
        if not raw or raw.startswith(("http://", "https://", "mailto:")):
            continue
        dest = posixpath.normpath(posixpath.join(posixpath.dirname(name), raw))
        if dest not in paths and not any(p.startswith(dest + "/") for p in paths):
            raise ValueError(f"Broken local link in {name}: {link}")


def staged(root: Path):
    """Stream the staged blobs, even if the working copy has newer edits."""
    index = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root).decode("utf8")
    records = []
    for row in index.split("\0"):
        if not row:
            continue
        header, name = row.split("\t", 1)
        mode, oid, stage = header.split()
        if mode not in {"100644", "100755"} or stage != "0":
            raise ValueError(f"Unmerged path, submodule or link: {name}")
        records.append((name, oid))
    if not records:
        raise ValueError("The Git index is empty")
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as git:
        try:
            for name, oid in records:
                git.stdin.write(oid.encode("ascii") + b"\n")
                git.stdin.flush()
                received, kind, length = git.stdout.readline().split()
                if kind != b"blob" or received.decode() != oid or int(length) > MAX_FILE:
                    raise ValueError(f"Unexpected object or size: {name}")
                content = git.stdout.read(int(length))
                if len(content) != int(length) or git.stdout.read(1) != b"\n":
                    raise ValueError(f"Truncated Git blob: {name}")
                yield name, content
        finally:
            git.stdin.close()


def audit(root: Path):
    names = set()
    docs = {}
    members = 0
    for name, data in staged(root):
        names.add(name)
        members += inspect_file(name, data)
        if name.endswith(".md"):
            docs[name] = data.decode("utf-8-sig")
    for name, text in docs.items():
        _check_links(name, text, names)
    return len(names), members


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        files, members = audit(ROOT)
    except (BadZipFile, subprocess.CalledProcessError, OSError, ValueError) as exc:
        parser.exit(1, f"FAIL | {exc}\n")
    print(f"PASS | {files} staged files | {members} fixture members | Markdown links checked")


if __name__ == "__main__":
    main()
