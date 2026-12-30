"""Rebuild the release examples with Weave 3 and audit supplied historical archives."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import stat
import tempfile
from zipfile import ZipFile

from rededa import anvil, closure, lvs, weave

ROOT = Path(__file__).resolve().parents[1]
DESIGNS = ("full_adder", "alu", "counter", "add4")


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _json(out, name):
    return json.loads((out / (name + ".json")).read_bytes())


def _rebuild(source, out):
    """Prove fresh physical outputs without modifying the evidence being checked."""
    report = weave.compile_chip([source], source.stem, out, display=False)
    _require(
        report["format"] == "weave/3" and report["engine"] == "native"
        and report["formal"]["status"] == "PROVED",
        f"{source.name} failed native verification",
    )
    preflight = closure.preflight(out, derive=True)
    _require(preflight["timing"]["status"] == "PASS", "unverified timing")
    layout = _json(out, "layout")
    fresh = lvs.extract(layout)
    _require(
        json.loads(json.dumps(fresh.graph)) == _json(out, "physical"),
        f"{source.name} physical graph changed on extraction",
    )
    print(f"{source.stem} | Weave 3 | {report['blocks']} blocks | PROVED")
    return fresh


def _legacy_traces(out, report, reference):
    """Replay the archived stimulus through a newly proved realization of the RTL."""
    top = report["top"]
    _require(top in DESIGNS, "unknown historical release example")
    source = ROOT / "examples" / (top + ".sv")
    _require(source.read_bytes() == (out / "input.sv").read_bytes(), "historical RTL changed")
    _require(report["game"]["status"] == "PASS", "historical game receipt is missing")
    layout = _json(out, "layout")
    vectors = _json(out, "vectors")
    _require(vectors and len(vectors) == report["vectors"], "wrong historical vector count")
    _require(len(layout["blocks"]) == report["blocks"], "historical layout size changed")
    graph = reference.graph
    _require(
        layout["top"] == top and layout["outputs"].keys() == graph["outputs"].keys()
        and set(layout["inputs"]) == set(graph["inputs"]) | ({graph["clock"]} if graph["clock"] else set()),
        "historical port map changed",
    )
    state = dict.fromkeys(graph["state"], 0)
    clock = graph["clock"]
    previous = 0
    exercised = set()
    for bits, expected in vectors:
        _require(not set(bits + expected) - set("01"), "nonbinary historical vector")
        values = dict(zip(layout["inputs"], map(int, bits), strict=True))
        high = values.pop(clock) if clock else 0
        if high and not previous:
            exercised.add((tuple(state.values()), tuple(values.values())))
            state = reference.values(values, state)["next"]
        elif not clock:
            exercised.add(bits)
        previous = high
        observed = reference.values(values, state)["outputs"]
        _require(
            "".join(str(observed[name]) for name in layout["outputs"]) == expected,
            "historical vector differs from the re-proved RTL",
        )
    _require(
        len(exercised) == 1 << (len(graph["inputs"]) + len(state))
        and not previous and not any(state.values()),
        "incomplete archived coverage or missing return to zero",
    )
    for phase in ("placed", "reloaded"):
        with (out / (phase + ".csv")).open(encoding="utf-8-sig", newline="") as f:
            for row, (bits, expected) in zip(csv.DictReader(f), [*vectors, vectors[0]], strict=True):
                _require(
                    (row["inputs"], row["expected"], row["observed"], row["status"])
                    == (bits, expected, expected, "PASS")
                    and len(row["cell_power_hex"]) == len(layout["cells"])
                    and not (set(row["cell_power_hex"].lower()) - set("0123456789abcdef")),
                    f"{phase} evidence differs from its physical probes",
                )
    return layout


def _legacy(out, report, reference, *, installed=False):
    """Check the measured dust-era world in place. Never execute archived code."""
    from minechip.verify import _nbt

    layout = _legacy_traces(out, report, reference)
    top = report["top"]
    archive = out / (top + ".zip")
    result = anvil.audit(archive, layout)
    _require(result["status"] == "PASS", f"historical Anvil mismatch: {result['differences'][:3]}")
    world_blocks = anvil.read_blocks(archive, result["box"]["low"], result["box"]["high"])
    probes = {}
    for line in (out / "readback.txt").read_text(encoding="utf8").splitlines():
        position, block = line.split(" Block{minecraft:")
        pos = tuple(map(int, position.split(", ")))
        _require(pos not in probes and pos in world_blocks, "duplicate or unbound archived probe")
        probes[pos] = anvil._parse(block.replace("}", ""))
        _require(probes[pos] == anvil._parse(world_blocks[pos]), "archived block readback changed")
    # Old probes also sampled signs and their pedestals. Their complete
    # state must match the save, and Anvil must recognize each decoration.
    expected = {tuple(b[:3]) for b in layout["blocks"]}
    extras = {tuple(b[:3]) for b in result["allowed_extras"]}
    _require(expected <= probes.keys() <= expected | extras, "incomplete or unbound archived readback")
    with ZipFile(archive) as world:
        _require(world.testzip() is None, "historical ZIP failed CRC check")
        names, roots = set(), set()
        for item in world.infolist():
            filename = item.filename.rstrip("/")
            parts = filename.split("/")
            _require(
                "\\" not in filename and ":" not in filename
                and all(p and p not in {".", ".."} and p == p.rstrip(" .") for p in parts)
                and not stat.S_ISLNK(item.external_attr >> 16) and filename.casefold() not in names
                and "players" not in parts and "session.lock" not in parts
                and (item.is_dir() or "datapacks" not in parts),
                "unsafe ZIP member or player data in the historical save",
            )
            names.add(filename.casefold())
            roots.add(parts[0])
        _require(len(roots) == 1, "expected one archived world")
        folder = roots.pop()
        _require(folder == Path(report["game"]["save"].replace("\\", "/")).name,
                 "historical archive folder differs from receipt")
        data = _nbt(world, folder + "/level.dat")["Data"]
        rules = _nbt(world, folder + "/data/minecraft/game_rules.dat")["data"]
        _require(
            str(data["Version"]["Name"]) == "26.4"
            and list(data["DataPacks"]["Enabled"]) == ["vanilla"]
            and not int(rules["minecraft:command_blocks_work"])
            and "singleplayer_uuid" not in data and "Player" not in data,
            "archived world is not a clean, command-free Java 26.4 save",
        )
        if installed:
            from rededa import runtime

            saves = runtime.saves().resolve()
            target = (saves / folder).resolve()
            _require(target.parent == saves and target.is_dir(), "invalid installed world")
        for item in world.infolist():
            if installed and not item.is_dir():
                file = (target.parent / item.filename).resolve()
                _require(
                    file.is_relative_to(target) and file.read_bytes() == world.read(item),
                    "installed archive content changed",
                )
    print(f"{top} | historical Java traces and archive verified")


def verify(archives=(), *, installed=False):
    """A clean checkout can run the offline check without local game saves."""
    with tempfile.TemporaryDirectory(prefix="minechip-rebuild-") as tmp:
        reference = {
            top: _rebuild(ROOT / "examples" / (top + ".sv"), Path(tmp) / top)
            for top in DESIGNS
        }
        for folder in archives:
            out = Path(folder).resolve()
            report = _json(out, "report")
            if not report.get("format"):
                _require(report.get("top") in reference, "unknown release archive")
                _legacy(out, report, reference[report["top"]], installed=installed)
            else:
                from minechip.verify import verify as verify_project

                result = verify_project(out, installed=installed, rtl=True)
                _require(result["status"] == "PASS", f"{out} archive verification failed")
                print(f"{out.name} | verified archive")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="*", type=Path, help="existing release directories with ZIPs")
    parser.add_argument("--installed", action="store_true", help="compare installed world files")
    args = parser.parse_args()
    if args.installed and not args.archives:
        parser.error("--installed requires an archive directory")
    verify(args.archives, installed=args.installed)
