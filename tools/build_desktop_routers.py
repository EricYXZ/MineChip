"""Build the two MineChip Windows x64 routing executables without installing a toolchain.

Default mode is offline. On Windows a private Ubuntu WSL process unpacks the
pinned .deb files in a temporary Linux directory and compiles one helper at a
time. Only the project's own C++ sources enter the compiler. No sudo, package
manager installation, registry edits, game client or browser is involved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "build/desktop/router-cache"
NATIVE = ROOT / "src/rededa/native"
ROUTERS = ("channel", "compact")
FORMAT = "minechip/native-win-x64-1"
FLAGS = ("-std=c++17", "-O2", "-s", "-static", "-Wl,--no-insert-timestamp")
# Ubuntu Universe package index. Keep exact archive paths with the sha256 and
# uncompressed download size. These are compiler inputs, never app payloads.
PINS = {
    "g++-mingw-w64-x86-64-posix": (
        "pool/universe/g/gcc-mingw-w64/g++-mingw-w64-x86-64-posix_13.2.0-6ubuntu1+26.1_amd64.deb",
        14701014,
        "52c3613f386e462ae71105d1a0b2a48d866ccb048ad253acff629c5a2291252d",
    ),
    "gcc-mingw-w64-x86-64-posix": (
        "pool/universe/g/gcc-mingw-w64/gcc-mingw-w64-x86-64-posix_13.2.0-6ubuntu1+26.1_amd64.deb",
        35401298,
        "0855fa1d4a618550faac3a3e4352aa3226833b28184ad3c3b496a68a22c4eda2",
    ),
    "gcc-mingw-w64-x86-64-posix-runtime": (
        "pool/universe/g/gcc-mingw-w64/gcc-mingw-w64-x86-64-posix-runtime_13.2.0-6ubuntu1+26.1_amd64.deb",
        14036962,
        "aca6b438e0b55b11cedcf1170a1ee26e7979e34192e34f6e6389e560908a5bfc",
    ),
    "binutils-mingw-w64-x86-64": (
        "pool/universe/b/binutils-mingw-w64/binutils-mingw-w64-x86-64_2.45.90.20260125-1ubuntu1+13.3_amd64.deb",
        3097918,
        "f835050ed5b7fedf8f3242610fda1eb55b5472b72624f9a88de90c610b465552",
    ),
    "gcc-mingw-w64-base": (
        "pool/universe/g/gcc-mingw-w64/gcc-mingw-w64-base_13.2.0-6ubuntu1+26.1_amd64.deb",
        188046,
        "a30c07e807e9874ea93909448c5d6d37f9569ebe60ad32de8e490aad198538a3",
    ),
    "mingw-w64-x86-64-dev": (
        "pool/universe/m/mingw-w64/mingw-w64-x86-64-dev_13.0.0-2ubuntu1_all.deb",
        5292150,
        "da40b9e2ae89d98d44b547a9e4fd01862858edb176bade9f12ad143e7ae7efe4",
    ),
    "mingw-w64-common": (
        "pool/universe/m/mingw-w64/mingw-w64-common_13.0.0-2ubuntu1_all.deb",
        6143818,
        "da9b2cb14134ca0ef3a31302df50295a2dd6fee7aa4fd888b11c6f72f8ab939e",
    ),
}


def _need(ok, why):
    if not ok:
        raise ValueError("desktop routers: " + why)


def _sha(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024**2), b""):
            h.update(chunk)
        return h.hexdigest()


def _linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _asset(cache, package, fetch):
    relative, size, sha = PINS[package]
    file = cache / (package + ".deb")
    if not file.exists():
        _need(
            fetch,
            "missing offline archive " + file.name + " (use --fetch to populate an empty cache)",
        )
        cache.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache, prefix=".ubuntu-") as stage:
            candidate = Path(stage) / file.name
            url = "https://archive.ubuntu.com/ubuntu/" + relative
            with urlopen(url, timeout=60) as response, candidate.open("xb") as out:
                _need(response.geturl() == url, "unexpected archive redirect")
                for chunk in iter(lambda: response.read(1024**2), b""):
                    _need(out.tell() + len(chunk) <= size, "oversized " + file.name)
                    out.write(chunk)
            _need(
                candidate.stat().st_size == size and _sha(candidate) == sha,
                "download mismatch: " + file.name,
            )
            # Publish exclusively. Other builds cannot supply unchecked bytes.
            with candidate.open("rb") as source, file.open("xb") as out:
                shutil.copyfileobj(source, out, 1024**2)
    _need(
        not _linked(file) and file.is_file() and file.stat().st_size == size and _sha(file) == sha,
        "wrong package size or SHA-256: " + file.name,
    )
    return file


def _dependencies(raw):
    names = sorted(re.findall(r"^\s*DLL Name:\s*([^\s]+)\s*$", raw, re.M))
    _need(
        {name.lower() for name in names} == {"kernel32.dll", "msvcrt.dll"},
        "unexpected imports: " + ", ".join(names),
    )
    return names


def _compile_linux():
    """Private Linux worker. The host selects the output via the staging cwd."""
    import platform

    _need(
        sys.platform.startswith("linux") and platform.machine() == "x86_64", "requires Linux x86-64"
    )
    stage = Path.cwd()
    out = stage / "results"
    (out / "licenses").mkdir(parents=True)
    os.nice(15)
    with TemporaryDirectory(prefix="minechip-router-", dir="/tmp") as temp:
        work = Path(temp)
        env = {
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "TZ": "UTC",
            "DPKG_DEB_THREADS_MAX": "1",
            "TMPDIR": str(work),
            "SOURCE_DATE_EPOCH": "0",
        }
        for package in sorted(PINS):
            # Check each copied archive immediately before dpkg sees its data.
            archive = _asset(stage / "packages", package, False)
            subprocess.run(["dpkg-deb", "-x", archive, work], env=env, check=True)
        tools = work / "usr/bin"
        env["PATH"] = str(tools) + ":" + env["PATH"]
        cxx = tools / "x86_64-w64-mingw32-g++-posix"
        objdump = tools / "x86_64-w64-mingw32-objdump"
        for item in ("gcc-mingw-w64-base", "mingw-w64-x86-64-dev"):
            shutil.copyfile(
                work / "usr/share/doc" / item / "copyright",
                out / "licenses" / (item + "-copyright.txt"),
            )
        for name in ("GPL-3", "LGPL-3"):
            shutil.copyfile(
                Path("/usr/share/common-licenses") / name, out / "licenses" / (name + ".txt")
            )
        for name in ROUTERS:
            binary = out / (name + ".exe")
            subprocess.run(
                [cxx, *FLAGS, "-o", binary, f"src/rededa/native/{name}.cpp"], env=env, check=True
            )
            result = subprocess.run(
                [objdump, "-p", binary],
                env=env,
                check=True,
                stdout=subprocess.PIPE,
                text=True,
                encoding="ascii",
                errors="replace",
            )
            print(name, *_dependencies(result.stdout), flush=True)


def _compile(stage, distro):
    # The WSL resolver maps the process cwd itself. No translated filesystem
    # path, dynamic shell string, or user configuration reaches the compiler.
    cmd = ["python3", "-I", "-B", "worker.py", "--worker"]
    if os.name == "nt":
        _need(re.fullmatch(r"[\w.-]+", distro) and not distro.startswith("-"), "invalid WSL distro")
        wsl = shutil.which("wsl.exe")
        _need(wsl, "Ubuntu WSL is required only to build the native helpers")
        cmd = [wsl, "-d", distro, "--", *cmd]
    env = dict(os.environ, WSL_UTF8="1")
    result = subprocess.run(
        cmd,
        cwd=stage,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    _need(result.returncode == 0, "cross-compile failed\n" + result.stdout[-3000:])


def _proof(out, native):
    if __package__:
        from . import package_desktop as publisher
    else:
        import package_desktop as publisher

    _need(not _linked(out) and not _linked(out / "licenses"), "unexpected link in output")
    for name, sha in publisher.CROSS_NOTICES.items():
        file = out / "licenses" / name
        _need(
            file.is_file() and not _linked(file) and _sha(file) == sha, "incorrect license: " + name
        )
    report = {"format": FORMAT}
    for name in ROUTERS:
        binary = out / (name + ".exe")
        source = native / (name + ".cpp")
        _need(
            binary.is_file() and not _linked(binary) and binary.stat().st_size <= 16 * 1024**2,
            "invalid Windows executable: " + name,
        )
        publisher._windows_x64(binary)
        with binary.open("rb") as stream:
            stream.seek(60)
            pe = int.from_bytes(stream.read(4), "little")
            stream.seek(pe + 8)
            _need(stream.read(4) == bytes(4), "unexpected linker timestamp in " + name)
        report[name] = dict(source=_sha(source), binary=_sha(binary))
    return report


def verify(out):
    out = Path(out)
    record = _proof(out, NATIVE)
    file = out / "routers.json"
    _need(
        not _linked(file)
        and file.stat().st_size < 4096
        and json.loads(file.read_bytes()) == record,
        "native source or executable differs from routers.json",
    )
    return record


def build(out, *, cache=CACHE, distro="Ubuntu", fetch=False, compare=None):
    out = Path(out).absolute()
    cache = Path(cache).absolute()
    _need(not out.exists() and not _linked(out), "choose a new output folder")
    _need(
        not cache.resolve().is_relative_to(out.resolve())
        and not out.resolve().is_relative_to(cache.resolve()),
        "keep the output separate from the cache",
    )
    expected = verify(compare) if compare is not None else None
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent, prefix=".routers-") as temp:
        stage = Path(temp)
        shutil.copyfile(__file__, stage / "worker.py")
        (stage / "packages").mkdir()
        native = stage / "src/rededa/native"
        native.mkdir(parents=True)
        for package in sorted(PINS):
            file = _asset(cache, package, fetch)
            shutil.copyfile(file, stage / "packages" / file.name)
        for name in ROUTERS:
            source = NATIVE / (name + ".cpp")
            shutil.copyfile(source, native / source.name)
        _compile(stage, distro)
        candidate = stage / "results"
        record = _proof(candidate, native)
        (candidate / "routers.json").write_bytes(
            (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("ascii")
        )
        _need(verify(candidate) == record, "source changed during build")
        _need(expected is None or expected == record, "rebuild differs from reference")
        _need(not out.exists() and not _linked(out), "output appeared during compilation")
        candidate.rename(out)
    return record


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True, help="new output or --verify target")
    p.add_argument("--cache", type=Path, default=CACHE, help="Ubuntu .deb cache directory")
    p.add_argument("--distro", default="Ubuntu", help="Windows WSL distribution name")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--offline", action="store_true", help="require cached Ubuntu archives (default)"
    )
    mode.add_argument(
        "--fetch", action="store_true", help="download missing archives from archive.ubuntu.com"
    )
    mode.add_argument(
        "--verify",
        action="store_true",
        help="check source, router, amd64 PE and license hashes only",
    )
    p.add_argument(
        "--compare",
        type=Path,
        help="also require a byte-for-byte match to an existing router build",
    )
    args = p.parse_args(argv)
    try:
        if args.verify:
            record = verify(args.out)
            if args.compare:
                _need(record == verify(args.compare), "different reference build")
        else:
            record = build(
                args.out,
                cache=args.cache,
                distro=args.distro,
                fetch=args.fetch,
                compare=args.compare,
            )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        p.exit(1, f"FAIL | {exc}\n")
    print(json.dumps(record, indent=2, sort_keys=True))
    print("PASS |", args.out)


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        _compile_linux()
    else:
        main()
