"""Bind a production chip to its complete signoff and quiescent release.

Only text enters a portable trial. The placement script is stored as plain
text and any binary firmware is reconstructed from its signed public words.
No world, launcher, release ZIP, or generated game executable is archived.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from minechip import verify as verification
from rededa import clockaudit, closure
from rededa.pnr.program_rom import Shape
from rededa.verify import evidence_audit
from tools.weave3_micro.meter import digest, require
from tools.weave3_projection import check_projection
from tools.weave3_replay import DEFAULT as PUBLISHED

from . import lab_io as io

LEGACY_RECEIPT = "minechip/hybrid-production-1"
RECEIPT = "minechip/hybrid-production-2"

# These are SHA-256 commitments to the published CLOSED receipts in 0b6a9e0,
# not names of designs or pins. Both geometry and the placed world are bound.
BASELINES = {
    "3e76ab088c081edb6ab825cfa8ee972c624f83426f159482d60edb0a42237278": (186, 106343856),
    "8bd202b5c9316912ec34e389a3db71d17c7329cf0f048ef42718964a7c51a7c7": (240, 125224718),
}
BASE_FILES = (
    "closure.json",
    "signoff.json",
    "report.json",
    "fab_status.json",
    "audit.json",
    "initial.csv",
    "readback.txt",
    "readback.csv",
    "pin-audit.json",
    "source-map.json",
    "macro-audit.json",
    "frame-audit.json",
    "clock-audit.json",
    "clock-skew.csv",
    "clock-hold.csv",
    "run-trace.csv",
    "bank-pulses.csv",
    "gated-windows.csv",
    "rom-reads.csv",
    "osc-status.json",
    "osc-events.csv",
    "osc-activity.csv",
    "osc-wallclock.csv",
    "reloaded_wallclock.csv",
    "macro-lvs.json",
    "coverage.json",
    "showcase.json",
)
MANUAL = ("placed", "reloaded")
MANUAL_SUFFIXES = (
    ".csv",
    "_timing.csv",
    "_activity.csv",
    "_events.csv",
    "_states.csv",
    "_initial.csv",
    "_status.json",
)
PLACEMENT = "place.mcfunction"
FIRMWARE = "firmware/program.bin"
IMAGE_ROOTS = {FIRMWARE: "", "bare/" + FIRMWARE: "bare"}
NONPORTABLE = {".zip", ".dat", ".mca", ".bin", ".exe", ".jar"}


def safe(root, name):
    """A signed key is still an untrusted relative path at replay time."""
    require(
        isinstance(name, str)
        and name
        and "\\" not in name
        and ":" not in name
        and not PureWindowsPath(name).drive
        and not PurePosixPath(name).is_absolute()
        and all(part not in ("", ".", "..") for part in name.split("/")),
        "unsafe evidence name",
    )
    p = root / name
    require(
        p.resolve().is_relative_to(root.resolve()) and not p.is_symlink(), "escaped evidence root"
    )
    return p


def inventory(folder):
    result = {}
    for p in sorted(folder.rglob("*")):
        require(not p.is_symlink(), "linked evidence file")
        if p.is_file():
            result[p.relative_to(folder).as_posix()] = digest(p)
    return result


def copy(src, dest, name, alias=None):
    source, target = safe(src, name), safe(dest, alias or name)
    target.parent.mkdir(parents=True, exist_ok=True)
    require(source.is_file() and not target.exists(), f"missing or repeated {name}")
    shutil.copyfile(source, target)
    require(digest(source) == digest(target), f"copy differs at {name}")


def _program_bytes(folder):
    shape = Shape.pins(io.read(folder / "program-rom.json"))
    words = (folder / "firmware/program.hex").read_text(encoding="ascii").splitlines()
    require(
        words and all(len(w) == shape.digits and re.fullmatch("[0-9a-fA-F]+", w) for w in words),
        "bad firmware image",
    )
    return shape.binary([int(w, 16) for w in words])


def copy_board(source, target):
    sign = io.read(source / "signoff.json")
    target.mkdir(parents=True, exist_ok=False)
    names = set(sign["bindings"])
    names.update(k for k in BASE_FILES if (source / k).is_file())
    names.update(role + suffix for role in MANUAL for suffix in MANUAL_SUFFIXES)
    # Master manifests also bind their human-readable views. The production
    # signoff table omits those and the separate, post-release retention run.
    for sub in ("cold", "retention", "masters", "bare/masters"):
        names.update(
            p.relative_to(source).as_posix()
            for p in (source / sub).rglob("*")
            if p.is_file() and p.suffix != ".log"
        )
    for name in sorted(names):
        if name in sign["bindings"]:
            require(
                digest(safe(source, name)) == sign["bindings"][name],
                f"changed signed artifact {name}",
            )
        if name in IMAGE_ROOTS:
            require(
                _program_bytes(source / IMAGE_ROOTS[name]) == (source / name).read_bytes(),
                f"changed firmware bytes at {name}",
            )
            continue
        require(
            Path(name).suffix.lower() not in NONPORTABLE,
            "nonportable release content",
        )
        copy(
            source, target, name, name + ".txt" if name.endswith((".html", ".mcfunction")) else name
        )


@contextmanager
def materialize(folder):
    """Reconstruct a private verifier sandbox, never edit an archived receipt."""
    with TemporaryDirectory(prefix="chip-proof-") as temp:
        root = Path(temp)
        sign = io.read(folder / "signoff.json")
        for p in sorted(folder.rglob("*")):
            require(not p.is_symlink(), "linked receipt")
            if p.is_file():
                require(p.suffix.lower() not in NONPORTABLE, "nonportable receipt input")
                key = p.relative_to(folder).as_posix()
                copy(
                    folder,
                    root,
                    key,
                    key[:-4] if key.endswith((".html.txt", ".mcfunction.txt")) else key,
                )
        for key, sub in IMAGE_ROOTS.items():
            if key in sign["bindings"]:
                with (root / key).open("xb") as out:
                    out.write(_program_bytes(root / sub))
                require(
                    digest(root / key) == sign["bindings"][key],
                    f"reconstructed image differs at {key}",
                )
        yield root


def verify_anchor(board):
    seal_hash = digest(board / "closure.json")
    require(seal_hash in BASELINES, "not a registered 0b6a9e0 CLOSED denominator")
    seal = io.read(board / "closure.json")
    reference = safe(PUBLISHED / "cold", seal["top"])
    require(
        digest(reference / "closure.json") == seal_hash
        and digest(reference / "signoff.json")
        == digest(board / "signoff.json")
        == seal["signoff_sha256"],
        "reference does not match the published cold run",
    )
    return BASELINES[seal_hash]


def world(source, dest, board):
    """Make a fresh, byte-identical local clone from the selected signed ZIP."""
    top = board["top"]
    bundle = safe(source, top + ".zip")
    require(digest(bundle) == board["archive_sha256"], "changed clean world ZIP")
    dest.mkdir(parents=True, exist_ok=False)
    names = set()
    roots = set()
    with ZipFile(bundle) as archive:
        for item in archive.infolist():
            root, sep, name = item.filename.partition("/")
            require(
                sep
                and root
                and root not in (".", "..")
                and "\\" not in root
                and ":" not in root
                and not item.is_dir()
                and (item.external_attr >> 16) & 0o170000 != 0o120000
                and name.casefold() not in names,
                "unsafe or duplicate world member",
            )
            roots.add(root)
            names.add(name.casefold())
            p = safe(dest, name)
            p.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as src, p.open("xb") as out:
                shutil.copyfileobj(src, out)
    require(
        len(roots) == 1
        and (dest / "level.dat").is_file()
        and digest(bundle) == board["archive_sha256"],
        "incomplete signed clean world",
    )
    return io.sha(inventory(dest))


def _manual_samples(folder, cases, initial, forecast, chunks, expected):
    """Recheck both complete loads using the production counter convention.

    Equal settled probe traces are mandatory. Each load's events and
    activity rows are independently checked by _trial. The signed activity
    summary belongs to the reloaded run, as in minechip.verify.
    """
    totals, probes = {}, set()
    for role in MANUAL:
        totals[role], sha = verification._trial(folder, role, cases, initial, forecast, chunks)
        probes.add(sha)
    require(len(probes) == 1, "unequal settled internal probes between loads")
    require(totals["reloaded"] == expected, "reloaded counters differ from the signed summary")
    return probes.pop()


def _manual(folder, layout, report, seal):
    game = report["game"]
    audit = io.read(folder / "audit.json")
    fab = io.read(folder / "fab_status.json")
    pos = {tuple(r[:3]) for r in layout["blocks"]}
    n = len(pos)
    commands = (folder / PLACEMENT).read_text(encoding="utf-8-sig").splitlines()
    require(
        audit["status"] == fab["status"] == "PASS"
        and audit["netlist_match"]
        and audit["snapshot_sha256"] == seal["snapshot_sha256"]
        and audit["physical_graph_sha256"] == seal["physical_graph_sha256"]
        and n
        == len(layout["blocks"])
        == seal["blocks"]
        == audit["blocks_checked"]
        == game["blocks_checked"]
        and audit["difference_count"] == 0
        and fab["build_only"]
        and not fab["reload"]
        and not fab["errors"]
        and fab["commands_placed"] == len(commands) - commands.count("# @settle")
        and fab["chunks"] == fab["added_tickets"] == len(evidence_audit.required_chunks(commands))
        and fab["keep_chunks"],
        "incomplete assembled image",
    )
    require(
        verification._readback(folder / "readback.txt", pos, seal["snapshot_sha256"])
        == fab["inspected_positions"],
        "incomplete fabrication readback",
    )
    initial = tuple(
        "".join(str(audit["idle"][k][name]) for name in layout[k])
        for k in ("inputs", "outputs", "registers")
    )
    verification._initial(folder / "initial.csv", initial, fab)
    cases = verification._program(folder, report, layout)
    require(
        len(cases) == game["vectors_per_run"] == seal["samples_per_load"] > 0
        and seal["sampled_vectors"] == 2 * len(cases),
        "wrong manual exposure",
    )
    forecast = evidence_audit.Circuit(layout).predict(cases, initial)
    probe_digest = _manual_samples(folder, cases, initial, forecast, fab["chunks"], report["activity"])
    if layout.get("instances"):
        from rededa import macrocheck
        from .meter import parse

        # The portable input is the complete, snapshot-bound Java readback.
        # The original publication separately compares the same states to Anvil.
        with (folder / "readback.txt").open(encoding="utf-8-sig") as stream:
            saved = {p: state for p, state in (parse(line.strip()) for line in stream) if p in pos}
        require(
            macrocheck.verify(folder, layout, saved) == io.read(folder / "macro-audit.json"),
            "assembled macro correspondence differs",
        )
        if layout.get("memories"):
            verification._cold(folder, report, layout, cases, pos, forecast, fab["chunks"])
    elif layout.get("sram"):
        verification._memory(folder, report, layout, cases, pos, forecast, fab["chunks"])
    return dict(samples_per_load=len(cases), manual_probe_sha256=probe_digest, chunks=fab["chunks"])


def _skew(spec, wave):
    """Require the measurements produced by this oscillator's physical audit."""
    keys = ["skew_gt"]
    if spec.get("mode") != "aperture":
        keys.extend(("max_pair_skew_gt", "max_lock_spread_gt"))
    if spec.get("mode") == "mixed":
        keys.append("max_gate_skew_gt")
    require(
        all(type(wave.get(k)) is int and wave[k] >= 0 for k in keys),
        "missing or invalid measured oscillator skew",
    )
    return max(wave[k] for k in keys)


