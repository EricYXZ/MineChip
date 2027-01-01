"""Build a Fabric client mod locally and run it in a separate Mac game directory."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

from minechip.lab import new_world
from rededa.export import runtime
from rededa.export.profiles import target

HERE = Path(__file__).parent
HOME = Path.home() / "Library/Application Support/MineChip"
GAME = HOME / "game"
MOD = GAME / "mods/minechip.jar"
VERSION = "26.4.1"


def game_root():
    return (
        Path(runtime._setting("GAME_ROOT") or Path.home() / "Library/Application Support/minecraft")
        .expanduser()
        .resolve()
    )


def check_loader(*, install=False):
    """Only setup may download. Pin the Maven artifacts including the loader itself."""
    for name, digest in json.loads((HERE / "fabric.json").read_bytes()).items():
        _, rel, _ = runtime._artifact({"name": name})
        dest = runtime._under(HOME / "libraries", rel)
        if dest.is_file() and runtime._hash(dest) == digest:
            continue
        if not install:
            raise ValueError(f"Missing or modified {dest.name}, rerun minecraft setup")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            jar = Path(tmp) / dest.name
            with urlopen("https://maven.fabricmc.net/" + rel, timeout=45) as response:
                jar.write_bytes(response.read(8 * 1024 * 1024))
            runtime._checked(jar, {"sha256": digest})
            jar.replace(dest)


def environment(*, install=False):
    check_loader(install=install)
    root = game_root()
    jdk = runtime._jdk(root, None)
    jars, info = runtime._game(root, version=VERSION, fabric_root=HOME)
    return jdk, os.pathsep.join(map(str, jars)), info


def setup():
    if sys.platform != "darwin":
        raise RuntimeError("This launcher requires macOS")
    if not (game_root() / f"versions/{VERSION}/{VERSION}.jar").is_file():
        raise RuntimeError(f"Run Minecraft Java {VERSION} once in the official launcher")
    jdk, cp, _ = environment(install=True)
    MOD.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=HOME) as tmp:
        classes = Path(tmp) / "classes"
        subprocess.run(
            [
                jdk["javac"],
                "-proc:none",
                "-encoding",
                "UTF-8",
                "-classpath",
                cp,
                "-d",
                classes,
                HERE / "Bridge.java",
            ],
            check=True,
        )
        jar = Path(tmp) / MOD.name
        with ZipFile(jar, "w") as z:
            for path in classes.rglob("*.class"):
                z.write(path, path.relative_to(classes))
            z.writestr(
                "fabric.mod.json",
                json.dumps(
                    dict(
                        schemaVersion=1,
                        id="minechip_bridge",
                        version="1.0.0",
                        environment="client",
                        entrypoints={"client": ["minechip.Bridge"]},
                        depends={"minecraft": VERSION},
                    )
                ),
            )
        jar.replace(MOD)
    print(MOD)


def launch():
    if not MOD.is_file():
        raise RuntimeError("Run python -m minechip.minecraft setup first")
    jdk, cp, info = environment()
    world = GAME / "saves/MineChip"
    if not world.exists():
        with TemporaryDirectory(dir=GAME) as tmp:
            root = Path(tmp)
            new_world.create_flat(
                root / "world",
                dict(top="MineChip", world_name="MineChip MCP", spawn=[0, 59, 0]),
                version=VERSION,
                data_version=target(VERSION).data_version,
            )
            world.parent.mkdir(exist_ok=True)
            (root / "world").rename(world)
    if not (world / "level.dat").is_file():
        raise RuntimeError(f"Missing level.dat in {world}. Refusing to overwrite the world.")
    options = GAME / "options.txt"
    if not options.exists():
        options.write_text(
            f"version:{target(VERSION).data_version}\npauseOnLostFocus:false\nrenderDistance:6\n"
            "simulationDistance:5\nmaxFps:40\nlang:zh_cn\n"
            "onboardAccessibility:false\ntutorialStep:none\n"
        )
    args = [
        jdk["java"],
        "-XstartOnFirstThread",
        "-Xmx2G",
        "-XX:ActiveProcessorCount=4",
        "--enable-native-access=ALL-UNNAMED",
        "--add-exports",
        "java.base/jdk.internal.misc=ALL-UNNAMED",
        "-XX:StackShadowPages=32",
        "-XX:+UnlockDiagnosticVMOptions",
        "-XX:-UseBASE64Intrinsics",
        "-cp",
        cp,
        runtime.MAIN,
        "--version",
        VERSION,
        "--gameDir",
        GAME,
        "--assetsDir",
        info["assets"],
        "--assetIndex",
        info["asset_index"],
        "--username",
        "RedstoneLab",
        "--accessToken",
        "0",
        "--versionType",
        "release",
        "--width",
        "1080",
        "--height",
        "680",
        "--quickPlaySingleplayer",
        world.name,
    ]
    with (GAME / "startup.log").open("wb") as log:
        return subprocess.Popen(
            args,
            cwd=GAME,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
