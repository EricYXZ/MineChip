"""Stage one isolated Java 26.4 strict template placement in a fresh flat world.

Run on a parked-world export beside its implementation.json. By default only
prepare the disposable lab. With --run, start that lab once, wait for it to
exit and audit its closed Anvil files against the template. The resulting
release/ and pasted.zip are inputs for a separate read-only board monitor.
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
from zipfile import ZIP_DEFLATED, ZipFile

import nbtlib as nbt

ROOT = Path(__file__).resolve().parents[1]
JAVA = Path(__file__).with_name("PasteJavaStructure.java").resolve()
sys.path.insert(0, str(ROOT / "src"))
from minechip.lab import new_world
from rededa import anvil, runtime, structure_nbt

FORMAT = "minechip/strict-paste-1"
HEAP = 1536


def _need(ok, detail):
    if not ok:
        raise ValueError(detail)


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json(path, record):
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _meta(file):
    record = json.loads(file.with_name("implementation.json").read_bytes())
    spec = record["files"]["nbt"]
    _need(
        record["format"] == "minechip/implementation-1"
        and record["status"] == "PASS"
        and record["state"] in ("parked-world", "parked-layout")
        and record["data_version"] == 5136
        and record["origin"] == "minimum-xyz",
        "expected a parked Java 26.4 hardware export",
    )
    _need(
        spec["name"] == file.name and spec["sha256"] == _sha(file), "template changed after export"
    )
    _need(
        re.fullmatch(r"[a-z_][a-z0-9_]*", file.stem) and file.stem == record["top"].lower(),
        "unexpected template filename",
    )
    image = structure_nbt.read(file, origin=record["low"])
    size = image["size"]
    low = record["low"]
    _need(
        size == record["size"]
        and [v + n - 1 for v, n in zip(low, size, strict=True)] == record["high"]
        and len(image["blocks"]) == record["blocks"]
        and len(image["block_entities"]) == record["block_entities"]
        and not image["entities"],
        "hardware export metadata mismatch",
    )
    _need(-62 <= low[1] and record["high"][1] <= 319, "cannot make an empty placement volume")
    chunks = {(x // 16, z // 16) for x, _, z in image["blocks"]}
    lamps = {
        pos
        for pos, state in image["blocks"].items()
        if state == "redstone_lamp" or state.startswith("redstone_lamp[")
    }
    panels = {"vex_flash8": 128, "vex_flash8_composter": 128, "vex_snake": 256, "vex_snake_composter": 256}
    if record["top"] in panels:
        count = panels[record["top"]]
        pins = record.get("ports", {}).get("outputs", {})
        _need(
            len(lamps) == count
            and set(pins) == {f"led[{i}]" for i in range(count)}
            and {tuple(v - a for v, a in zip(q, low, strict=True)) for q in lamps}
            == {tuple(q) for q in pins.values()},
            "lamp panel does not match the exported pins",
        )
    return dict(
        format=FORMAT,
        low=low,
        sha256=spec["sha256"],
        blocks=record["blocks"],
        block_entities=record["block_entities"],
        lamp_count=len(lamps),
        chunks=len(chunks),
    )


def _fresh(take):
    _need(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", take), "invalid take name")
    lab = ROOT / "build/lab"
    _need(lab.resolve() == lab, "redirected lab path")
    lab.mkdir(parents=True, exist_ok=True)
    folder = lab / take
    folder.mkdir(exist_ok=False)
    return folder


def _blank(work, low):
    x, y, z = low
    # Keep the flat floor two blocks below the hardware. The spawn is off
    # the board. Supply only geometry to the shared blank-world builder.
    floor = min(58, y - 2)
    with TemporaryDirectory(dir=work) as tmp:
        _json(
            Path(tmp) / "layout.json",
            dict(
                top="structure_trial",
                low=[x, y - 1, z],
                spawn=[x - 8, floor + 1, z - 8],
                world_name="MineChip · Java 26.4 structure trial",
            ),
        )
        new_world.create(work / "saves/chip", Path(tmp))
    file = work / "saves/chip/level.dat"
    level = nbt.load(file)
    level["Data"]["allowCommands"] = nbt.Byte(0)
    level.save()


def _stage(work, file, cfg):
    settings = _meta(file)
    for name in ("classes", "mods", "saves"):
        (work / name).mkdir()
    shutil.copyfile(file, work / "chip.nbt")
    _need(_sha(work / "chip.nbt") == settings["sha256"], "template changed during staging")
    _json(work / "placement.json", settings)
    _blank(work, settings["low"])
    classes = work / "classes"
    cp = Path(cfg["full_cp"]).read_text(encoding="utf-8-sig").strip()
    flags = subprocess.IDLE_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    subprocess.run(
        [
            cfg["javac"],
            "-J-Xms8m",
            "-J-Xmx96m",
            "-J-XX:ActiveProcessorCount=1",
            f"-J-Djava.io.tmpdir={work}",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-classpath",
            cp,
            "-d",
            str(classes),
            str(JAVA),
        ],
        cwd=work,
        check=True,
        creationflags=flags,
        timeout=120,
    )
    descriptor = dict(
        schemaVersion=1,
        id="minechip_paste_trial",
        version="1.0.0",
        environment="client",
        entrypoints=dict(client=["minechip.trial.PasteJavaStructure"]),
        depends={"minecraft": "26.4", "fabric-api": "*"},
    )
    with ZipFile(work / "mods/paste.jar", "x", ZIP_DEFLATED) as archive:
        archive.writestr("fabric.mod.json", json.dumps(descriptor))
        for path in sorted(classes.rglob("*.class")):
            archive.write(path, path.relative_to(classes).as_posix())
    shutil.copyfile(cfg["fabric_api"], work / "mods" / Path(cfg["fabric_api"]).name)
    (work / "options.txt").write_text(
        "\n".join(
            [
                "version:5136",
                'graphicsPreset:"custom"',
                "chunkSectionFadeInTime:0.0",
                "maxFps:10",
                "renderDistance:3",
                "simulationDistance:5",
                "pauseOnLostFocus:false",
                "soundCategory_master:0.0",
                "fullscreen:false",
                "lang:zh_cn",
                "onboardAccessibility:false",
                "skipMultiplayerWarning:true",
                "tutorialStep:none",
                "enableVsync:false",
                "inactivityFpsLimit:minimized",
                "clouds:false",
                "mipmapLevels:0",
                "",
            ]
        ),
        encoding="ascii",
    )
    return settings


def _launch(work, cfg):
    # Keep this optional developer-only dependency out of normal exports.
    import psutil

    _need(
        psutil.virtual_memory().available >= (HEAP + 512) * 1024**2,
        "insufficient available RAM for the isolated trial",
    )
    cp = Path(cfg["client_cp"]).read_text(encoding="utf-8-sig").strip()
    command = [
        cfg["javaw"],
        f"-Xmx{HEAP}M",
        "-XX:ActiveProcessorCount=2",
        "--enable-native-access=ALL-UNNAMED",
        "--add-exports",
        "java.base/jdk.internal.misc=ALL-UNNAMED",
        "-XX:StackShadowPages=32",
        "-XX:+UnlockDiagnosticVMOptions",
        "-XX:-UseBASE64Intrinsics",
        "-cp",
        cp,
        cfg["main_class"],
        "--version",
        cfg["version_id"],
        "--gameDir",
        str(work),
        "--assetsDir",
        cfg["assets"],
        "--assetIndex",
        str(cfg["asset_index"]),
        "--username",
        "RedstoneLab",
        "--accessToken",
        "0",
        "--versionType",
        "release",
        "--width",
        "640",
        "--height",
        "400",
        "--quickPlaySingleplayer",
        "chip",
    ]
    extra = {}
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        extra = dict(startupinfo=startup, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    with (work / "game.log").open("xb") as log, (work / "game.err").open("xb") as err:
        with subprocess.Popen(command, cwd=work, stdout=log, stderr=err, **extra) as child:
            (work / "pid.txt").write_text(str(child.pid) + "\n", encoding="ascii")
            try:
                code = child.wait(timeout=900)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
    _need(code == 0, f"isolated client exit {code}, see {work / 'game.log'}")


def _audit(world, file, origin):
    """Independently scan occupied chunks, including empty cells between nets."""
    image = structure_nbt.read(file, origin=origin)
    blocks = image["blocks"]
    comparators = {q: int(t["OutputSignal"]) for q, t in image["block_entities"].items()}
    chunks = {(x // 16, z // 16) for x, _, z in blocks}
    tickets = nbt.load(world / "dimensions/minecraft/overworld/data/minecraft/chunk_tickets.dat")
    forced = [
        tuple(map(int, row["chunk_pos"]))
        for row in tickets["data"]["tickets"]
        if row["type"] == "minecraft:forced"
    ]
    _need(
        len(forced) == len(chunks) and set(forced) == chunks,
        "saved chunk tickets differ from footprint",
    )
    _need(
        not nbt.load(world / "data/minecraft/game_rules.dat")["data"][
            "minecraft:command_blocks_work"
        ],
        "unexpected command-block setting",
    )
    lo = origin
    hi = [a + b - 1 for a, b in zip(origin, image["size"], strict=True)]
    count = lamps = 0
    observed = {}
    for cx, cz in sorted(chunks):
        lower = (max(lo[0], 16 * cx), lo[1], max(lo[2], 16 * cz))
        upper = (min(hi[0], 16 * cx + 15), hi[1], min(hi[2], 16 * cz + 15))
        snap = anvil._scan(world, lower, upper, 0)
        _need(
            set(snap.versions) == {5136} and not snap.ticks,
            "pending ticks or incorrect chunk version",
        )
        for q, actual in snap.blocks.items():
            if actual == "redstone_lamp" or actual.startswith("redstone_lamp["):
                lamps += 1
            # Java omits the default composter level in a mixed palette.
            if blocks.get(q) == "composter[level=0]" and actual == "composter":
                continue
            if blocks.get(q) != actual:
                raise ValueError(f"closed world at {q}: expected {blocks.get(q)!r}, got {actual!r}")
        count += len(snap.blocks)
        observed.update(snap.comparators)
    _need(
        count == len(blocks) and observed == comparators,
        "incomplete Anvil geometry or comparator state",
    )
    return dict(
        blocks=count,
        lamp_count=lamps,
        block_entities=len(observed),
        forced_chunks=len(chunks),
        pending_ticks=0,
        command_blocks_work=False,
        data_version=5136,
    )


def _finish(work, settings, top):
    status = json.loads((work / "paste-status.json").read_bytes())
    _need(
        status["status"] == "PASS"
        and status["template_sha256"] == settings["sha256"]
        and status["blocks"] == settings["blocks"]
        and status["block_entities"] == settings["block_entities"]
        and status["lamp_count"] == settings["lamp_count"]
        and status["forced"] == settings["chunks"]
        and status["strict_flags"] == 818
        and status["quiet_ticks"] >= 48
        and not status["pending"]
        and not (work / "failure.txt").exists(),
        "strict placement failed: " + status.get("detail", "see failure.txt"),
    )
    _need(_sha(work / "chip.nbt") == settings["sha256"], "trial input changed")
    source = work / "saves/chip"
    clean = work / "release"
    shutil.copytree(
        source,
        clean,
        ignore=shutil.ignore_patterns("players", "playerdata", "session.lock", "level.dat_old"),
    )
    level = nbt.load(clean / "level.dat")
    level["Data"].pop("singleplayer_uuid", None)
    level["Data"].pop("Player", None)
    level["Data"]["DataPacks"]["Enabled"] = nbt.List[nbt.String](["vanilla"])
    level.save()
    _need(
        not any(p.is_file() for p in (clean / "datapacks").rglob("*")),
        "unexpected world pack files",
    )
    report = _audit(clean, work / "chip.nbt", settings["low"])
    _need(report["lamp_count"] == settings["lamp_count"], "changed lamp count after saving")
    archive = work / "pasted.zip"
    with ZipFile(archive, "x", ZIP_DEFLATED) as z:
        for p in sorted(clean.rglob("*")):
            if p.is_file():
                z.write(p, f"MineChip-{top}-structure/" + p.relative_to(clean).as_posix())
    with ZipFile(archive) as z:
        _need(z.testzip() is None, "invalid trial archive")
    result = dict(
        format=FORMAT,
        status="PASS",
        scope="Fresh strict template paste and closed-world audit. RUN never toggled.",
        template_sha256=settings["sha256"],
        archive_sha256=_sha(archive),
        low=settings["low"],
        lab=work.name,
        java_source_sha256=_sha(JAVA),
        trial_sha256=_sha(Path(__file__)),
        placement=status,
        saved=report,
    )
    _json(work / "paste.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--take", required=True, help="fresh directory name under build/lab")
    parser.add_argument("--run", action="store_true", help="launch and close this isolated trial")
    args = parser.parse_args(argv)
    try:
        cfg = runtime.load()
        file = args.file.resolve(strict=True)
        work = _fresh(args.take)
        settings = _stage(work, file, cfg)
        print(
            f"STAGED | {work} | {settings['blocks']} blocks, {settings['chunks']} chunks",
            flush=True,
        )
        if args.run:
            _launch(work, cfg)
            print(json.dumps(_finish(work, settings, file.stem), indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"FAIL | {error}\n")


if __name__ == "__main__":
    main()
