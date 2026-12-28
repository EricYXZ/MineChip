"""Check MineChip exports with the original Litematica 0.30.3 reader offline.

Use the JDK, Minecraft Java 26.4 and Fabric classpath from minechip prepare.
Supply both local mod JARs explicitly. This tool never downloads dependencies,
runs a game entry point or opens a world. --preflight starts no JVM at all.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
from zipfile import BadZipFile, ZipFile

if __package__:
    from .verify_java_structure import _need, _parts, _sha
else:
    from verify_java_structure import _need, _parts, _sha

ROOT = Path(__file__).resolve().parents[1]
JAVA = Path(__file__).resolve().with_name("VerifyLitematica.java")
XMX = 640
DIGEST = re.compile("[0-9a-f]{64}")
# Modrinth release IDs, exact versions, lengths and published SHA-512 digests.
RELEASES = {
    "litematica": (
        "grGye6UL",
        "0.30.3",
        2085418,
        "4190c15a45722ecc7236a443377233606513133843ebffff769d1f8b8a7bb516"
        "2d12af351281320567bbcffdc487666b4a9c9916fd29467ef6c67c50d2a74a4d",
    ),
    "malilib": (
        "2j9AnLrn",
        "0.31.2",
        2183651,
        "94df48c52d254fb27b3b2ac66c001f95ca9bd9c7ff192d4c094607e6a6232c7a"
        "757bb45371beddce7f517d4c9d914901d3cc96096f29de8c918c055fd33f8f91",
    ),
}


def _file(path):
    path = Path(path)
    _need(path.is_file() and not path.is_symlink(), "missing or redirected file " + path.name)
    return path.resolve(strict=True)


def _json(path):
    _need(_file(path).stat().st_size <= 16 * 1024**2, "oversized metadata")
    return json.loads(path.read_bytes())


def _mod(name, source, work):
    """Load only a private, digest-checked copy. Never modify the source JAR."""
    source = _file(source)
    release, version, size, expected = RELEASES[name]
    _need(
        source.suffix.lower() == ".jar" and source.stat().st_size == size,
        f"expected original {name} {version} JAR",
    )
    path = work / (name + ".jar")
    shutil.copyfile(source, path)
    with path.open("rb") as data:
        _need(
            hashlib.file_digest(data, "sha512").hexdigest() == expected,
            f"{name} {version} SHA-512 mismatch",
        )
    with ZipFile(path) as jar:
        descriptor = json.loads(jar.read("fabric.mod.json"))
    _need(descriptor["id"] == name and descriptor["version"] == version, "wrong mod identity")
    return path, dict(
        version=version,
        modrinth_release=release,
        license=descriptor.get("license"),
        sha512=expected,
        sha256=_sha(path),
    )


def _runtime():
    config = ROOT / "build/runtime/runtime.json"
    hint = "run minechip prepare for the local Minecraft Java 26.4 runtime"
    _need(config.is_file(), hint)
    cfg = _json(config)
    _need(
        cfg["format"] == "rededa/runtime-1"
        and cfg["status"] == "READY"
        and cfg["version"] == "26.4",
        hint,
    )
    for tool in ("java", "javac"):
        executable = Path(cfg["java_home"]) / "bin" / (tool + (".exe" if os.name == "nt" else ""))
        _need(executable.is_absolute() and _file(cfg[tool]) == executable.resolve(), hint)
    lists = []
    for key, length in (("client_cp", "client_entries"), ("full_cp", "full_entries")):
        file = _file(cfg[key])
        _need(
            file.stat().st_size <= 1024**2 and _sha(file) == cfg[key + "_sha256"],
            "changed classpath, " + hint,
        )
        paths = file.read_text(encoding="utf-8-sig").strip().split(os.pathsep)
        _need(
            len(paths) == cfg[length]
            and all(
                Path(p).is_absolute() and Path(p).is_file() and Path(p).suffix.lower() == ".jar"
                for p in paths
            ),
            "incomplete classpath, " + hint,
        )
        lists.append(paths)
    client, full = lists
    _need(
        full[: len(client)] == client and _file(client[-1]) == _file(cfg["client_jar"]),
        "client archive missing from classpath",
    )
    return cfg, os.pathsep.join(full)


def _sites(meta, target):
    """Send coordinates alone. Only the mod's loaded block states supply the bits."""
    ports = meta["ports"]
    _need(not ("program_rom" in ports and "composter_rom" in ports), "ambiguous ROM interface")
    if "composter_rom" in ports:
        rom = ports["composter_rom"]
        kind, stride, table = "composter", 11, rom["cells"]
    elif "program_rom" in ports:
        rom = ports["program_rom"]
        kind, stride = "torch", 32
        _need(
            len(rom["bit_z"]) == stride
            and all(type(rom[k]) is int for k in ("word_0_x", "word_step_x", "mask_y")),
            "invalid ROM mask",
        )
        table = [
            [(rom["word_0_x"] + word * rom["word_step_x"], rom["mask_y"], z) for z in rom["bit_z"]]
            for word in range(64)
        ]
    else:
        return None
    _need(DIGEST.fullmatch(rom["program_sha256"]), "invalid program digest")
    _need(len(table) == 64 and all(len(row) == stride for row in table), "wrong ROM dimensions")
    positions = []
    for row in table:
        for point in row:
            _need(
                len(point) == 3
                and all(
                    type(value) is int and 0 <= value < limit
                    for value, limit in zip(point, meta["size"], strict=True)
                ),
                "invalid ROM coordinate",
            )
            positions.append(",".join(map(str, point)))
    _need(len(set(positions)) == len(positions), "duplicate ROM coordinates")
    (target / "sites.csv").write_text(kind + "\n" + "\n".join(positions) + "\n", encoding="ascii")
    return rom["program_sha256"]


