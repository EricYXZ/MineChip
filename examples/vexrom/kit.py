"""Bundle tested VexRiscv hardware, software, real captures and run evidence.

Only explicit artifacts are published. Never copy a working directory, a game
installation, or a player's active world. The filenames inside each hardware
directory match its implementation manifest.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import zipfile

from minechip.flash import load_image

HERE = Path(__file__).resolve().parent
TOP = "vex_flash8"
VARIANTS = (
    ("factory", "flash8", "flash8", "出厂程序", "火把 ROM · 先左后右", 94, ""),
    (
        "paired",
        "paired",
        "paired-projection",
        "交替程序",
        "同一主板 · 交替下落",
        98,
        "-paired-idle",
    ),
    ("composter", "analog8", "analog8", "堆肥桶实验", "多电平 ROM · 出厂程序", 94, "-analog"),
)


def require(ok, why):
    if not ok:
        raise ValueError("Ember kit: " + why)


def digest(data):
    return sha256(data).hexdigest()


def read(file):
    return json.loads(file.read_bytes())


def checked(file, expected):
    data = file.read_bytes()
    require(digest(data) == expected, "content mismatch in " + file.name)
    return data


def check_variant(folder, official, java, trial, edges):
    """Require the same program and blocks in the three independent readbacks."""
    files = {}
    root = folder / "exports"
    index = root / "implementation.json"
    manifest = read(index)
    files["implementation.json"] = checked(index, official["implementation_sha256"])
    name = TOP + ("_composter" if folder.name == "analog8" else "")
    require(
        manifest["top"] == official["top"] == name
        and manifest["size"] == official["size"]
        and manifest["state"] in {"parked-world", "parked-layout"},
        "wrong layout",
    )
    meta = manifest["files"]
    for key, suffix in (("litematic", ".litematic"), ("nbt", ".nbt"), ("parts", "-structures.zip")):
        filename = name + suffix
        require(meta[key]["name"] == filename, "unexpected filename")
        files[filename] = checked(root / filename, meta[key]["sha256"])
    require(
        official["sha256"] == meta["litematic"]["sha256"]
        and official["parts_sha256"] == java["parts"]["sha256"] == meta["parts"]["sha256"]
        and official["parts"] == java["parts"]["count"] == meta["parts"]["count"]
        and official["entities"] == manifest["block_entities"] == java["block_entities"]
        and official["blocks"] == manifest["blocks"] == java["blocks"]
        and java["parts"]["reassembly"] == "PASS",
        "loader readback differs",
    )
    report = read(trial / "verify.json")
    recovered = read(trial / "readback.json")
    paste = read(trial / "paste.json")
    game = report["game"]
    require(
        all(
            x["status"] == "PASS"
            for x in [manifest, official, java, report, recovered, paste, game]
        )
        and game["mode"] == "blind-run-only"
        and game["edges"] == edges
        and game["updates"] == 32
        and game["register_bits"] == 438
        and java["sha256"]
        == meta["nbt"]["sha256"]
        == paste["template_sha256"]
        == report["template_sha256"]
        and paste["archive_sha256"] == report["archive_sha256"]
        and paste["saved"]["pending_ticks"] == 0,
        "paste or blind CPU trial incomplete",
    )
    source = folder / "firmware"
    image = load_image(source / "well.S")[0]
    for f in ("well.S", "well.lst", "program.hex", "program.bin"):
        files["firmware/" + f] = (source / f).read_bytes()
    require(
        files["firmware/program.bin"] == image.binary()
        and files["firmware/program.hex"] == image.hex().encode("ascii")
        and files["firmware/well.lst"] == image.listing().encode("utf-8")
        and recovered["words"] == list(image.words)
        and official["program_words"] == 64
        and digest(files["firmware/program.hex"])
        == recovered["hex_sha256"]
        == official["program_sha256"]
        == report["program_sha256"],
        "firmware mismatch",
    )
    for f, key in (("raw-trace.csv", "raw_samples_sha256"), ("rom-reads.csv", "rom_reads_sha256")):
        files["evidence/" + f] = checked(trial / f, game[key])
    for f in ("run-trace.csv", "initial-rom.csv", "readback.json", "verify.json", "paste.json"):
        files["evidence/" + f] = (trial / f).read_bytes()
    return files, manifest, report


def row(label, title, detail, manifest):
    items = manifest["files"]
    parts = items["parts"]["count"]
    links = []
    for key, caption in (
        ("litematic", "投影 .litematic"),
        ("nbt", "整片 .nbt"),
        ("parts", f"{parts} 片结构"),
        ("world", "世界 .zip"),
    ):
        file = items[key]["name"] if key != "world" else "world.zip"
        cls = ' class="primary"' if key == "litematic" else ""
        links.append(
            f'<a{cls} href="{label}/{file}" download="{label}-{file}" aria-label="{title} · {caption}">{caption} ↓</a>'
        )
    return (
        f'<div class="row"><div><h3>{title}</h3><small>{detail}</small></div>{"".join(links)}</div>'
    )


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in {"href", "src", "poster"} and not v.startswith("#"):
                self.targets.append(v)


def verify_directory(path):
    """Verify the distributed checksums, offline landing-page links and directory scope."""
    path = Path(path)
    lines = (path / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    table = {}
    for line in lines:
        signature, key = line.split("  ", 1)
        require(
            re.fullmatch("[0-9a-f]{64}", signature)
            and key not in table
            and all(p not in ("", ".", "..") for p in key.split("/"))
            and ":" not in key
            and "\\" not in key,
            "bad checksum entry",
        )
        table[key] = signature
    actual = {f.relative_to(path).as_posix() for f in path.rglob("*") if f.is_file()}
    require(actual == set(table) | {"SHA256SUMS.txt"}, "missing or unexpected files")
    for key, signature in table.items():
        file = path / key
        require(file.resolve().is_relative_to(path.resolve()), "redirected file")
        checked(file, signature)
    links = _Links()
    links.feed((path / "index.html").read_text(encoding="utf-8"))
    require(all(name in actual for name in links.targets), "broken download link")
    return {**table, "SHA256SUMS.txt": digest((path / "SHA256SUMS.txt").read_bytes())}


def package(work, analog_world, out):
    work, out = Path(work), Path(out)
    target = out.with_name(out.name + ".zip")
    require(not out.exists() and not target.exists(), "choose a new folder")
    results = work / "results"
    evidence = HERE / "evidence"
    packets = {}
    rows = []
    for p in sorted(evidence.glob("*.json")):
        packets["evidence/" + p.name] = p.read_bytes()
    official = read(evidence / "litematica.json")["results"]
    board = read(work / "flash8" / "closure.json")
    burn = read(work / "paired" / "flash.json")
    audit = read(evidence / "native-audit.json")
    require(
        board["status"] == "CLOSED"
        and board["program_rom"]["socket"]["status"] == "PROVED"
        and burn["status"] == "VERIFIED"
        and burn["source_sha256"] == board["archive_sha256"]
        and audit["status"] == audit["match"]["status"] == "PASS"
        and audit["match"]["archive_sha256"] == board["archive_sha256"]
        and audit["hardware"]["socket"]["cpu_sha256"] == burn["cpu_sha256"],
        "different CPU builds",
    )
    for label, project, reader, title, detail, edges, suffix in VARIANTS:
        folder = work / project
        trial = results / ("nbt-" + ("flash8" if label == "factory" else project) + "-run")
        java = results / ("java-structure" + suffix + ".json")
        files, manifest, report = check_variant(folder, official[reader], read(java), trial, edges)
        require(report == read(evidence / f"nbt-{label}.json"), "unrecognized CPU run")
        world = folder / (TOP + ".zip")
        if label == "composter":
            world = Path(analog_world)
            signature = report["archive_sha256"]
        else:
            signature = (board if label == "factory" else burn)["archive_sha256"]
        files["world.zip"] = checked(world, signature)
        files["evidence/java-structure.json"] = java.read_bytes()
        for file, content in files.items():
            packets[label + "/" + file] = content
        rows.append(row(label, escape(title), escape(detail), manifest))
    for f in (
        "closure.json",
        "clock-audit.json",
        "osc-activity.csv",
        "rom-reads.csv",
        "run-trace.csv",
        "formal/equivalence.json",
        "socket-formal/equivalence.json",
        "program-rom.json",
    ):
        packets["factory/board/" + f] = (work / "flash8" / f).read_bytes()
    for f in ("changes.json", "flash.json", "readback.json"):
        packets["paired/board/" + f] = (work / "paired" / f).read_bytes()
    packets["composter/board/assembly.json"] = (work / "analog8/assembly.json").read_bytes()
    ui = read(results / "flash8-ui/report.json")
    film = read(results / "ember-flash.film.json")
    trace = read(results / "vex-ab/ab.json")
    require(
        ui["status"] == film["status"] == trace["status"] == "PASS"
        and not ui["errors"]
        and film["verified_lamp_pixels"]["samples"] == 4096
        and trace["new"]["archive_sha256"] == film["world_sha256"] == board["archive_sha256"],
        "unverified media",
    )
    packets["replay.html"] = checked(results / "flash8.html", ui["html_sha256"])
    packets["run.mp4"] = checked(results / "ember-flash.mp4", film["mp4_sha256"])
    packets["evidence/trace.csv"] = checked(results / "vex-ab/trace.csv", trace["csv_sha256"])
    for f in (
        "flash8-ui/report.json",
        "ember-flash.film.json",
        "vex-ab/ab.json",
        "flash8-trace.json",
    ):
        packets["evidence/" + Path(f).name] = (results / f).read_bytes()
    shots = {s["name"]: s["sha256"] for s in film["photos"]}
    for f in ("programmer.png", "edge-00082.png", "edge-00084.png"):
        packets["photos/" + f] = checked(results / "flash-frames" / f, shots[f])
    for f in ("layer-stack.png", "rom-array.png", "die-top.png"):
        packets["photos/" + f] = (results / "flash-aerial" / f).read_bytes()
    for f in ("flash_open.sv", "VexRiscv_flash.v"):
        packets["rtl/" + f] = checked(
            HERE / f, next(s["sha256"] for s in audit["phase"]["sources"] if s["name"] == f)
        )
    upstream = HERE.parent / "vexriscv/upstream"
    notices = [
        "MineChip / Ember Well",
        "https://github.com/SpinalHDL/VexRiscv",
        "https://github.com/litex-hub/pythondata-cpu-vexriscv/tree/642ecfed1c84460555d6d803d660cc60cfc1ecb6",
        "The included VexRiscv variant is adapted for a four-register redstone target.",
        "Minecraft is a trademark of Mojang and Microsoft. This is an independent project.",
    ]
    for name in ("LICENSE.VexRiscv", "LICENSE.LiteX"):
        notices.append((upstream / name).read_text(encoding="utf8"))
    packets["LICENSES.txt"] = "\n\n".join(notices).encode()
    packets["index.html"] = (
        (HERE / "kit.html").read_text(encoding="utf8").replace("@@ROWS@@", "\n".join(rows)).encode()
    )
    packets["README.txt"] = (HERE / "quickstart.txt").read_bytes()
    checks = []
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent, prefix=".ember-kit-") as temp:
        stage = Path(temp) / "package"
        for key, data in sorted(packets.items()):
            if key.endswith((".json", ".csv", ".html", ".txt")):
                require(
                    not re.search(
                        rb"(?i)(?:[a-z]:[\\/]+(?:users|project)|file://[a-z/]|/users/)", data
                    ),
                    "unexpected local path in " + key,
                )
            file = stage / key
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
            checks.append(f"{digest(data)}  {key}\n")
        (stage / "SHA256SUMS.txt").write_bytes("".join(checks).encode())
        entries = verify_directory(stage)
        temporary = Path(temp) / "export.zip"
        with zipfile.ZipFile(temporary, "x") as z:
            for key in sorted(entries):
                info = zipfile.ZipInfo("MineChip-Ember/" + key, date_time=(1980, 1, 1, 0, 0, 0))
                info.external_attr = 0o100644 << 16
                z.writestr(
                    info,
                    (stage / key).read_bytes(),
                    compress_type=zipfile.ZIP_DEFLATED,
                    compresslevel=6,
                )
        with zipfile.ZipFile(temporary) as z:
            require(
                len(z.namelist()) == len(entries)
                and all(digest(z.read("MineChip-Ember/" + k)) == sha for k, sha in entries.items()),
                "ZIP mismatch",
            )
        stage.rename(out)
        temporary.rename(target)
    return dict(
        status="PASS",
        files=len(entries),
        sha256=digest(target.read_bytes()),
        size=target.stat().st_size,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("build/ember"))
    parser.add_argument(
        "--analog-world", type=Path, default=Path("build/lab/nbt_analog_01/pasted.zip")
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.verify:
        print("PASS", len(verify_directory(args.out)), "files")
    else:
        print(package(args.work, args.analog_world, args.out))


if __name__ == "__main__":
    main()
