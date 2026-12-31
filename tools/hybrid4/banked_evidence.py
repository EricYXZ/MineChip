"""Bind every aperture, counterexample and event stream of a byte-array candidate."""

from __future__ import annotations

import argparse
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import banked_binary, banked_voltage, banked_voltage_check as check, banked_voltage_gt as wave
from . import banked_wave_audit, lab_io as io


def inspect(proof, exposure, mask, control):
    """A fast, signed join. Replay performs all four underlying checks separately."""
    stat = io.read(proof / "summary.json")
    current = io.read(exposure / "result.json")
    transitions = io.read(mask / "result.json")
    pair = io.read(control / "result.json")
    require(stat["format"] == "minechip/byte-array-1" and stat["state_bits"] == 256
            and stat["layout"] == current["layout"] and stat["width"] == current["width"] == 32
            and stat["aperture_rt"][1] == stat["aperture_rt"][0]+1 == stat["aperture_rt"][2]-1
            and stat["write_groups"] == 4 and stat["skew_rt"] == 0
            and len(stat["lanes"]) == len(stat["proofs"]) == 8
            and all(d["checked_bits"] == 440 and d["status"] == "PROVED" and d["state_bits"] == 32
                    for d in stat["proofs"]) and stat["checked_bits"] == 3520,
            "byte-array endpoint contract was weakened")
    require(current["limit"] is None and current["clocked"]["half_gt"] == 350
            and current["clocked"]["pulse"]["width_rt"] == 4
            and current["operations"] == pair["operations"] == io.sha(wave.operations(32))
            and current["clocked"]["blocks"] == pair["candidate_with_levers"]
            and transitions["trial"] == pair["trial"] == digest(exposure / "result.json")
            and len(current["exposures"]) == 2 and pair["scored"] is False,
            "different clock, coverage or trial")
    admissions = []
    for seq, (trial, observed, baseline) in enumerate(zip(
            current["exposures"], transitions["exposures"], pair["exposures"], strict=True)):
        require(trial["reverse"] is bool(seq) and baseline["reverse"] is bool(seq)
                and trial["trace"] == observed["trace"] == digest(exposure / f"events-{seq}.bin.gz")
                and baseline["trace"] == digest(control / f"events-{seq}.bin.gz")
                and trial["events"] == observed["events"]
                and observed["endpoints"] == observed["physical_sites"] == 784
                and trial["observations"] == baseline["observations"]
                and trial["windows"]*4 == baseline["windows"] == 33024
                and trial["commits"] == baseline["operations"] == 1610
                and baseline["voltage_changes"] == banked_binary.active(trial["kinds"])
                and baseline["binary_changes"] == banked_binary.active(baseline["changes"]),
                "mismatched raw waveform, physical positions or control")
        passes = not any((observed["excess"], observed["changed"], observed["missing"],
                          observed["first"], trial["pending"], trial["errors"], trial["warnings"]))
        require((observed["status"] == "SCREENED") == passes, "ignored internal oscillation")
        admissions.append(dict(reverse=bool(seq), valid=passes, control=baseline["binary_changes"],
                               candidate=baseline["voltage_changes"], excess=observed["excess"],
                               required=observed["minimum"]["din"], actual=observed["transitions"]["din"]))
    passed = all(row["valid"] for row in admissions)
    require((transitions["status"] == "SCREENED") == passed, "unsound waveform summary")
    clocks = current["clocked"]
    constraints = stat["constraints"]
    return dict(format="minechip/combined-byte-trial-1", status="DEFER" if passed else "REJECT",
                qualified=False, java=False, proof=digest(proof / "summary.json"),
                voltage=digest(exposure / "result.json"), audit=digest(mask / "result.json"),
                binary=digest(control / "result.json"), aligned=current.get("aligned", False),
                blocks=clocks["blocks"], size=clocks["size"], binary_blocks=pair["control_with_levers"],
                checked_bits=stat["checked_bits"], branches=784, exposures=admissions,
                max_setup_rt=-min(r["latest_setup_relative_to_open_rt"] for r in constraints),
                hold_rt=max(r["earliest_change_relative_to_open_rt"] for r in constraints),
                read_address_rt=max(max(v) for r in constraints for v in r["address_to_outputs_rt"]),
                read_storage_rt=max(path[1] for r in constraints for word in r["rows"]
                                    for path in word["q_to_output_rt"]))


def run(folder, proof, exposure, mask, control, *, replay=False):
    folder, proof, exposure, mask, control = map(Path, (folder, proof, exposure, mask, control))
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    result = inspect(proof, exposure, mask, control)
    if replay:
        check.certify(banked_voltage.build(32, aligned=result["aligned"]), proof, replay=True)
        wave.run(exposure, 32, half_gt=350, aligned=result["aligned"], replay=True)
        banked_wave_audit.run(mask, exposure, replay=True)
        banked_binary.run(control, exposure, replay=True)
        require(result == inspect(proof, exposure, mask, control), "trial changed during replay")
    return io.freeze(folder / "result.json", result, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("folder", "proof", "exposure", "mask", "control"):
        p.add_argument(name, type=Path)
    p.add_argument("--replay", action="store_true")
    print(run(**vars(p.parse_args(argv))), flush=True)


if __name__ == "__main__":
    main()
