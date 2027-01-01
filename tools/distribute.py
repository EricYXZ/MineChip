"""Build portable MineChip source, complete kit and Java save archives.

python -m tools.distribute --only source
python -m tools.distribute --validate-only --installed
python -m tools.distribute --reuse-validation

With no switches, re-elaborate every closed project's archived RTL and build
all three files under dist/. The running game is never opened or modified.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("source", "kit", "worlds")
PREFIX = "MineChip"
FORMAT = "minechip/validation-1"
CHUNK = 1024 * 1024
HEX = re.compile("[0-9a-f]{64}")
RUNTIME = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".cache",
    ".venv",
    "venv",
    "node_modules",
    ".idea",
    ".vscode",
    ".ssh",
    ".aws",
    ".azure",
    ".docker",
    ".kube",
    ".gnupg",
    "logs",
    "crash-reports",
    "runtime",
    "saves",
    "screenshots-cache",
    "playerdata",
    "advancements",
    "stats",
}
PRIVATE = {
    "studio.json",
    ".env",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "id_rsa",
    "id_ecdsa",
    "id_ed25519",
    "auth.json",
    "usercache.json",
    "launcher_profiles.json",
    "launcher_accounts.json",
    "launcher_profiles_microsoft_store.json",
    "accounts.json",
    "session.json",
    "authlib-injector.json",
    "credentials",
    "secret",
    "secrets",
    "token",
    "tokens",
    "account",
    "accounts",
    "password",
    "passwords",
    "client_secret",
    "service_account",
    "desktop.ini",
    "thumbs.db",
    ".ds_store",
    "session.lock",
}
BAD_EXT = {
    ".pyc",
    ".pyo",
    ".vvp",
    ".class",
    ".exe",
    ".dll",
    ".so",
    ".tmp",
    ".bak",
    ".swp",
    ".key",
    ".ppk",
    ".p12",
    ".pfx",
    ".pem",
    ".kdbx",
    ".jks",
    ".keystore",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".dmp",
    ".jar",
}
DEVICE = re.compile(
    r"(?:aux|con|nul|prn|clock\$|conin\$|conout\$|(?:com|lpt)[0-9¹²³])(?:\..*)?",
    re.IGNORECASE,
)
WORLD_FILE = re.compile(
    r"(?:level\.dat|icon\.png|(?:dimensions/minecraft/(?:overworld|the_end|the_nether)/)?"
    r"(?:data/minecraft/[a-z0-9_]+\.dat|(?:region|entities|poi)/(?:r\.-?[0-9]+\.-?[0-9]+\.mca|c\.-?[0-9]+\.-?[0-9]+\.mcc)))"
)
# High-confidence textual credential formats in otherwise innocuously named
# files are release blockers. Never print matched material in an error.
SENSITIVE = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    rb"|\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}"
    rb"|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{40,})\b"
    rb'|"(?:access_token|refresh_token|client_secret|private_key|api_key)"\s*:\s*"[^"\r\n]{16,}"',
    re.IGNORECASE,
)
SENSITIVE_PREFIX = (
    b"-----begin ",
    b"sk-",
    b"github_pat_",
    b"ghp_",
    b"gho_",
    b"ghu_",
    b"ghs_",
    b"ghr_",
    b'"access_token"',
    b'"refresh_token"',
    b'"client_secret"',
    b'"private_key"',
    b'"api_key"',
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON keys")
    return result


def read(path):
    return json.loads(path.read_bytes().decode("utf-8-sig"), object_pairs_hook=_unique)


def encode(value):
    return (
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode("utf8")


def sha(source):
    if isinstance(source, bytes):
        return hashlib.sha256(source).hexdigest()
    with source.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _parts(name):
    """Archive names must survive both POSIX and Windows extraction literally."""
    require(
        isinstance(name, str) and 0 < len(name) <= 4096, "invalid or empty archive path"
    )
    parts = name.split("/")
    for part in parts:
        require(
            part
            and part == part.rstrip(" .")
            and not re.search(r'[<>:"\\|?*\x00-\x1f]', part)
            and not DEVICE.fullmatch(part)
            and len(part.encode("utf-16-le")) <= 510,
            f"unsafe archive path {name!r}",
        )
    return parts


def _fold(part):
    return unicodedata.normalize("NFC", part).casefold()


class Paths:
    """Reject aliases and file-vs-directory conflicts, even on case-insensitive systems."""

    def __init__(self):
        self.nodes = {}
        self.members = set()

    def add(self, name, folder=False):
        parts = _parts(name)
        require(name not in self.members, f"duplicate member {name!r}")
        current = []
        for i, part in enumerate(parts):
            current.append(part)
            path = "/".join(current)
            entry = (path, folder or i + 1 < len(parts))
            require(
                self.nodes.setdefault(_fold(path), entry) == entry,
                f"conflicting archive path {name!r}",
            )
        self.members.add(name)


def _link(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _guard(root, path):
    """Check the complete walk, including a possible junction above an allowed tree."""
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        require(not _link(current), f"links are not release inputs: {current}")
    return path


def _private(name):
    n = name.casefold()
    return (
        n in PRIVATE
        or n in RUNTIME
        or n.startswith((".env.", "~$", "client_secret_", "credentials-"))
        or Path(n).suffix in BAD_EXT
        or Path(n).stem in PRIVATE
        or re.search(
            r"(?:^|[._-])(?:credentials|secrets?|passwords?|tokens?|access_token|refresh_token|api[_-]?key|auth_token|private_key)(?:[._-]|$)",
            n,
        )
    )


def _walk(root, folder, omit=None):
    _guard(root, folder)
    if not folder.exists():
        return
    require(folder.is_dir(), f"expected a directory: {folder}")
    for item in sorted(folder.iterdir(), key=lambda v: v.name):
        if _private(item.name) or (omit and omit(item)):
            continue
        require(not _link(item), f"links are not release inputs: {item}")
        if item.is_dir():
            yield from _walk(root, item, omit)
        else:
            require(item.is_file(), f"unsupported release input {item}")
            yield item


@dataclass(frozen=True)
class Entry:
    source: Path | bytes
    digest: str


def _entries(root, paths, replacements=None):
    result = {}
    keys = Paths()
    for file in sorted(paths):
        key = file.relative_to(root).as_posix()
        keys.add(key)
        data = (replacements or {}).get(key, file)
        result[key] = Entry(data, sha(data))
    return result


def _bound(files, prefix, expected):
    require(
        isinstance(expected, dict) and expected,
        f"missing file bindings in {prefix or 'project'}",
    )
    for rel, stamp in expected.items():
        _parts(rel)
        key = prefix + rel
        require(
            key in files and files[key].digest == stamp,
            f"missing or changed bound file {key}",
        )


def _manifests(files):
    # Master and cell manifests may bind nested logs or rendered pages in
    # addition to the signoff file list. Never silently drop those members.
    for k, entry in files.items():
        if k.endswith("/manifest.json") or k == "manifest.json":
            data = read(entry.source)
            if isinstance(data, dict) and "files" in data:
                _bound(files, k[: -len("manifest.json")], data["files"])
            if isinstance(data, dict) and data.get("format") == "rededa/abcmap-1":
                _bound(files, k[: -len("manifest.json")], data["sha256"])


# These are small, offline inputs for regression tests. Never pick up an
# arbitrary nested archive (e.g. a captured experiment with an embedded world).
FIXTURES = (
    "benchmarks/holdout/data/evidence.zip",
    "benchmarks/wallclock/evidence.zip",
    "benchmarks/wallclock/section/evidence.zip",
    "benchmarks/wallclock/trials.zip",
    "benchmarks/wallclock/picorv32/weave4/take-[0-3].zip",
    "benchmarks/mapping/data/evidence.zip",
    "benchmarks/selection/data/evidence.zip",
    "benchmarks/portfolio/data/points/*.zip",
    "benchmarks/portfolio/data/proofs/*.zip",
    "benchmarks/native_refine/data/points/*.zip",
    "benchmarks/native_refine/data/proofs/*.zip",
    "examples/board/board-proofs.zip",
    "examples/snake/evidence/joystick.evidence.zip",
    "examples/snake/evidence/victory.evidence.zip",
    "examples/snake/evidence/cached.evidence.zip",
    "examples/processor/*.evidence.zip",
    "examples/processor/*.logic-proof.zip",
    "examples/macros/traces/*.evidence.zip",
)
LAB_FILES = {"__init__.py", "run.ps1", "new_world.py", "assembly.py", "flat.snbt"}
LAB_JAVA = {"java/eda", "java/eda/meter"}
GAME_FILES = {".dat", ".dat_old", ".mca", ".mcc", ".mcworld", ".nbt", ".litematic", ".schem"}


def source_omit(path):
    """Policy shared by portable source exports and the Git publication audit."""
    relative = path.as_posix()
    if path.suffix.lower() in GAME_FILES or path.name.endswith(".egg-info"):
        return True
    if path.suffix.lower() == ".zip":
        return not any(path.match(pattern) for pattern in FIXTURES)
    if relative.startswith("desktop/") and ({"obj", "bin", ".vs"} & set(path.parts) or path.suffix == ".user"):
        return True
    if relative.startswith("src/minechip/lab/"):
        name = path.relative_to("src/minechip/lab")
        return not (
            name.as_posix() in LAB_FILES | LAB_JAVA | {"java"}
            or (name.parent.as_posix() in LAB_JAVA and name.suffix == ".java")
        )
    return relative == "benchmarks/compaction/isa" or path.suffix == ".log"


def source_files(root):
    roots = {
        ".editorconfig", ".gitignore", ".gitattributes", "README.md", "CONTRIBUTING.md", "PRODUCT.md", "DESIGN.md",
        "THIRD_PARTY_NOTICES.md", "pyproject.toml", "uv.lock", "requirements.txt",
    }
    files = {
        f for f in root.iterdir() if (f.name in roots or f.match("*.cmd"))
        and not _private(f.name) and _guard(root, f).is_file()
    }
    for name in ("src", "tools", "tests", "benchmarks", "examples", "docs", "desktop"):
        files.update(_walk(root, root / name, lambda f: source_omit(f.relative_to(root))))
    # The portable local kit also contains regenerable PDK catalogues. They
    # are never sourced from the Git index and may bind their own proof logs.
    for name in ("build/pdk/cells", "build/macro-lib", "build/memory-pdk"):
        files.update(_walk(root, root / name))
    require(
        all(root / f in files for f in ("README.md", "pyproject.toml", "tools/distribute.py")),
        "not a MineChip source tree",
    )
    entries = _entries(root, files)
    _manifests(entries)
    return entries


@dataclass
class Project:
    path: Path
    top: str
    world: str
    receipt: dict
    files: dict[str, Entry]
    evidence_sha256: str

    @property
    def archive(self):
        return self.path / f"{self.top}.zip"


def _world_files(z, world):
    paths = Paths()
    require(world and "/" not in world, "invalid archive root")
    for member in z.infolist():
        name = member.filename
        require(
            name == member.orig_filename and not member.flag_bits & 1,
            "truncated or encrypted world entry",
        )
        rel = name.removesuffix("/")
        paths.add(rel, member.is_dir())
        parts = rel.split("/")
        require(parts[0] == world, f"mixed or mismatched world root {parts[0]!r}")
        mode = stat.S_IFMT(member.external_attr >> 16)
        require(
            mode in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG)
            and not member.external_attr & 0x400,
            f"linked world entry {rel!r}",
        )
        if member.is_dir():
            require(member.file_size == 0, "nonempty ZIP directory")
            yield member
            continue
        require(
            WORLD_FILE.fullmatch("/".join(parts[1:])),
            f"unexpected runtime or player file {name!r}",
        )
        yield member
    require(world + "/level.dat" in paths.members, "archive has no level.dat")


def _archive(path, world, expected):
    require(sha(path) == expected, f"world archive hash differs: {path.name}")
    with zipfile.ZipFile(path) as z:
        for item in _world_files(z, world):
            # The closure seals the ZIP; read every inner file to validate its CRC too.
            with z.open(item) as stream:
                while stream.read(CHUNK):
                    pass


def _project(folder):
    def meta(name):
        return read(_guard(folder, folder / name))

    report = meta("report.json")
    receipt = meta("closure.json")
    signed = meta("signoff.json")
    top = report["top"]
    require(
        re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", top)
        and signed["top"] == receipt["top"] == top,
        f"inconsistent RTL top in {folder.name}",
    )
    game = report["game"]
    require(
        receipt["format"] == "rededa/closure-1"
        and receipt["status"] == "CLOSED"
        and game["status"] == receipt["game"] == "PASS"
        and signed["drc"] == signed["lvs"] == "PASS"
        and signed["formal"]["status"] == report["formal"]["status"] == "PROVED"
        and signed["timing"]["status"] == signed["pads"]["status"] == "PASS",
        f"{top}: incomplete signoff or closure",
    )
    require(
        receipt["signoff_sha256"] == sha(folder / "signoff.json")
        and all(receipt[k] == v for k, v in signed.items() if k != "bindings"),
        f"{top}: signoff changed",
    )
    require(
        all(report[k] == signed[k] for k in ("area", "volume", "blocks", "size"))
        and all(report["formal"][k] == v for k, v in signed["formal"].items())
        and signed["physical_graph_sha256"] == report["formal"]["physical_graph_sha256"]
        and receipt["loads"] == len(game["runs"])
        and receipt["sampled_vectors"] == signed["samples_per_load"] * receipt["loads"],
        f"{top}: report differs from signoff",
    )
    key = game["lab"]
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key), f"{top}: invalid experiment ID")
    archive = _guard(folder, folder / (top + ".zip"))
    with zipfile.ZipFile(archive) as z:
        first = next(iter(z.infolist()), None)
        require(first is not None, "empty world archive")
        world = first.filename.split("/")[0]
    allowed = {
        prefix + top + suffix
        for prefix in ("RedstoneEDA-II-", "MineChip-")
        for suffix in ("", "-" + key)
    }
    require(world in allowed, f"{top}: unexpected world root {world!r}")
    if game.get("save"):
        require(
            game["save"].replace("\\", "/").rstrip("/").split("/")[-1] == world,
            f"{top}: saved world mismatch",
        )
        game["save"] = world
    _archive(archive, world, receipt["archive_sha256"])
    evidence = {}
    for kind, name in (("cold", "cold_reload"), ("retention", "retention")):
        details = game.get(name)
        if details:
            require(
                details["status"] == "PASS"
                and details["evidence"] == kind + "/" + key
                and receipt.get(name) is not None,
                f"{top}: mismatched retained-state receipt",
            )
            evidence[kind] = key
            require(
                _guard(folder, folder / kind / key).is_dir(),
                f"{top}: missing {kind} files",
            )
        else:
            require(receipt.get(name) is None, f"{top}: missing {kind} report")

    def omit(path):
        parts = path.relative_to(folder).parts
        if parts[0] in ("cold", "retention"):
            return parts[0] not in evidence or (
                len(parts) >= 2
                and parts[1] != key
                and parts != ("retention", "summary.json")
            )
        return len(parts) == 1 and (
            path.suffix.casefold() == ".log"
            or (path.suffix.casefold() == ".zip" and path != archive)
        )

    files = _entries(
        folder, _walk(folder, folder, omit), {"report.json": encode(report)}
    )
    _bound(files, "", signed["bindings"])
    _manifests(files)
    require(
        files[archive.name].digest == receipt["archive_sha256"],
        "world changed during verification",
    )
    # Include every machine-consumed input and observation. Unbound display
    # pages and photos can be refreshed without invalidating RTL validation.
    stamps = {
        k: v.digest
        for k, v in files.items()
        if k in signed["bindings"]
        or Path(k).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".html")
    }
    stamp = sha(json.dumps(stamps, sort_keys=True, separators=(",", ":")).encode())
    return Project(folder, top, world, receipt, files, stamp)


def projects(root):
    folder = _guard(root, root / "build/v2")
    active = []
    skipped = []
    roots = Paths()
    seen = set()
    for job in sorted(folder.iterdir(), key=lambda p: p.name):
        if job.name.lower() in RUNTIME:
            continue
        require(not _link(job), f"linked project {job.name}")
        if not job.is_dir():
            continue
        report = _guard(job, job / "report.json")
        closed = _guard(job, job / "closure.json")
        if (
            not any(job.glob("*.zip"))
            and (
                not report.is_file()
                or read(report).get("game", {}).get("status") != "PASS"
            )
            and (not closed.is_file() or read(closed).get("status") != "CLOSED")
        ):
            skipped.append(job.name)
            continue
        item = _project(job)
        roots.add(item.world, True)
        require(_fold(item.top) not in seen, f"duplicate top {item.top}")
        seen.add(_fold(item.top))
        active.append(item)
    require(active, "no CLOSED MineChip projects")
    return active, skipped


def _receipt(job, row, installed):
    c = job.receipt
    require(
        row["status"] == "PASS"
        and row["top"] == job.top
        and row["directory"] == job.path.name
        and row["closure"] == "CLOSED"
        and row["formal"] == "PROVED"
        and row["rtl"]["status"] == "PROVED"
        and row["archive"]["sha256"] == c["archive_sha256"]
        and row["archive"]["installed"] is installed
        and row["physical_graph_sha256"] == c["physical_graph_sha256"]
        and row["snapshot_sha256"] == c["snapshot_sha256"]
        and row["rtl"]["rtl_sha256"] == c["formal"]["rtl_sha256"]
        and row["rtl"]["checked_bits"] == c["formal"]["checked_bits"]
        and row["samples"] == c["samples_per_load"]
        and len(row["runs"]) == c["loads"]
        and row["blocks"] == c["blocks"]
        and row["evidence_sha256"] == job.evidence_sha256,
        f"{job.top}: validation is stale, incomplete or for a different project",
    )


def _validation(root, jobs, skipped, *, installed, reuse):
    cache = _guard(root, root / "build/v2/validation.json")
    if reuse:
        require(cache.is_file(), "run python -m tools.distribute --validate-only first")
        data = read(cache)
        require(
            data.get("format") == FORMAT
            and data.get("status") == "PASS"
            and data.get("rtl") is True
            and type(data.get("installed")) is bool
            and (not installed or data["installed"]),
            "expected a successful matching RTL validation",
        )
        rows = data["projects"]
        require(len(rows) == len(jobs), "project count changed since validation")
        for job, row in zip(jobs, rows, strict=True):
            _receipt(job, row, data["installed"])
    else:
        from minechip import verify as verify_v2

        rows = []
        for i, job in enumerate(jobs, 1):
            print(f"Checking {i}/{len(jobs)}  {job.top}", flush=True)
            row = verify_v2.verify(job.path, installed=installed, rtl=True)
            row["evidence_sha256"] = job.evidence_sha256
            _receipt(job, row, installed)
            rows.append(row)
        data = {
            "format": FORMAT,
            "status": "PASS",
            "installed": installed,
            "rtl": True,
            "projects": rows,
            "unpublished": skipped,
        }
        # Keep the last complete receipt on any failure. No project is updated.
        with tempfile.TemporaryDirectory(
            dir=cache.parent, prefix=".minechip-check-"
        ) as temp:
            staging = Path(temp) / cache.name
            staging.write_bytes(encode(data))
            os.replace(staging, cache)
    return Entry(encode(data), sha(encode(data)))


def _kit(root, jobs, cache):
    page = _guard(root, root / "index.html")
    catalog = _guard(root, root / "build/v2/catalog.json")
    data = read(catalog)
    require(
        isinstance(data, list) and len(data) == len(jobs),
        "refresh the catalog before packaging the kit",
    )
    by_folder = {f"build/v2/{j.path.name}/": j for j in jobs}
    require(
        {row["folder"] for row in data} == by_folder.keys(),
        "catalog and CLOSED project folders differ",
    )
    for row in data:
        item = by_folder[row["folder"]]
        require(
            row["name"] == item.top
            and row["world"] == item.world
            and row["archive_sha256"] == item.receipt["archive_sha256"]
            and row["closure"] == "CLOSED"
            and row["game"] == "PASS"
            and row["formal"] == "PROVED",
            f"{item.top}: catalog does not match the sealed archive",
        )
    kit = _entries(root, [page, catalog])
    kit["build/v2/validation.json"] = cache
    for job in jobs:
        kit.update(
            {
                f"build/v2/{job.path.name}/{rel}": entry
                for rel, entry in job.files.items()
            }
        )
    return kit


class Bundle:
    """Write and then independently stream-verify every uncompressed member."""

    def __init__(self, path):
        self.path = path
        self.expected = {}
        self.paths = Paths()
        self.archive = zipfile.ZipFile(
            path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=4
        )

    def add(self, name, source, *, digest=None):
        folder = name.endswith("/")
        self.paths.add(name.removesuffix("/"), folder)
        info = zipfile.ZipInfo(name)
        info.create_system = 3
        info.external_attr = (0o40755 << 16) | 16 if folder else 0o100644 << 16
        if not folder and Path(name).suffix.lower() not in (
            ".png",
            ".jpg",
            ".jpeg",
            ".zip",
            ".woff2",
            ".webp",
        ):
            info.compress_type = zipfile.ZIP_DEFLATED
            if hasattr(info, "compress_level"):
                info.compress_level = 4
        checksum = hashlib.sha256()
        scan = Path(name).suffix.lower() in {
            ".txt",
            ".cfg",
            ".json",
            ".ini",
            ".yaml",
            ".yml",
            ".conf",
            ".toml",
            ".ps1",
            ".cmd",
            ".py",
            ".log",
            ".js",
            ".ts",
            ".xml",
        }
        overlap = b""
        with self.archive.open(info, "w") as target:
            while chunk := source.read(CHUNK):
                if scan:
                    window = overlap + chunk.lower()
                    if any(prefix in window for prefix in SENSITIVE_PREFIX):
                        require(
                            not SENSITIVE.search(window),
                            f"possible private credential in {name}",
                        )
                    overlap = window[-512:]
                checksum.update(chunk)
                target.write(chunk)
        measured = checksum.hexdigest()
        require(
            digest is None or digest == measured, f"input changed while packing {name}"
        )
        self.expected[name] = measured

    def entries(self, items):
        for rel, entry in sorted(items.items()):
            file = entry.source
            if isinstance(file, bytes):
                stream = io.BytesIO(file)
            else:
                require(not _link(file), f"link replaced {rel}")
                stream = file.open("rb")
            with stream:
                self.add(PREFIX + "/" + rel, stream, digest=entry.digest)

    def worlds(self, jobs):
        for job in jobs:
            with job.archive.open("rb") as original:
                require(
                    hashlib.file_digest(original, "sha256").hexdigest()
                    == job.receipt["archive_sha256"],
                    f"{job.top}: archive changed while packing",
                )
                original.seek(0)
                with zipfile.ZipFile(original) as z:
                    for entry in _world_files(z, job.world):
                        with z.open(entry) as stream:
                            self.add(entry.filename, stream)

    def verify(self):
        with zipfile.ZipFile(self.path) as z:
            require(
                z.namelist() == list(self.expected), "ZIP member set or order changed"
            )
            for entry in z.infolist():
                with z.open(entry) as stream:
                    require(
                        hashlib.file_digest(stream, "sha256").hexdigest()
                        == self.expected[entry.filename],
                        f"ZIP payload mismatch: {entry.filename}",
                    )
        return sha(self.path)


def _publish(out, kinds, source, kit, jobs):
    out.mkdir(exist_ok=True, parents=True)
    require(not _link(out), "refusing linked release directory")
    combined = {}
    with tempfile.TemporaryDirectory(prefix=".minechip-", dir=out) as temp:
        staging = Path(temp)
        for kind in kinds:
            name = f"{PREFIX}-{kind}.zip"
            print(f"Preparing {name}", flush=True)
            bundle = Bundle(staging / name)
            with bundle.archive:
                if kind == "worlds":
                    bundle.worlds(jobs)
                else:
                    bundle.entries(source)
                    if kind == "kit":
                        bundle.entries(kit)
            combined[name] = bundle.verify()
            print(f"Verified {name}  {len(bundle.expected):,} members", flush=True)
        checksum = "SHA256SUMS.txt"
        # Do not silently bless a stale or altered sibling ZIP on partial builds.
        previous = out / checksum
        require(not _link(previous), "linked checksum file")
        if previous.is_file() and len(kinds) < len(PACKAGES):
            for line in previous.read_text(encoding="utf8").splitlines():
                h, _, name = line.partition("  ")
                if (
                    name in {f"{PREFIX}-{k}.zip" for k in PACKAGES}
                    and name not in combined
                ):
                    prior = out / name
                    if (
                        not _link(prior)
                        and prior.is_file()
                        and HEX.fullmatch(h)
                        and sha(prior) == h
                    ):
                        combined[name] = h
        body = "".join(f"{value}  {name}\n" for name, value in sorted(combined.items()))
        (staging / checksum).write_text(body, encoding="ascii", newline="\n")
        files = [f"{PREFIX}-{k}.zip" for k in kinds] + [checksum]
        for name in files:
            target = out / name
            require(
                not _link(target) and (not target.exists() or target.is_file()),
                f"invalid destination {target}",
            )
        for name in files:
            os.replace(staging / name, out / name)
    return combined


def build(
    root=ROOT,
    *,
    out=None,
    only=PACKAGES,
    validate_only=False,
    installed=False,
    reuse_validation=False,
):
    """Prepare release artifacts from project records without touching a world."""
    root = Path(root).resolve(strict=True)
    kinds = tuple(dict.fromkeys([only] if isinstance(only, str) else only))
    require(kinds and set(kinds) <= set(PACKAGES), "unknown package selection")
    require(
        not (validate_only and reuse_validation),
        "cannot reuse results during a fresh validation",
    )
    jobs = []
    extras = {}
    if validate_only or any(k != "source" for k in kinds):
        jobs, skipped = projects(root)
        print(
            f"Preflight passed  {len(jobs)} CLOSED projects  {len(skipped)} unpublished",
            flush=True,
        )
        cache = _validation(
            root, jobs, skipped, installed=installed, reuse=reuse_validation
        )
        if validate_only:
            return root / "build/v2/validation.json"
        if "kit" in kinds:
            extras = _kit(root, jobs, cache)
    src = source_files(root) if set(kinds) & {"source", "kit"} else {}
    target = Path(out) if out is not None else root / "dist"
    return _publish(target, kinds, src, extras, jobs)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, help="archive destination (default dist)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--validate-only",
        action="store_true",
        help="run original RTL verification and save build/v2/validation.json only",
    )
    group.add_argument(
        "--reuse-validation",
        action="store_true",
        help="package only if the full verification receipt still matches",
    )
    parser.add_argument(
        "--installed",
        action="store_true",
        help="also compare the installed saves during fresh validation",
    )
    parser.add_argument(
        "--only",
        action="append",
        choices=PACKAGES,
        help="one package, repeat to select several",
    )
    args = parser.parse_args(argv)
    if args.validate_only and args.only:
        parser.error("--validate-only does not create a package")
    if (
        args.only
        and set(args.only) == {"source"}
        and (args.installed or args.reuse_validation)
    ):
        parser.error("source-only packaging does not use game validation")
    try:
        result = build(
            ROOT,
            out=args.out,
            only=args.only or PACKAGES,
            validate_only=args.validate_only,
            reuse_validation=args.reuse_validation,
            installed=args.installed,
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
        RuntimeError,
        zipfile.BadZipFile,
    ) as exc:
        parser.error(str(exc))
    if args.validate_only:
        print(f"Validated  {result}")
    else:
        for name, digest in sorted(result.items()):
            print(f"{digest}  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