def _clock(folder, seal, report):
    if not (folder / "osc.json").is_file():
        require(
            not report["game"].get("autonomous")
            and not report.get("autonomous")
            and not seal.get("clock")
            and not seal.get("timing", {}).get("oscillator_gt")
            and not any((folder / key).exists() for key in ("osc-status.json", "clock-audit.json")),
            "missing oscillator plan",
        )
        return {}
    from rededa import bankaudit

    spec = io.read(folder / "osc.json")
    wave = (bankaudit if spec.get("mode") == "aperture" else clockaudit).verify(folder)
    require(
        wave == io.read(folder / "clock-audit.json") == seal["clock"]
        and wave["status"] == "PASS"
        and wave["physical_replay"],
        "invalid clock receipt",
    )
    return dict(
        period_gt=spec["period_gt"],
        clock_edges=len(spec["expected"]),
        control_sha256=io.sha(spec),
        clock_sha256=digest(folder / "clock-audit.json"),
        skew_gt=_skew(spec, wave),
    )


def _socket(folder, seal, proof):
    if not (folder / "firmware/socket/binding.json").is_file():
        return {}
    socket = io.read(folder / "firmware/socket/binding.json")
    shape = Shape.pins(io.read(folder / "program-rom.json"))
    require(
        socket["status"] == "PROVED"
        and socket["rtl_sha256"] == proof["rtl_sha256"]
        and socket["program_sha256"] == digest(folder / "firmware/program.hex")
        and socket["checked_bits"] == proof["checked_bits"] + shape.address_bits
        and socket["free_instruction_bits"] == shape.width
        and socket["address_bits"] == shape.address_bits
        and (seal.get("program_readback") or {}).get("hex_sha256") == socket["program_sha256"],
        "incomplete open ROM socket",
    )
    return dict(
        socket_bits=socket["checked_bits"],
        free_instruction_bits=socket["free_instruction_bits"],
        socket_miter=socket["miter"],
        cpu_sha256=socket["cpu_sha256"],
        pin_map_sha256=digest(folder / "program-rom.json"),
        image_sha256=socket["program_sha256"],
    )


