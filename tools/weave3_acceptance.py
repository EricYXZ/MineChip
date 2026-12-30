"""Recheck the signed PicoRV32 pair, real ABBA captures and blind ROM exchange.

The performance limits apply to this benchmark only. A passing clock replay
does not imply physical acceptance. Keep runs with failed targets in the report.
"""

from __future__ import annotations

import argparse
import json
from math import prod
from pathlib import Path

from examples.picorv32.compare_compact import read, require, sha, sustained
from examples.picorv32.verify_flash import verify as verify_flash
from minechip.paths import ROOT
from rededa import qualify
from .measure_wallclock import check_activity, stability
from .pico_render.die_pair import PITCH, SSAA, VIEWS
from .weave3_cold import check as check_cold


def check_sections(seal):
    """Recompute dispersion from every 16-block X/Z projection, including the cap."""
    shape = seal["die_shape"]
    w, h, d = seal["size"]
    y = seal["die"]["low"][1]
    require(all(shape[k] == seal[k] for k in ("blocks", "volume", "size"))
            and shape["protrusion_ratio"] == round(shape["protruding_blocks"] / seal["blocks"], 8)
            and seal["die"]["high"][1] == y + h - 1,
            "geometry differs from signed die")
    counts = []
    for row, offset in zip(shape["layers"], range(0, h, 16), strict=True):
        n = row["occupied"]
        require(row["low"] == y + offset and row["high"] == y + min(h - 1, offset + 15)
                and type(n) is int and 0 <= n <= row["area"] <= w * d
                and round(n / (w * d), 8) == row["cover"], "changed projection")
        counts.append(n)
    total = sum(counts)
    require(total > 0, "empty projection")
    dispersion = sum(abs(n * len(counts) - total) for n in counts)
    require(round(1 - dispersion / (2 * len(counts) * total), 8) == shape["section_balance"],
            "incorrect projection balance")


def board(path):
    """Live acceptance additionally requires the archive and complete layout."""
    seal = read(path / "closure.json")
    game = read(path / "report.json")["game"]
    signed = read(path / "signoff.json")
    require(seal["status"] == "CLOSED" and seal["loads"] == len(game["runs"]) >= 2
            and game["game"] == "Java 26.4" and game["world_graph_match"]
            and game["status"] == "PASS"
            and game["blocks_checked"] == seal["blocks"], "incomplete Java qualification")
    require(sha(path / (seal["top"] + ".zip")) == seal["archive_sha256"], "changed release")
    for name in ("layout.json", "osc.json", "netlist.json", "formal/gold.json",
                 "formal/gold.sv", "formal/gold_1.sv", "formal/gold_2.sv"):
        require(sha(path / name) == signed["bindings"][name], f"changed evidence {name}")
    return receipt(path)


