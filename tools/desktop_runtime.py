"""Build MineChip's private Windows x64 CPython runtime from verified archives.

Run from a checkout. The first build fills a cache under build/desktop, and
--offline makes all subsequent builds local. No package code or installer is
executed. Ship the resulting directory as runtime/python next to runtime/Code.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
from tempfile import TemporaryDirectory
import tomllib
from urllib.parse import urlsplit
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "build" / "desktop" / "cache"
VERSION = "3.14.11"
EMBED = f"python-{VERSION}-embed-amd64.zip"
BASE = f"https://www.python.org/ftp/python/{VERSION}/"
# https://www.python.org/downloads/release/python-31411/ and the matching PSF SBOM
PYTHON_SHA = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
SPDX_SHA = "7183fc1df472e219e802993ea8d0bd71349e9abda58e4af4cee200f8d4c5b40a"
PACKAGES = {"numpy": "2.5.5", "nbtlib": "2.0.4", "lz4": "4.4.5", "xxhash": "4.1.0"}
# Do not import site, read a user's PYTHONPATH, or import from the current RTL project.
SEARCH_PATH = b"python314.zip\r\n.\r\nLib/site-packages\r\n../Code/src\r\n../Code\r\n"
FORMAT = "minechip/desktop-runtime-1"
MAX_DOWNLOAD = 32 * 1024**2
LICENSES = {
    "CPython-license.rst": (
        "python/cpython/v3.14.11/Doc/license.rst",
        "8a7329b25131f64b2bea284155f0824876b1af9f4a2f970e6335751d97dfa6dd",
    ),
    "bzip2-LICENSE": (
        "python/cpython-source-deps/bzip2-1.0.8/LICENSE",
        "c6dbbf828498be844a89eaa3b84adbab3199e342eb5cb2ed2f0d4ba7ec0f38a3",
    ),
    "zstd-LICENSE": (
        "python/cpython-source-deps/zstd-1.6.0/LICENSE",
        "7055266497633c9025b777c78eb7235af13922117480ed5c674677adc381c9d8",
    ),
    "zlib-ng-LICENSE.md": (
        "python/cpython-source-deps/zlib-ng-2.2.5/LICENSE.md",
        "6c9f0d975b41afaa34d22f55bb8986ce69e5cb7ad327cb2b28820cd425edf5ee",
    ),
    "xz-COPYING": (
        "python/cpython-source-deps/xz-5.2.5/COPYING",
        "bcb02973ef6e87ea73d331b3a80df7748407f17efdb784b61b47e0e610d3bb5c",
    ),
    "mpdecimal-COPYRIGHT.txt": (
        "python/cpython-source-deps/mpdecimal-4.0.0/COPYRIGHT.txt",
        "2713324211652ce4a60e6e21e54f9dc3004299e591b0933a352f1a89c5fb53c2",
    ),
    "hacl-star-LICENSE": (
        "hacl-star/hacl-star/8ba599b2f6c9701b3dc961db895b0856a2210f76/LICENSE",
        "c5accbbd8546e94c34aed24afe689a617627d18eed5a6c48277e48db57c23851",
    ),
    "libexpat-COPYING": (
        "libexpat/libexpat/R_2_11_0/expat/COPYING",
        "31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87",
    ),
}


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    sha256: str


def _require(condition, detail):
    if not condition:
        raise ValueError("desktop runtime: " + detail)


def sources(lock):
    yield Source(EMBED, BASE + EMBED, PYTHON_SHA)
    spdx = EMBED + ".spdx.json"
    yield Source(spdx, BASE + spdx, SPDX_SHA)
    for name, (path, signature) in LICENSES.items():
        yield Source(name, "https://raw.githubusercontent.com/" + path, signature)
    packages = tomllib.loads(Path(lock).read_text(encoding="utf8"))["package"]
    app = next((p for p in packages if p["name"] == "minechip"), None)
    _require(
        app is not None and {p["name"] for p in app["dependencies"]} == set(PACKAGES),
        "check the wheel list against the application dependencies",
    )
    for name, version in PACKAGES.items():
        pkg = next((p for p in packages if p["name"] == name and p["version"] == version), None)
        _require(pkg is not None, "update the runtime pin for " + name)
        compatible = ("cp314-cp314-win_amd64.whl", "py3-none-any.whl")
        records = [w for w in pkg["wheels"] if w["url"].endswith(compatible)]
        _require(len(records) == 1, "expected one x64 wheel for " + name)
        if name in ("lz4", "xxhash"):
            # The bundled C library attribution is in the source archive.
            records.append(pkg["sdist"])
        for record in records:
            url = record["url"]
            file = url.rsplit("/", 1)[-1]
            _require(
                url.startswith("https://files.pythonhosted.org/packages/")
                and file.startswith(f"{name}-{version}")
                and re.fullmatch(r"sha256:[a-f0-9]{64}", record["hash"]),
                "unexpected PyPI record",
            )
            yield Source(file, url, record["hash"][7:])


def _hash(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _source(cache, source, offline):
    _require(
        re.fullmatch(r"[\w.-]+", source.name) and source.name not in (".", ".."), "bad cache name"
    )
    file = cache / source.name
    if not file.exists():
        _require(not offline, "missing from offline cache: " + file.name)
        host = urlsplit(source.url)
        _require(
            host.scheme == "https"
            and host.netloc
            in {"www.python.org", "raw.githubusercontent.com", "files.pythonhosted.org"},
            "unexpected package origin",
        )
        with TemporaryDirectory(dir=cache) as tmp:
            local = Path(tmp) / source.name
            with urlopen(source.url, timeout=45) as response, local.open("xb") as output:
                _require(response.geturl() == source.url, "unexpected redirect")
                for data in iter(lambda: response.read(1024**2), b""):
                    _require(output.tell() + len(data) <= MAX_DOWNLOAD, "download too large")
                    output.write(data)
            _require(_hash(local) == source.sha256, "download checksum mismatch: " + source.name)
            local.replace(file)
    _require(
        not file.is_symlink()
        and file.is_file()
        and file.stat().st_size <= MAX_DOWNLOAD
        and _hash(file) == source.sha256,
        "cache checksum mismatch: " + source.name,
    )
    return file


def _extract(archive, destination, *, wheel=False):
    """Extract only a checksum-approved CPython package or pure wheel layout."""
    with ZipFile(archive) as z:
        _require(
            sum(s.file_size for s in z.infolist()) <= 128 * 1024**2, "unpacked archive too large"
        )
        names = set()
        for entry in z.infolist():
            name = entry.filename.rstrip("/")
            rel = PurePosixPath(name)
            _require(
                name
                and entry.orig_filename == entry.filename
                and name == rel.as_posix()
                and not rel.is_absolute()
                and all(
                    p not in {".", ".."}
                    and p.rstrip(". ") == p
                    and not re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", p, re.I)
                    for p in name.split("/")
                )
                and not re.search(r"[:\\]", name)
                and entry.external_attr >> 28 != 10
                and name.casefold() not in names,
                "unsafe package member: " + name,
            )
            names.add(name.casefold())
            if entry.is_dir():
                continue
            if wheel:
                _require(
                    not rel.parts[0].lower().endswith(".data")
                    and rel.suffix.lower() not in (".exe", ".pth"),
                    "wheel requires an installer",
                )
                # Preserve the wheel metadata and notices, including embedded library licenses.
                if rel.parts[0] == "numpy" and (
                    "tests" in rel.parts or rel.suffix in {".pyi", ".pxd"}
                ):
                    continue
                if rel.name == "RECORD" and rel.parts[0].endswith(".dist-info"):
                    continue
            elif name in {"pythonw.exe", "python.cat", "python314._pth"}:
                continue
            target = destination / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(entry) as source, target.open("xb") as stream:
                shutil.copyfileobj(source, stream)


def _native_notices(archive, licenses):
    """Read license comments from the exact native sources without unpacking tar paths."""
    prefix = archive.name.removesuffix(".tar.gz") + "/"
    if prefix.startswith("lz4-"):
        notices = ["lz4libs/" + name for name in ("lz4.c", "lz4frame.c", "lz4hc.c", "xxhash.c")]
    else:
        notices = ["deps/xxhash/LICENSE", "deps/xxhash/xxhash.h"]
    with tarfile.open(archive, mode="r:gz") as tar:
        with (licenses / (prefix[:-1] + "-native.txt")).open("xb") as out:
            for name in notices:
                member = tar.getmember(prefix + name)
                _require(member.isfile() and member.size < 1024**2, "unexpected license member")
                with tar.extractfile(member) as src:
                    text = src.read()
                if name.endswith((".c", ".h")):
                    text = text.partition(b"*/")[0] + b"*/"
                _require(
                    b"Redistribution" in text and b"Copyright" in text, "missing native notice"
                )
                out.write(name.encode("ascii") + b"\n" + text + b"\n\n")


def _inventory(directory):
    files = {}
    for file in sorted(directory.rglob("*")):
        _require(
            not file.is_symlink() and not getattr(file, "is_junction", lambda: False)(),
            "linked runtime member",
        )
        if file.is_file() and file != directory / "runtime.json":
            files[file.relative_to(directory).as_posix()] = _hash(file)
    return files


def verify(directory):
    directory = Path(directory)
    record = json.loads((directory / "runtime.json").read_bytes())
    _require(
        isinstance(record, dict)
        and record.get("format") == FORMAT
        and record.get("python") == VERSION
        and record.get("packages") == PACKAGES
        and record.get("sources") == [asdict(pin) for pin in sources(ROOT / "uv.lock")],
        "unexpected runtime identity",
    )
    _require(record.get("files") == _inventory(directory), "runtime file list or checksum mismatch")
    _require(
        (directory / "python314._pth").read_bytes() == SEARCH_PATH, "unexpected module search path"
    )
    return record


def build(out, *, cache=CACHE, offline=False):
    out, cache = Path(out).absolute(), Path(cache).absolute()
    _require(not out.exists() and not out.is_symlink(), "choose a new output directory")
    _require(not cache.resolve().is_relative_to(out.resolve()), "cache must be outside output")
    out.parent.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    pins = list(sources(ROOT / "uv.lock"))
    with TemporaryDirectory(dir=out.parent, prefix=".runtime-") as temp:
        stage = Path(temp) / "python"
        site = stage / "Lib" / "site-packages"
        notices = stage / "licenses"
        notices.mkdir(parents=True)
        for pin in pins:
            file = _source(cache, pin, offline)
            if file.name == EMBED:
                _extract(file, stage)
            elif file.suffix == ".whl":
                _extract(file, site, wheel=True)
            elif file.name.endswith(".tar.gz"):
                _native_notices(file, notices)
            else:
                shutil.copyfile(file, notices / file.name)
        sbom = json.loads((notices / (EMBED + ".spdx.json")).read_bytes())
        python = next(p for p in sbom["packages"] if p["name"] == "CPython")
        _require(
            python["versionInfo"] == VERSION
            and python["downloadLocation"] == BASE + EMBED
            and {"algorithm": "SHA256", "checksumValue": PYTHON_SHA} in python["checksums"],
            "Python release and SPDX record disagree",
        )
        for name, version in PACKAGES.items():
            metadata = site / f"{name}-{version}.dist-info"
            _require(
                any(f.is_file() for f in metadata.rglob("LICENSE*")), "missing license for " + name
            )
        for name in ("LICENSE.txt", "python.exe", "python314.dll", "python314.zip"):
            _require((stage / name).is_file(), "missing " + name)
        (stage / "python314._pth").write_bytes(SEARCH_PATH)
        (stage / "NOTICE.txt").write_bytes(
            (
                f"MineChip Desktop / Windows x64 private CPython {VERSION} runtime\n\n"
                "CPython, Python Software Foundation and contributors: LICENSE.txt and licenses/.\n"
                "Official embeddable package. Omitted pythonw and catalog. The private ._pth file\n"
                "restricts imports to this runtime and the adjoining MineChip Code directory.\n"
                "Bundled wheels are unpacked without installation records, NumPy tests and stubs.\n"
                "See Lib/site-packages/*dist-info for notices, including NumPy and OpenBLAS.\n"
                "Native LZ4 and xxHash attribution is also included under licenses/.\n"
                "The upstream SBOM describes the original CPython archive only.\n"
                "Source URLs, original SHA-256 values and shipped file hashes are in runtime.json.\n\n"
                + "\n".join(f"{k} {v}" for k, v in PACKAGES.items())
                + "\n"
            ).encode("utf8")
        )
        record = dict(
            format=FORMAT,
            python=VERSION,
            packages=PACKAGES,
            sources=[asdict(pin) for pin in pins],
            files=_inventory(stage),
        )
        (stage / "runtime.json").write_bytes((json.dumps(record, indent=2) + "\n").encode("utf8"))
        verify(stage)
        stage.rename(out)
    return record


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True, help="new runtime/python directory")
    p.add_argument("--cache", type=Path, default=CACHE)
    p.add_argument("--offline", action="store_true", help="use only cached, hash-verified sources")
    p.add_argument("--verify", action="store_true", help="audit a previously generated runtime")
    args = p.parse_args(argv)
    try:
        record = (
            verify(args.out)
            if args.verify
            else build(args.out, cache=args.cache, offline=args.offline)
        )
    except (ValueError, OSError, KeyError, BadZipFile, tarfile.TarError) as exc:
        p.exit(1, f"FAIL | {exc}\n")
    print(f"PASS | CPython {VERSION} | {len(record['files'])} verified files | {args.out}")


if __name__ == "__main__":
    main()
