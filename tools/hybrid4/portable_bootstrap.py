"""Isolated launcher shipped inside the Windows evidence player. Standard library only."""

from __future__ import annotations

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

FORMAT = "minechip/hybrid-player-1"


def need(test, reason):
    if not test:
        raise ValueError(reason)


def _member(name):
    parts = PurePosixPath(name).parts
    need(name and not PureWindowsPath(name).drive and not name.startswith("/")
         and "\\" not in name and ":" not in name and name == "/".join(parts)
         and all(part not in ("", ".", "..") and not part.endswith((".", " "))
                 and part.split(".")[0].upper() not in {"CON", "NUL", "PRN", "AUX",
                     *{f"COM{i}" for i in range(1, 10)}, *{f"LPT{i}" for i in range(1, 10)}}
                 for part in parts), "invalid evidence name")
    return name


def _source(home, name):
    need(Path(name).name == name and name.endswith(".zip") and _member(name) == name,
         "invalid evidence filename")
    files = (home / name, home.parent / name, home / "evidence" / name)
    valid = [p for p in files if p.is_file() and not p.is_symlink()]
    need(len(valid) == 1, f"Keep one copy of {name} beside this player")
    return valid[0]


def _units(path):
    return len(str(path).encode("utf-16-le")) // 2


def _preflight(root, names):
    """Try real path creation on the chosen volume, including non-BMP filenames.

    Some Windows hosts support ordinary long paths, others do not. Probe the
    longest leaf, longest directory and longest component before expanding a
    multi-GB collection. Only operate on validated paths in the new temp tree.
    """
    root = root.resolve()
    entries = [PurePosixPath(_member(n)) for n in names]
    require_empty = root.is_dir() and not any(root.iterdir())
    need(require_empty and entries, "Path preflight requires an empty private directory")
    probes = dict.fromkeys((
        max(entries, key=_units), max(entries, key=lambda n: _units(n.parent)),
        max(entries, key=lambda n: max(map(_units, n.parts))),
    ))
    for item in probes:
        path = root.joinpath(*item.parts)
        need(path.is_relative_to(root), "Unsafe path during extraction preflight")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb"):
                pass
            path.unlink()
            parent = path.parent
            while parent != root:
                parent.rmdir()
                parent = parent.parent
        except OSError as error:
            raise ValueError(
                f"Cannot create a {_units(path)}-unit path. "
                "Choose a short writable directory with --work-dir."
            ) from error


def unpack(source, spec, target=None):
    """Inspect and read the exact same open file, bound to the issued catalogue."""
    with Path(source).open("rb") as stream:
        need(file_digest(stream, "sha256").hexdigest() == spec["sha256"],
             "Archive SHA-256 differs from the issued file")
        stream.seek(0)
        with ZipFile(stream) as archive:
            info = archive.infolist()
            names = [_member(row.filename) for row in info]
            need(len(names) == len({n.casefold() for n in names}) == spec["members"]
                 and all((row.external_attr >> 16) & 0o170000 == 0o100000 for row in info)
                 and sum(row.file_size for row in info) == spec["expanded"],
                 "Unrecognized files in evidence archive")
            raw = archive.read("manifest.json")
            need(sha256(raw).hexdigest() == spec["manifest_sha256"], "Wrong manifest")
            table = json.loads(raw)
            need(table["format"] == "minechip/hybrid-evidence-1"
                 and table["commit"] == spec["commit"] and table["baseline"] == spec["baseline"]
                 and set(names) == {"manifest.json", *table["files"]} and "replay.py" in table["files"],
                 "Unexpected release or inventory")
            if target is not None:
                _preflight(target, names)
            for entry in info:
                key = entry.filename
                with archive.open(entry) as reader:
                    if target is None:
                        check = file_digest(reader, "sha256").hexdigest()
                    else:
                        path = target / key
                        need(path.resolve().is_relative_to(target.resolve()), "Unsafe member")
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with path.open("xb") as output:
                            shutil.copyfileobj(reader, output, length=1024*1024)
                        with path.open("rb") as saved:
                            check = file_digest(saved, "sha256").hexdigest()
                if key != "manifest.json":
                    need(table["files"][key] == dict(bytes=entry.file_size, sha256=check),
                         "Incorrect contents of " + key)
    return len(info)


def execute(home, spec, *, checks_only=False, cases=(), work_dir=None):
    source = _source(home, spec["file"])
    print(f"Checking {source.name} / {spec['commit'][:12]}", flush=True)
    if checks_only:
        print("Verified", unpack(source, spec), "members", flush=True)
        return
    if work_dir is not None:
        work_dir = Path(work_dir).resolve()
        need(work_dir.is_dir(), "Choose an existing working directory with --work-dir")
    with TemporaryDirectory(prefix="w4-", dir=work_dir) as tmp:
        run = Path(tmp).resolve()
        need(shutil.disk_usage(run).free >= spec["expanded"] + 512 * 1024**2,
             "Insufficient space in the temporary directory. Use --work-dir on a larger volume.")
        print("Verified", unpack(source, spec, run), "members", flush=True)
        command = [sys.executable, "-I", "-B", "-X", "utf8", "-u", str(run / "replay.py")]
        for case in cases:
            command.extend(["--case", case])
        # Keep temporary proof material on the same volume, outside the
        # extracted manifest. Unrelated files in work_dir are never touched.
        with TemporaryDirectory(prefix="w4t-", dir=run.parent) as scratch:
            child = dict(os.environ, TMPDIR=scratch, TEMP=scratch, TMP=scratch)
            subprocess.run(command, check=True, cwd=run, env=child)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("kit", nargs="*")
    parser.add_argument("--integrity-only", action="store_true")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--work-dir", type=Path, help="existing writable parent for temporary files")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    home = Path(__file__).resolve().parent
    catalog = json.loads((home / "catalog.json").read_bytes())
    need(catalog["format"] == FORMAT and catalog["archives"], "No signed inputs")
    entries = catalog["archives"]
    if args.list:
        for key, row in entries.items():
            print(key, row["file"], row["sha256"], "cases", ", ".join(row["cases"]))
        return
    chosen = args.kit or list(entries)
    need(len(set(chosen)) == len(chosen) and set(chosen) <= entries.keys(),
         "Unknown or duplicate kit. Use --list")
    need(not args.case or (not args.integrity_only and len(chosen) == 1
                           and set(args.case) <= set(entries[chosen[0]]["cases"])),
         "A case must belong to exactly one selected kit")
    for key in chosen:
        execute(home, entries[key], checks_only=args.integrity_only, cases=args.case,
                work_dir=args.work_dir)
    print("All selected archives checked." if args.integrity_only
          else "All requested verdicts reproduced.", flush=True)


if __name__ == "__main__":
    main()