def _fractions(layout, ops, receipt_format):
    """Version 1 recorded graph expansion, which is not an electrical census."""
    formal = (ops["BUF"] + ops["NOT"]) / sum(ops.values())
    if receipt_format == LEGACY_RECEIPT:
        return dict(forwarding_fraction=formal)
    require(receipt_format == RECEIPT, "unknown board census format")
    from rededa.verify import hybrid_census

    census = hybrid_census.inspect(layout)
    graph, physical = census["expanded_graph"], census["physical"]
    require(
        census["format"] == "minechip/hybrid-census-1"
        and census["blocks"] == len(layout["blocks"])
        and graph["classes"] == dict(ops)
        and graph["nodes"] == sum(ops.values())
        and graph["forwarding"] == ops["BUF"] + ops["NOT"]
        and physical["nodes"] > 0
        and physical["fraction"] == physical["forwarding"] / physical["nodes"],
        "electrical census and signed circuit disagree",
    )
    return dict(formal_fraction=formal, forwarding_fraction=physical["fraction"], census=census)


def certificate(folder, *, anchor=False, receipt_format=RECEIPT):
    """Re-extract the complete physical graph, replay RedProof and both loads."""
    signed, seal, report, proof, recipe = (
        io.read(folder / k)
        for k in (
            "signoff.json",
            "closure.json",
            "report.json",
            "formal/equivalence.json",
            "recipe.json",
        )
    )
    if anchor:
        verify_anchor(folder)
    game = report["game"]
    require(
        seal["status"] == "CLOSED"
        and seal["loads"] == 2
        and game["runs"] == list(MANUAL)
        and seal["game"] == game["status"] == "PASS"
        and game["game"] == "Java 26.4"
        and game["world_graph_match"]
        and game["pretest_image"]
        and digest(folder / "signoff.json") == seal["signoff_sha256"]
        and all(seal.get(k) == v for k, v in signed.items() if k != "bindings")
        and proof == report["formal"]
        and proof["proof_engine"] == "redproof-native"
        and proof["status"] == "PROVED"
        and seal["lvs"] == seal["drc"] == seal["timing"]["status"] == "PASS"
        and not recipe["parameters"]
        and not recipe["defines"]
        and all(recipe["physical"].get(k) is None for k in ("grid", "floorplan")),
        "not an independently qualified default chip",
    )
    for name, h in signed["bindings"].items():
        require(digest(safe(folder, name)) == h, f"changed signoff input {name}")
    check_projection(signed, recipe, proof)
    layout = io.read(folder / "layout.json")
    actual = closure.implementation(folder, report, layout, recipe)
    require(json.loads(json.dumps(actual)) == signed, "independent physical closure differs")
    with TemporaryDirectory(prefix="chip-replay-") as tmp:
        graph = verification._proof(folder, report, layout, recipe, Path(tmp))
    require(
        graph == seal["physical_graph_sha256"] == proof["physical_graph_sha256"],
        "unbound RedProof target",
    )
    pins = io.read(folder / "pin-map.json")
    require(
        pins["status"] == "PASS" and len(pins["pins"]) == pins["contacts"], "invalid pin receipt"
    )
    contacts = [q["contact"] for q in pins["pins"]]
    ops = Counter(proof["physical_ops"])
    require(sum(ops.values()) == proof["physical_nodes"] > 0, "incomplete operation census")
    shape = seal.get("die_shape", {})
    return dict(
        status="CLOSED",
        base=io.BASE,
        top=seal["top"],
        loads=seal["loads"],
        blocks=seal["blocks"],
        size=seal["size"],
        volume=seal["volume"],
        balance=shape.get("section_balance"),
        protrusion=shape.get("protrusion_ratio"),
        dust=seal["dust"],
        delay_rt=report["delay_rt"],
        signoff_sha256=seal["signoff_sha256"],
        closure_sha256=digest(folder / "closure.json"),
        archive_sha256=seal["archive_sha256"],
        snapshot_sha256=seal["snapshot_sha256"],
        layout_sha256=signed["bindings"]["layout.json"],
        route_sha256=signed["bindings"].get("route.json"),
        rtl_sha256=proof["rtl_sha256"],
        physical_graph_sha256=graph,
        checked_bits=proof["checked_bits"],
        state_bits=proof["state_bits"],
        output_bits=proof["output_bits"],
        operations=dict(ops),
        **_fractions(layout, ops, receipt_format),
        pin_y=sorted({p[1] for p in contacts}),
        io_contacts=len(contacts),
        **_manual(folder, layout, report, seal),
        **_clock(folder, seal, report),
        **_socket(folder, seal, proof),
    )
