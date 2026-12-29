"""Recheck a published blind ROM replacement against freshly elaborated local RTL."""

from __future__ import annotations

import argparse
import csv
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from minechip import flash
from rededa import rtl, socket_proof

from . import firmware, simulate
from .compare_compact import read, require, sha


def records(root, name):
    with (root / name).open(encoding="ascii", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def verify(root):
    burn = read(root / "flash.json")
    status = read(root / "play-status.json")
    patch = read(root / "changes.json")
    mask = read(root / "program-rom.json")
    saved = read(root / "readback.json")
    game = burn["game"]
    require(
        burn["status"] == "VERIFIED" and burn["top"] == firmware.TOP
        and game["status"] == status["status"] == saved["status"] == patch["status"] == "PASS"
        and status["run_transitions"] == 2
        and burn["source_sha256"] == patch["source_sha256"]
        and burn["archive_sha256"] == patch["archive_sha256"]
        == saved["archive_sha256"] == status["archive_sha256"]
        and sha(root / "program-rom.json") == saved["pin_map_sha256"] == burn["pin_map_sha256"]
        and game["raw_samples_sha256"] == sha(root / "raw-trace.csv")
        and game["rom_reads_sha256"] == sha(root / "rom-reads.csv"),
        "unmatched mask, archive or blind trial",
    )
    image, _, _ = flash.load_image(firmware.HERE / "ram.S", top=firmware.TOP)
    old = firmware.boot().words
    require(
        saved["words"] == list(image.words)
        and sha256(image.hex().encode("ascii")).hexdigest()
        == burn["program_sha256"] == saved["hex_sha256"] == patch["hex_sha256"],
        "firmware does not match the 2,048 installed bits",
    )
    changes = []
    for i, j, pos in socket_proof.mask_positions(mask):
        a, b = old[i] >> j & 1, image.words[i] >> j & 1
        if a != b:
            changes.append(dict(row=i, bit=j, position=list(pos), before=a, after=b))
    require(changes == patch["changes"] and len(changes) == burn["changed_bits"] == 378,
            "mask edit differs from assembly or moved a contact")
    # This independent check is performed after the burn. No new placement
    # or physical recompile takes part in writing the replacement program.
    with TemporaryDirectory(prefix="pico-image-") as temp:
        rom = Path(temp) / "program.sv"
        rom.write_bytes(image.verilog().encode("ascii"))
        core, _, board = firmware.sources()
        graph = rtl.read_design([core, rom, board], firmware.TOP, adder="auto", case_style="parallel")
    count = game["edges"]
    require(count == status["samples"] == 40 and len(graph.state_bits) == 1779, "short trial")
    pins = list(graph.state_bits)
    address = [pins.index(f"cpu.mem_addr[{i}]") for i in range(2, 8)]
    raw, reads = records(root, "raw-trace.csv"), records(root, "rom-reads.csv")
    rows = simulate.run([0] * count, graph)
    period = game["clock_gt"]
    first = int(raw[0]["rise_gt"])
    boot = records(root, "initial-rom.csv")
    require(len(boot) == 1 and int(boot[0]["sample_gt"]) < first and boot[0]["address"] == "0"
            and boot[0]["word"] == f"{image.words[0]:08x}", "reset vector did not settle")
    for edge, (row, obs, word) in enumerate(zip(rows, raw, reads, strict=True)):
        pc = sum(int(row.state[k]) << i for i, k in enumerate(address))
        rise = first + edge * period
        require(
            obs["edge"] == word["edge"] == str(edge) and obs["inputs"] == "0" * 9
            and obs["observed_q"] == row.state and obs["observed"] == row.lamps
            and int(obs["rise_gt"]) == rise and int(obs["fall_gt"]) == rise + period // 2
            and int(obs["sample_gt"]) == int(word["sample_gt"]) == rise + period - 8
            and word["address"] == str(pc) and word["word"] == f"{image.words[pc]:08x}",
            f"blind sample differs from RTL on cycle {edge + 1}",
        )
    stores = [(r.cycle, r.data) for r in rows if r.event == "store" and r.address == 0x200]
    require(stores == [(13, 0x321), (25, 0x322), (37, 0x323)], "unexpected memory-mapped writes")
    return stores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=firmware.HERE / "evidence/flash")
    print("PASS | ROM | 40 cycles |", verify(parser.parse_args().folder))
