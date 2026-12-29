"""Round-trip a hardware export through Java 26.4's actual StructureTemplate.

After minechip prepare, run from the source checkout with the exported .nbt
file and, optionally, --parts pointing to its vanilla structure-block ZIP.
The check loads block registries in a temporary directory. No Minecraft
client, server, player profile, save, or mod entry point is started.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT / "src"))
from rededa.export.profiles import DEFAULT, PROFILES, target

JAVA = Path(__file__).with_name("VerifyJavaStructure.java").resolve()
FIELDS = ("name", "dx", "dy", "dz", "size_x", "size_y", "size_z", "blocks", "sha256")
XMX = 896


def _sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def _parts(path, work, profile=DEFAULT):
    """Materialize checked payloads under local names, never archive paths."""
    with ZipFile(path) as z:
        names = set(z.namelist())
        _need(
            len(names) == len(z.infolist()) and "placements.csv" in names,
            "missing or duplicate ZIP entry",
        )
        _need(z.getinfo("placements.csv").file_size <= 8 * 1024**2, "oversized placement list")
        table = csv.reader(io.StringIO(z.read("placements.csv").decode("ascii")))
        _need(tuple(next(table, ())) == FIELDS, "incorrect placement columns")
        available = {n for n in names if n.lower().endswith(".nbt")}
        offsets = []
        for index, row in enumerate(table):
            _need(len(row) == len(FIELDS), "bad placement record")
            resource, *coords, digest = row
            _need(re.fullmatch(r"minechip:[a-z0-9_/-]+", resource), "invalid tile resource name")
            filename = (
                f"generated/minechip/{profile.structures}/" + resource.split(":", 1)[1] + ".nbt"
            )
            _need(filename in available, "missing or repeated tile " + filename)
            available.remove(filename)
            _need(z.getinfo(filename).file_size <= 32 * 1024**2, "oversized tile")
            data = z.read(filename)
            _need(hashlib.sha256(data).hexdigest() == digest, "tile SHA-256 mismatch " + filename)
            numbers = list(map(int, coords))
            _need(all(0 <= v < 2**31 for v in numbers), "bad placement offset or size")
            offsets.append(",".join(map(str, numbers)))
            (work / f"part-{index}.nbt").write_bytes(data)
        _need(offsets and not available, "empty or incomplete tile index")
    manifest = work / "offsets.csv"
    manifest.write_text("\n".join(offsets) + "\n", encoding="ascii")
    return manifest, len(offsets)


def _run(args, cwd):
    flags = 0
    if os.name == "nt":
        flags = subprocess.IDLE_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW
    process = subprocess.run(
        args,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        creationflags=flags,
    )
    if process.returncode:
        raise ValueError("Java structure verification failed\n" + process.stdout[-2400:])
    return process.stdout.splitlines()


def verify(file, *, parts=None, source_version=DEFAULT.java):
    """Validate placement, material, supplied properties and all block-entity NBT."""
    profile = target(source_version)
    file = Path(file).resolve(strict=True)
    archive = Path(parts).resolve(strict=True) if parts is not None else None
    config = ROOT / "build/runtime/runtime.json"
    _need(config.is_file(), "Run minechip prepare to locate the local Java 26.4 installation.")
    cfg = json.loads(config.read_bytes())
    _need(cfg["status"] == "READY" and cfg["version"] == "26.4", "expected Java 26.4 runtime")
    cp = Path(cfg["client_cp"])
    _need(_sha(cp) == cfg["client_cp_sha256"], "changed classpath, run minechip prepare")
    jar = Path(cfg["client_jar"]).resolve(strict=True)
    classpath = cp.read_text(encoding="utf-8-sig").strip()
    _need(
        Path(classpath.split(os.pathsep)[-1]).resolve() == jar,
        "client archive missing from classpath",
    )
    before = _sha(file)
    parts_sha = _sha(archive) if archive else None
    with TemporaryDirectory(prefix="check-structure-") as tmp:
        work = Path(tmp)
        inputs = [str(jar), str(file), str(profile.data_version)]
        count = 0
        if archive is not None:
            path, count = _parts(archive, work, profile)
            inputs.append(str(path))
        _run(
            [
                cfg["javac"],
                "-J-Xms8m",
                "-J-Xmx96m",
                "-J-XX:ActiveProcessorCount=1",
                f"-J-Djava.io.tmpdir={work}",
                "-encoding",
                "UTF-8",
                "-proc:none",
                "-classpath",
                classpath,
                "-d",
                str(work),
                str(JAVA),
            ],
            work,
        )
        lines = _run(
            [
                cfg["java"],
                "-Xms32m",
                f"-Xmx{XMX}m",
                "-XX:ActiveProcessorCount=1",
                "-XX:+UseSerialGC",
                "-Djava.awt.headless=true",
                f"-Djava.io.tmpdir={work}",
                "-classpath",
                str(work) + os.pathsep + classpath,
                "VerifyJavaStructure",
                *inputs,
            ],
            work,
        )
    prefix = "MINECHIP_STRUCTURE "
    found = [line[len(prefix) :] for line in lines if line.startswith(prefix)]
    _need(len(found) == 1, "missing Java verification result")
    version, limit, w, h, d, blocks, entities, palette, props, tiles, placed, placed_entities = (
        json.loads(found[0])
    )
    _need(
        version == 5136 and limit == 48 and tiles == count,
        "unexpected Java version or structure count",
    )
    _need(
        before == _sha(file) and (archive is None or parts_sha == _sha(archive)),
        "structure inputs changed during verification",
    )
    result = dict(
        format="minechip/java-structure-check-1",
        status="PASS",
        scope="Java 26.4 StructureTemplate.load and save. No world placement or redstone simulation.",
        name=file.name,
        sha256=before,
        bytes=file.stat().st_size,
        data_version=version,
        size=[w, h, d],
        blocks=blocks,
        block_entities=entities,
        palette=palette,
        checked_property_values=props,
        structure_block_limit=limit,
        structure_block_compatible=max(w, h, d) <= limit,
        client_sha256=_sha(jar),
        java_version=cfg["java_version"],
        java_source_sha256=_sha(JAVA),
        verifier_sha256=_sha(Path(__file__)),
        heap_limit_mib=XMX,
        active_processors=1,
    )
    if profile != DEFAULT:
        result.update(
            source_version=source_version,
            source_data_version=profile.data_version,
            scope=f"Java 26.4 DataFixer and StructureTemplate round trip from {source_version}. "
            "No old client or world was run.",
        )
    if archive is not None:
        _need((placed, placed_entities) == (blocks, entities), "tile reassembly mismatch")
        result["parts"] = dict(
            name=archive.name,
            sha256=parts_sha,
            count=tiles,
            blocks=placed,
            block_entities=placed_entities,
            reassembly="PASS",
        )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="whole-machine structure .nbt")
    parser.add_argument(
        "--parts", type=Path, help="optional MineChip structure ZIP with placements.csv"
    )
    parser.add_argument("--out", type=Path, help="optional new JSON report file")
    parser.add_argument(
        "--source-version",
        choices=tuple(PROFILES),
        default=DEFAULT.java,
        help="upgrade an older target through 26.4's own structure DataFixer",
    )
    args = parser.parse_args(argv)
    try:
        result = verify(args.file, parts=args.parts, source_version=args.source_version)
        text = json.dumps(result, indent=2, ensure_ascii=False)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x", encoding="utf-8") as destination:
                destination.write(text + "\n")
        print(text)
    except (BadZipFile, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"FAIL | {exc}\n")


if __name__ == "__main__":
    main()
