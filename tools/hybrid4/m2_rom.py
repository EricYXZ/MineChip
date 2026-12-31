"""Qualify the same fixed and open sockets, including the real in-place programming path."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import shutil

from tools.weave3_micro.model import Fixture
from tools.weave3_micro.meter import digest, require
from . import (
    binary_mem_rom,
    flash,
    flash_protocol as protocol,
    lab_io as io,
    proof_strobe,
    rom,
    rom_proof,
)


def _port(path, key, verify, aligned):
    mod = binary_mem_rom if key == "A" else rom_proof
    board = mod.load(path / "open")
    fresh = (
        binary_mem_rom.build(board.depth, board.width)
        if key == "A"
        else rom.build(board.depth, board.width, aligned=aligned)
    )
    require(
        all(
            getattr(board, k) == getattr(fresh, k)
            for k in ("blocks", "inputs", "outputs", "late", "cells", "probes")
        ),
        "program-dependent or unreproducible geometry",
    )
    meta = io.read(path / "open" / "summary.json")
    require(
        meta["status"] == "PROVED"
        and meta["lvs"] == "PASS"
        and meta["socket_bits"] == board.width * board.depth
        and meta["capture_skew_rt"] == 0
        and meta["socket_sha256"] == io.sha(board.cells),
        "wrong open memory proof",
    )
    if key == "B":
        require(meta["free_socket_bits"] == meta["socket_bits"], "constrained Hex contents")
    for name, value in meta["hashes"].items():
        require(digest(path / "open" / name) == value, "changed open ROM evidence")
    images = flash.programs(board.width)
    if verify:
        require(mod.certify(board, path / "open", replay=True) == meta, "open proof mismatch")
        for i, program in enumerate(images):
            mod.verify_image(board, program, path / f"image{i}", replay=True)
    details = {
        k: meta[k]
        for k in (
            "status",
            "lvs",
            "socket_bits",
            "socket_sha256",
            "capture_rt",
            "delay_rt",
            "read_tracks",
            "physical_graph_sha256",
            "checked_bits",
        )
    }
    details.update(
        certificate_sha256=digest(path / "open" / "summary.json"),
        images=[digest(path / f"image{i}" / "summary.json") for i in range(2)],
    )
    plans = protocol.chains(board.width, *images)
    vectors = protocol.workload(
        board.width, images[1], plans[-1].held, protocol.addresses()
    ).vectors
    fixture = Fixture(
        board.blocks,
        board.inputs,
        board.outputs,
        vectors,
        2 * max(meta["capture_rt"], meta["delay_rt"]) + 96,
        details,
        group=protocol.GROUP,
        late=board.late,
    )
    fixture.check(529)
    probes, expected = mod.probes(board)
    return board, flash.Port(
        fixture, board.cells, meta["cell_bits"], mod.imager(board), probes, expected
    )


def _selection(folder, replay=False, verify=False):
    dest = folder / "proofs"
    path = folder / "selection.json"
    aligned = not replay or "read_control_proof" in io.read(path)
    boards, ports = {}, {}
    for key in "AB":
        boards[key], ports[key] = _port(dest / key, key, verify, aligned)
    a, b = (v.fixture for v in ports.values())
    require(
        a.vectors == b.vectors
        and len(b.blocks) < len(a.blocks)
        and b.details["read_tracks"] * 4 == a.details["read_tracks"]
        and b.details["delay_rt"] < a.details["delay_rt"]
        and b.details["capture_rt"] <= a.details["capture_rt"]
        and len(ports["A"].probes) == len(ports["B"].probes),
        "ROM static gate",
    )
    if verify:
        proof_strobe.certify(boards["B"], dest / "strobe", replay=True)
    path = folder / "selection.json"
    when = io.read(path)["selected_utc"] if replay else datetime.now(timezone.utc).isoformat()
    spec = dict(
        format="minechip/rom-selection-1",
        base=io.BASE,
        selected_utc=when,
        boards={k: port.identity() for k, port in ports.items()},
        spine_sha256=digest(dest / "strobe" / "summary.json"),
        images_sha256=io.sha(flash.programs(ports["A"].width)),
        read_vectors_sha256=io.sha(a.vectors),
        initial_plus_cold=4,
        protocol=protocol.PROGRAM_FORMAT,
        warmup=16,
        scored=512,
        max_jitter="1/10",
        orders=["ABBA", "BAAB"],
        attempts=12,
    )
    if aligned:
        from . import rf_balance

        route = dest / "read-controls.json"
        if verify:
            report = rf_balance.audit(boards["B"])
            require(
                report["contacts_sha256"]
                == io.read(dest / "B" / "open" / "summary.json")["contacts_sha256"]
                and not report["integer"]["spurious_edges"]
                and not report["integer"]["missing_edges"]
                and report["ports"][0]["max_adc_skew_rt"] == 0,
                "unbalanced or incomplete ROM selection",
            )
            io.freeze(route, report, replay)
        spec["read_control_proof"] = digest(route)
    io.freeze(path, spec, replay)
    return boards, ports


def seal(folder, a, b, images, strobe):
    folder.mkdir(parents=True, exist_ok=False)
    for key, path in zip(
        ("A/open", "B/open", "A/image0", "A/image1", "B/image0", "B/image1", "strobe"),
        (a, b, *images, strobe),
        strict=True,
    ):
        shutil.copytree(path, folder / "proofs" / key)
    _, pair = _selection(folder, verify=True)
    for k, port in pair.items():
        print(
            k, port.fixture.geometry, port.fixture.details, len(port.probes), "probes", flush=True
        )


def _cold(folder, key, port):
    done = sorted(folder.glob("cold-" + key + "-*"))
    for n, path in enumerate(done, 1):
        require(
            path.name == f"cold-{key}-{n:03d}" and (path / "result.json").is_file(),
            "incomplete or failed ROM campaign",
        )
        if io.read(path / "result.json")["status"] == "CLOSED":
            require(n == len(done), "reselection after closure")
            return
    for i in range(len(done) + 1, 13):
        path = folder / f"cold-{key}-{i:03d}"
        if flash.cold(path, port, *flash.programs(port.width))["status"] == "CLOSED":
            return
    raise ValueError("no uncontaminated ROM chain")


def execute(folder, action, key=None):
    replay = action == "replay"
    boards, pair = _selection(folder, True, replay)
    if action in ("cold", "qualify"):
        for label in [key] if key else ["B", "A"]:
            _cold(folder, label, pair[label])
        if action == "cold":
            return
    spec = io.read(folder / "selection.json")
    attempts = []
    releases = {}
    for label in "AB":
        for i, p in enumerate(sorted(folder.glob(f"cold-{label}-*")), 1):
            require(
                p.name == f"cold-{label}-{i:03d}" and label not in releases,
                "missing attempt or retried a qualified socket",
            )
            row = io.read(p / "result.json")
            if row["status"] == "CLOSED":
                releases[label] = p
            else:
                require(
                    row["status"] == "INVALID" and flash.verify_release(p, pair[label]) == row,
                    "unreported invalid chain",
                )
            require(
                row["first_sha256"] == io.sha(flash.programs(pair[label].width)[0])
                and row["second_sha256"] == io.sha(flash.programs(pair[label].width)[1]),
                "other image in ROM attempt",
            )
            attempts.append((row["first_utc"], row["last_utc"], p.name, digest(p / "result.json")))
    require(set(releases) == set("AB"), "two closed releases required")
    latest = spec["selected_utc"]
    for first, last, _, _ in sorted(attempts):
        require(latest < first < last, "overlapping cold chains or unregistered trial")
        latest = last
    wall = proof_strobe.audit_cold(boards["B"], releases["B"], port=pair["B"])
    from .m2 import _select_edges

    sense = _select_edges(folder, boards["B"], releases["B"], replay=replay)
    require(
        wall["graph_sha256"]
        == io.read(folder / "proofs" / "strobe" / "summary.json")["graph_sha256"],
        "different capture mechanism",
    )
    trial = flash.run(folder / "timing", pair, releases, replay=replay)
    require(latest < trial["first_utc"], "scoring before cold completion")
    result = dict(
        base=io.BASE,
        selection=digest(folder / "selection.json"),
        attempts=sorted(attempts),
        strobe=wall,
        read_controls_sha256=sense,
        timing=digest(folder / "timing" / "result.json"),
        metrics=trial["metrics"],
        tracks=trial["tracks"],
        pairs=trial["adjacent_hz_gains"],
        gates=trial["gates"],
        calls_gain=trial["calls_gain"],
        hz_gain=trial["hz_gain"],
        classification="PASS" if trial["micro_pass"] else "REDESIGN",
    )
    io.freeze(folder / "result.json", result, replay)
    print("M2 ROM", result["classification"], result["gates"], result["metrics"], flush=True)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("seal", "qualify", "cold", "time", "replay"))
    p.add_argument("folder", type=Path)
    p.add_argument("--board", choices=("A", "B"))
    for k in ("a", "b", "strobe"):
        p.add_argument("--" + k, type=Path)
    p.add_argument("--images", nargs=4, type=Path, metavar=("A0", "A1", "B0", "B1"))
    opt = p.parse_args()
    if opt.action == "seal":
        if not all((opt.a, opt.b, opt.strobe, opt.images)):
            p.error("both open certificates, all four fixed images and the strobe proof required")
        return seal(opt.folder, opt.a, opt.b, opt.images, opt.strobe)
    if opt.board and opt.action != "cold":
        p.error("select one socket only for cold")
    result = execute(opt.folder, opt.action, opt.board)
    if result is not None and result["classification"] != "PASS":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