def receipt(path):
    """Check the signed fields also carried by a save-free telemetry archive."""
    seal = read(path / "closure.json")
    fab = read(path / "fab_status.json")
    signed = read(path / "signoff.json")
    require(seal["status"] == "CLOSED" and seal["loads"] >= 2 and seal["game"] == "PASS"
            and seal["top"] == "pico_board"
            and seal["sampled_vectors"] == seal["samples_per_load"] * seal["loads"] > 0
            and fab["status"] == "PASS" and fab["inspected_positions"] == seal["blocks"]
            and sha(path / "signoff.json") == seal["signoff_sha256"], "incomplete signed receipt")
    for key in signed.keys() - {"bindings"}:
        require(signed[key] == seal[key], f"changed signed field {key}")
    for name in ("route.json", "physical.json", "recipe.json", "test.txt", "vectors.json",
                 "states.json", "process.json", "input.sv", "pin-map.json", "lab.json",
                 "program-rom.json",
                 "constraints.json", "wallclock-model.json", "firmware/program.hex",
                 "formal/equivalence.json", "firmware/socket/binding.json",
                 "formal/redproof.json", "firmware/socket/redproof.json"):
        require(sha(path / name) == signed["bindings"][name], f"changed evidence {name}")
    for run in ("placed", "reloaded"):
        require(qualify.verify_trace(path, run) == seal["samples_per_load"],
                f"mismatched manual trial {run}")
    proof = read(path / "formal/equivalence.json")
    socket = read(path / "firmware/socket/binding.json")
    require(proof["status"] == socket["status"] == "PROVED"
            and proof["proof_engine"] == "redproof-native"
            and all(proof[k] == v for k, v in signed["formal"].items())
            and socket["rtl_sha256"] == proof["rtl_sha256"]
            and socket["program_sha256"] == signed["bindings"]["firmware/program.hex"]
            and proof["physical_graph_sha256"] == seal["physical_graph_sha256"]
            and proof["state_bits"] == 1779 and proof["output_bits"] == 24
            and proof["checked_bits"] == 1803 and socket["free_instruction_bits"] == 32
            and socket["checked_bits"] == 1809, "incomplete RedProof coverage")
    require(seal["volume"] == prod(seal["size"])
            and seal["drc"] == seal["lvs"] == seal["timing"]["status"] == "PASS",
            "invalid physical verification")
    ops = proof["physical_ops"]
    require(sum(ops.values()) == proof["physical_nodes"], "physical node count mismatch")
    check_sections(seal)
    shape = seal["die_shape"]
    clock = seal["clock"]
    require(clock == read(path / "clock-audit.json") and clock["status"] == "PASS"
            and clock["physical_replay"] and clock["register_bits"] == 1779
            and clock["output_bits"] == 24 and clock["pause_gt"] >= clock["period_gt"] > 0
            and all(type(clock[k]) is int and clock[k] >= 0 for k in (
                "skew_gt", "max_pair_skew_gt", "max_lock_spread_gt", "max_gate_skew_gt"
            )), "missing measured clock evidence")
    result = {k: seal[k] for k in ("status", "size", "volume", "blocks", "dust", "loads",
              "samples_per_load", "archive_sha256", "snapshot_sha256", "physical_graph_sha256")}
    # The CLI resolves the same three RTLs in dependency order. Its concatenated
    # source digest can differ even though the files and elaborated graph agree.
    binding = signed["bindings"]
    result.update(chunks=fab["chunks"], period_gt=clock["period_gt"],
                  reference=dict(rtl=sorted(binding[name] for name in (
                      "formal/gold.sv", "formal/gold_1.sv", "formal/gold_2.sv"
                  )), graph=binding["formal/gold.json"], image=binding["firmware/program.hex"]),
                  socket_miter=socket["miter"], cpu_sha256=socket["cpu_sha256"],
                  pin_map_sha256=binding["program-rom.json"],
                  layout_sha256=signed["bindings"]["layout.json"],
                  route_sha256=signed["bindings"]["route.json"],
                  signoff_sha256=seal["signoff_sha256"],
                  skew_gt=max(clock[k] for k in (
                      "skew_gt", "max_pair_skew_gt", "max_lock_spread_gt", "max_gate_skew_gt"
                  )), pulse_sources=clock["pulse_sources"],
                  balance=shape["section_balance"], protrusion=shape["protrusion_ratio"],
                  ops=ops, buffer_inverter_ratio=(ops["NOT"] + ops["BUF"]) / sum(ops.values()),
                  checked_bits=proof["checked_bits"], socket_bits=socket["checked_bits"])
    return result


def limits(candidate, reference=None):
    """Apply the absolute limits and the measured reduction against board A."""
    run = candidate["sustained"]
    checks = {
        "chunks": candidate["chunks"] <= 240,
        "blocks": candidate["blocks"] <= 550_000,
        "volume": candidate["volume"] <= 12_000_000,
        "footprint": max(candidate["size"][::2]) <= 208,
        "height": 280 <= candidate["size"][1] <= 340,
        "period_gt": 0 < candidate["period_gt"] <= 950,
        "neighbor_calls": run["neighbor_calls_per_cycle"] <= 550_000,
        "hz": run["hz"] >= 4.5,
        "skew_gt": candidate["skew_gt"] == 0,
        "balance": candidate["balance"] >= 0.85,
        "protrusion": candidate["protrusion"] == 0,
        "dust": candidate["dust"] == 0,
    }
    if reference is not None:
        checks["neighbor_reduction"] = (
            run["neighbor_calls_per_cycle"] * 100
            <= reference["sustained"]["neighbor_calls_per_cycle"] * 65
        )
    return checks


def check_reference(stats):
    """Anchor the denominator to the published stacked die, even on a fresh reload."""
    base = ROOT / "examples/picorv32/evidence/stacked"
    known = read(base / "closure.json")
    signed = read(base / "signoff.json")
    old = stats["A"]
    require(sha(base / "signoff.json") == known["signoff_sha256"]
            and all(old[k] == known[k] for k in ("blocks", "size", "volume", "snapshot_sha256",
                                                   "physical_graph_sha256"))
            and old["period_gt"] == known["clock"]["period_gt"]
            and old["route_sha256"] == signed["bindings"]["route.json"]
            and old["layout_sha256"] == signed["bindings"]["layout.json"],
            "reference is not the published stacked die")
    require(old["reference"] == stats["B"]["reference"],
            "different HDL, elaborated reference or boot program")


def check_campaign(abba):
    """Replay raw load samples and reject cherry-picked rounds or sets."""
    trials = read(abba / "attempts.json")
    require(isinstance(trials, list) and trials, "missing ABBA attempts")
    seen = set()
    for serial, trial in enumerate(trials, 1):
        folder = abba / "attempts" / str(serial)
        results = read(folder / "measurements.json")
        ids = {r["take"] for r in results}
        require(seen.isdisjoint(ids), "a rejected take was reused")
        seen.update(ids)
        values = stability(results, folder)
        require(trial == values and values["valid"] == (serial == len(trials)),
                "expected every attempt through the first stable ABBA set")
    for name in TAKE_FILES:
        require(sha(folder / name) == sha(abba / name), "selected ABBA set changed")
    return dict(attempts=len(trials), **values)