@dataclass
class Target:
    folder: Path
    meta: dict
    hashes: dict[Path, str]
    tiles: int
    program: str | None

    def unchanged(self):
        for path, digest in self.hashes.items():
            _need(_sha(_file(path)) == digest, "input changed during verification: " + path.name)


def _prepare(source, work, index):
    source = Path(source).resolve(strict=True)
    requested = source if source.is_file() else None
    if requested:
        source = source.parent
    elif not (source / "implementation.json").is_file():
        source = (source / "exports").resolve(strict=True)
    manifest = _file(source / "implementation.json")
    meta = _json(manifest)
    top, size = meta["top"], meta["size"]
    _need(
        meta["format"] == "minechip/implementation-1"
        and meta["status"] == "PASS"
        and meta["data_version"] == 5136
        and meta["origin"] == "minimum-xyz"
        and DIGEST.fullmatch(meta["source_layout_sha256"])
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", top),
        "invalid export identity",
    )
    _need(
        len(size) == 3
        and all(type(n) is int and n > 0 for n in size)
        and type(meta["blocks"]) is int
        and type(meta["block_entities"]) is int
        and 0 <= meta["block_entities"] <= meta["blocks"] <= math.prod(size) < 2**31,
        "invalid export dimensions or block count",
    )
    files = meta["files"]
    names = {"litematic": top + ".litematic", "nbt": top.lower() + ".nbt"}
    if max(size) > 48:
        names["parts"] = top.lower() + "-structures.zip"
        if "target" in meta:
            names["datapack"] = top.lower() + "-datapack.zip"
    _need(set(files) == set(names), "missing or unexpected export artifacts")
    hashes = {manifest: _sha(manifest)}
    paths = {}
    for key, name in names.items():
        item = files[key]
        _need(item["name"] == name, "unexpected export name for " + key)
        path = _file(source / name)
        _need(
            0 < path.stat().st_size == item["bytes"] <= 256 * 1024**2
            and _sha(path) == item["sha256"],
            "export length or SHA-256 mismatch: " + name,
        )
        paths[key] = path
        hashes[path] = item["sha256"]
    _need(requested is None or requested == paths["litematic"], "supply the manifest's .litematic")
    # A fixed internal label keeps user-controlled names off the classpath and log protocol.
    target = work / f"board-{index}"
    target.mkdir()
    schematic = target / names["litematic"]
    shutil.copyfile(paths["litematic"], schematic)
    hashes[schematic] = files["litematic"]["sha256"]
    (target / "top.txt").write_text(top, encoding="ascii")
    if "parts" in files:
        count = files["parts"]["count"]
        _need(
            type(count) is int and 0 < count <= 65533 and files["parts"]["max_axis"] == 48,
            "invalid structure count or size limit",
        )
        with ZipFile(paths["parts"]) as archive:
            items = archive.infolist()
            _need(
                len(items) == count + 2
                and "README.txt" in archive.namelist()
                and sum(i.file_size for i in items) <= 256 * 1024**2,
                "unexpected or oversized structure archive",
            )
        # Reuse the vanilla verifier's hash-bound extraction to fixed local names.
        offsets, tiles = _parts(paths["parts"], target)
        _need(tiles == count, "structure count differs from manifest")
        seen, blocks = set(), 0
        for line in offsets.read_text(encoding="ascii").splitlines():
            dx, dy, dz, w, h, d, n = map(int, line.split(","))
            delta = (dx, dy, dz)
            _need(
                delta not in seen
                and 0 < n <= w * h * d
                and all(
                    off % 48 == 0 and axis == min(48, limit - off) and axis > 0
                    for off, axis, limit in zip(delta, (w, h, d), size, strict=True)
                ),
                "invalid tile placement",
            )
            blocks += n
            seen.add(delta)
        _need(blocks == meta["blocks"], "reference tile block count mismatch")
    else:
        # Small circuits already fit one vanilla structure block.
        tiles = 1
        shutil.copyfile(paths["nbt"], target / "part-0.nbt")
        hashes[target / "part-0.nbt"] = files["nbt"]["sha256"]
        values = (0, 0, 0, *size, meta["blocks"])
        (target / "offsets.csv").write_text(",".join(map(str, values)) + "\n", encoding="ascii")
    return Target(target, meta, hashes, tiles, _sites(meta, target))


def _ready():
    """Wait briefly for local jobs to release resources. Never stop another process."""
    if os.name != "nt":
        if hasattr(os, "sysconf") and "SC_AVPHYS_PAGES" in os.sysconf_names:
            return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") >= 2 * 1024**3
        return True
    import ctypes

    data = (ctypes.c_ulonglong * 8)()
    data[0] = ctypes.sizeof(data)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(data)):
        raise ctypes.WinError()
    if data[2] < 2 * 1024**3:
        return False
    tasklist = Path(os.environ["SystemRoot"]) / "System32/tasklist.exe"
    tasks = subprocess.check_output(
        [str(tasklist), "/FO", "CSV", "/NH"], creationflags=subprocess.CREATE_NO_WINDOW, timeout=10
    )
    return not any(
        row.startswith((b'"javaw.exe",', b'"java.exe",', b'"javac.exe",'))
        for row in tasks.lower().splitlines()
    )


def _run(args, work):
    deadline = time.monotonic() + 120
    while not _ready():
        if time.monotonic() >= deadline:
            raise ValueError("need 2 GiB free RAM and an idle Java slot")
        time.sleep(5)
    ignored = {
        "CLASSPATH",
        "JAVA_TOOL_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "JDK_JAVAC_OPTIONS",
        "_JAVA_OPTIONS",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() not in ignored}
    flags = subprocess.IDLE_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    completed = subprocess.run(
        args,
        cwd=work,
        env=env,
        creationflags=flags,
        timeout=300,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf8",
        errors="replace",
    )
    _need(completed.returncode == 0, "headless check failed\n" + completed.stdout[-3000:])
    return completed.stdout.splitlines()


def _java(cfg, mods, cp, work, targets):
    paths = [str(mods[key]) for key in RELEASES]
    cp = os.pathsep.join([*paths, cp])
    _need(os.pathsep not in str(work), "temporary directory contains classpath separator")
    options = [
        "-XX:ActiveProcessorCount=1",
        "-XX:+UseSerialGC",
        "-Djava.awt.headless=true",
        "-Dfile.encoding=UTF-8",
        f"-Djava.io.tmpdir={work}",
        f"-Duser.home={work}",
    ]
    _run(
        [
            cfg["javac"],
            "-J-Xms8m",
            "-J-Xmx96m",
            *["-J" + o for o in options],
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-classpath",
            cp,
            "-d",
            str(work),
            str(JAVA),
        ],
        work,
    )
    return _run(
        [
            cfg["java"],
            "-Xms48m",
            f"-Xmx{XMX}m",
            "-XX:TieredStopAtLevel=1",
            *options,
            "-classpath",
            str(work) + os.pathsep + cp,
            "VerifyLitematica",
            cfg["client_jar"],
            *paths,
            *[str(t.folder) for t in targets],
        ],
        work,
    )