TAKE_FILES = ("measurements.json", *(f"{role}-{i}-{key}.json"
              for i, key in enumerate("ABBA") for role in ("clock", "host")))


def changes(stats):
    """Report measured relative gains separately from the absolute counters."""
    a, b = stats["A"], stats["B"]
    old, new = a["sustained"], b["sustained"]
    ratios = {k: 1 - b[k] / a[k] for k in ("chunks", "blocks", "volume", "period_gt")}
    ratios["footprint"] = 1 - (b["size"][0] * b["size"][2]) / (a["size"][0] * a["size"][2])
    ratios["neighbor_calls"] = 1 - new["neighbor_calls_per_cycle"] / old["neighbor_calls_per_cycle"]
    ratios["buffer_inverter_count"] = 1 - (
        (b["ops"]["BUF"] + b["ops"]["NOT"]) / (a["ops"]["BUF"] + a["ops"]["NOT"])
    )
    return dict(reductions=ratios, speedup=new["hz"] / old["hz"])


def cold_recipe(after):
    recipe = read(after / "recipe.json")
    require(not recipe["parameters"] and not recipe["defines"]
            and recipe["physical"]["grid"] is None and recipe["physical"]["floorplan"] is None,
            "expected a cold compile with no overrides or checkpoint")


def check_outputs(stats, burn, views):
    flash = read(burn / "flash.json")
    require(flash["source_sha256"] == stats["B"]["archive_sha256"]
            and all(flash[k] == stats["B"][k] for k in ("route_sha256", "layout_sha256",
                    "cpu_sha256", "socket_miter", "pin_map_sha256"))
            and flash["game"]["mode"] == "blind-run-only"
            and flash["game"]["clock_gt"] == stats["B"]["period_gt"], "different source world")
    stores = verify_flash(burn)
    images = read(views / "die-pair.json")
    require(images["scale"] == PITCH / (SSAA * 2) and images["samples"] == SSAA**2,
            "changed render scale or sampling")
    for row, seal in zip(images["boards"], stats.values(), strict=True):
        require(all(row[k] == seal[k] for k in ("snapshot_sha256", "size", "blocks")),
                "render does not cover the signed die")
    for view in ("oblique", "plan", "elevation"):
        require(images["views"][view]["camera"] == [list(v) for v in VIEWS[view]]
                and sha(views / f"die-{view}.png") == images["views"][view]["sha256"],
                "changed comparison image")
    return stores, images


def audit(before, after, abba, burn, views):
    stats = {"A": board(before), "B": board(after)}
    check_reference(stats)
    selected = check_campaign(abba)
    common = sustained([before, after], abba, stats)
    common["campaign"] = selected
    require(common["edges_per_take"] == 240, "expected four 240-edge takes")
    recorded = read(abba / "measurements.json")
    for name in "AB":
        data = stats[name]
        for take in data["sustained"]["takes"]:
            require(all(take[k] == v for k, v in recorded[take["order"]].items()),
                    "take differs from the published ABBA set")
            check_activity(ROOT / "build/lab" / take["take"], take)
            require(take["mixed"]["max_gate_skew_gt"] == 0
                    and take["mixed"]["pulse_sources"] == data["pulse_sources"],
                    "inconsistent gate timing")
    cold_recipe(after)
    common["cold"] = check_cold(after.parent, stats["B"])
    require(sha(burn / "pico_board.zip") == read(burn / "flash.json")["archive_sha256"],
            "changed flashed world")
    stores, images = check_outputs(stats, burn, views)
    checks = limits(stats["B"], stats["A"])
    return dict(format="minechip/weave3-benchmark-2", common=common, boards=stats, **changes(stats),
                blind_stores=stores, views=images, numeric_targets=checks,
                failed_targets=[k for k, passed in checks.items() if not passed])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "abba", "burn", "views"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    evidence = audit(args.before, args.after, args.abba, args.burn, args.views)
    args.out.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    failed = evidence["failed_targets"]
    if failed:
        parser.exit(1, "FAIL | " + ", ".join(failed) + "\n")
    b = evidence["boards"]["B"]
    print(f"PASS | {b['chunks']} chunks | {b['blocks']} blocks | {b['volume']} volume"
          f" | {b['sustained']['neighbor_calls_per_cycle']:.2f} calls/cycle"
          f" | {b['sustained']['hz']:.6f} Hz | {b['balance']:.4%} balance"
          f" | {b['protrusion']:.2%} protrusion | {b['skew_gt']} GT skew")


if __name__ == "__main__":
    main()