def _result(target, lines):
    meta, folder = target.meta, target.folder
    files = meta["files"]
    row = dict(
        top=meta["top"],
        filename=files["litematic"]["name"],
        state=meta["state"],
        size=meta["size"],
        source_layout_sha256=meta["source_layout_sha256"],
        implementation_sha256=next(iter(target.hashes.values())),
        sha256=files["litematic"]["sha256"],
        nbt_sha256=files["nbt"]["sha256"],
        reference_tiles=target.tiles,
        rom_sites=target.program is not None,
    )
    if "parts" in files:
        row.update(parts_sha256=files["parts"]["sha256"], parts=files["parts"]["count"])
    if lines is None:
        return dict(row, status="PREFLIGHT")

    def records(kind):
        prefix = f"MINECHIP_{kind} {folder.name} "
        return [line[len(prefix) :] for line in lines if line.startswith(prefix)]

    found = records("LITEMATICA")
    _need(len(found) == 1, "missing or duplicate Litematica receipt")
    values = json.loads(found[0])
    _need(
        isinstance(values, list)
        and len(values) == 11
        and all(type(x) is int and x >= 0 for x in values),
        "malformed Litematica receipt",
    )
    x, y, z, volume, count, entities, props, tiles, comparators, composters, analog = values
    _need(
        [x, y, z] == meta["size"]
        and volume == x * y * z
        and count == meta["blocks"]
        and entities == meta["block_entities"]
        and tiles == target.tiles
        and analog <= comparators <= entities
        and composters + comparators <= count,
        "reader result differs from implementation",
    )
    _need(
        records("PROGRAM") == ([target.program] if target.program is not None else []),
        "program decoded from official block states differs from implementation",
    )
    if target.program is not None:
        row.update(program_words=64, program_sha256=target.program)
    return dict(
        row,
        status="PASS",
        blocks=count,
        properties=props,
        entities=entities,
        volume=volume,
        air=volume - count,
        comparators=comparators,
        composters=composters,
        intermediate_comparator_signals=analog,
    )


def verify(exports, *, litematica, malilib, preflight=False):
    _need(exports, "provide one or more MineChip exports")
    with TemporaryDirectory(prefix="minechip-litematic-") as tmp:
        work = Path(tmp)
        mods, sources = {}, {}
        for key, path in (("litematica", litematica), ("malilib", malilib)):
            mods[key], sources[key] = _mod(key, path, work)
        cfg, cp = _runtime()
        targets = [_prepare(source, work, i) for i, source in enumerate(exports)]
        client = _file(cfg["client_jar"])
        client_sha = _sha(client)
        lines = None
        if not preflight:
            lines = _java(cfg, mods, cp, work, targets)
            _need(lines.count("MINECHIP_BOOTSTRAP 5136") == 1, "missing Java 26.4 bootstrap")
            _need(_sha(client) == client_sha, "client JAR changed")
        for key in mods:
            _need(_sha(mods[key]) == sources[key]["sha256"], "mod JAR changed during check")
        for target in targets:
            target.unchanged()
        return dict(
            format="minechip/litematica-check-1",
            status="PREFLIGHT" if preflight else "PASS",
            scope=(
                "Offline input checks only. No JVM or Litematica reader started."
                if preflight
                else "Litematica read and voxel comparison against vanilla structure data. No placement or gameplay."
            ),
            reader="fi.dy.masa.litematica.schematic.LitematicaSchematic.createFromFile",
            headless=True,
            minecraft="26.4",
            data_version=5136,
            mods=sources,
            java_version=cfg["java_version"],
            client_jar_sha256=client_sha,
            java_source_sha256=_sha(JAVA),
            verifier_sha256=_sha(Path(__file__)),
            heap_limit_mib=XMX,
            active_processors=1,
            results=[_result(target, lines) for target in targets],
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "exports", nargs="+", type=Path, help="project, export folder or .litematic"
    )
    parser.add_argument("--litematica", type=Path, required=True, help="original 0.30.3 JAR")
    parser.add_argument("--malilib", type=Path, required=True, help="original 0.31.2 JAR")
    parser.add_argument(
        "--preflight", action="store_true", help="check inputs without starting Java"
    )
    parser.add_argument("--out", type=Path, help="new JSON report file")
    args = parser.parse_args(argv)
    try:
        _need(
            not args.out or (not args.out.exists() and not args.out.is_symlink()),
            "choose a new report file",
        )
        report = verify(
            args.exports, litematica=args.litematica, malilib=args.malilib, preflight=args.preflight
        )
        text = json.dumps(report, ensure_ascii=False, indent=2)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x", encoding="utf8") as stream:
                stream.write(text + "\n")
        print(text)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        csv.Error,
        BadZipFile,
        subprocess.SubprocessError,
        RuntimeError,
    ) as error:
        parser.exit(1, f"FAIL | {error}\n")


if __name__ == "__main__":
    main()
