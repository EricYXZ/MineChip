"""An independent full static screen for the central read collector candidate.

The selected comparison is always the retimed native binary master. Both
existing event orders are retained, including rejected versions. There is
no Java launcher, sample-rate estimate or promotion in this program.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require

from . import array_qualification_bounds as causal, array_qualification_tile as tile
from . import array_qualification_wave as rates
from . import banked_voltage_check as extraction, banked_voltage_clock as clock
from . import banked_voltage_gt as network, banked_wave_audit as hazards
from . import byte_lab_arm as arm, byte_lab_board as common, byte_lab_interfaces as ports
from . import byte_lab_observe, byte_lab_vectors as v, cold, lab_io as io

FORMAT = "minechip/central-collector-screen-1"


def describe(board):
    phases = byte_lab_observe.workload()
    initial, _, cover = cold._stage(board.unarmed, [r.pins for r in phases])
    current, script, protocol = arm.arm(board, initial, cover)
    require(
        current.late == board.fixture.late
        and len(set(board.probes)) == v.WIDTH * v.DEPTH
        and len(board.electrodes) == 784
        and current.period_gt == v.HALF_GT,
        "different assembly, physical probes or timing budget",
    )
    return dict(
        contacts=common.identity(board),
        blocks=sorted(board.blocks.items()),
        recipe=protocol,
        script_sha256=io.sha(script),
        fixture_sha256=io.sha(io.identity(board.fixture)),
        layout_sha256=io.sha(sorted(board.blocks.items())),
    )


def _prior(folder, source, replay):
    path = folder / "previous.json"
    if not replay:
        require(source and not path.exists(), "missing previous stop-loss review")
        shutil.copyfile(Path(source) / "result.json", path)
    result = io.read(path)
    cases = v.operations()
    phases = v.apply(cases)
    phases.append(v.park(phases[-1].words))
    require(
        result["kind"] == "byte"
        and result["base"] == io.BASE
        and result["operations"] == len(cases)
        and result["payload_sha256"] == io.sha([p.pins for p in phases])
        and result["observations"]["A"]["java"]["scored"] is False,
        "changed binary reference or previous comparison workload",
    )
    return result, cases, phases


def compare(a, b):
    require(
        len(a) == len(b) == 2
        and [r["reverse"] for r in a] == [False, True]
        and [r["reverse"] for r in b] == [False, True],
        "both electrical orders are required",
    )
    gates = []
    for before, after in zip(a, b, strict=True):
        require(
            before["phases"] == after["phases"]
            and before["span_gt"] == after["span_gt"]
            and before["transitions"] == after["transitions"],
            "unmatched read exposure",
        )
        old, new = before["worst"], after["worst"]
        gates.append(
            dict(
                setup_no_slower=new["setup"]["gt"] <= old["setup"]["gt"],
                rise_no_slower=new["rise"]["gt"] <= old["rise"]["gt"],
                worst_phase_faster=max(new[k]["gt"] for k in ("setup", "rise"))
                < max(old[k]["gt"] for k in ("setup", "rise")),
                fixed_span_end_to_end_faster=new["transaction"]["gt"] < old["transaction"]["gt"],
            )
        )
    return gates


def run(folder, source=None, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        reference, cases, phases = _prior(folder, source, replay)
        board = tile.Board()
        geometry = describe(board)
        io.freeze(folder / "geometry.json", geometry, replay)
        bound = causal.voltage(board, "byte", phases)
        permit = bound["rise_lower_rt"] <= reference["aperture_bounds"]["A"]["rise_upper_rt"]
        result = dict(
            format=FORMAT,
            base=io.BASE,
            scored=False,
            java=False,
            admission="DEFER",
            previous_sha256=digest(folder / "previous.json"),
            geometry_sha256=digest(folder / "geometry.json"),
            layout_sha256=geometry["layout_sha256"],
            fixture_sha256=geometry["fixture_sha256"],
            blocks=len(board.blocks),
            aperture_rt=board.metrics["aperture_rt"],
            read_to_bus_rt=[e.readout_rt[0] for e in board.channels],
            same_physical_controls=True,
            activation=bound,
            operations=len(cases),
            span_gt=v.HALF_GT,
            preliminary_write_bound_allows_screen=permit,
        )
        if not permit:
            result.update(status="REDESIGN", reason="write bound already exceeds control")
            return io.freeze(folder / "result.json", result, replay)
        proof = extraction.certify(board.raw, folder / "proof", replay=replay)
        witness = clock.sweep(board.clocked, board.control)
        require(
            proof["status"] == "SCREENED"
            and proof["state_bits"] == v.DEPTH * v.WIDTH
            and all(x["status"] == "PROVED" and x["state_bits"] == 32 for x in proof["proofs"]),
            "incomplete retained-state miter",
        )
        result.update(
            proof_sha256=digest(folder / "proof/summary.json"),
            checked_bits=proof["checked_bits"],
            pulse=witness,
        )
        destination = folder / "inputs/aligned/exposure"
        if not replay:
            destination.mkdir(parents=True)
        info = dict(
            width=board.width,
            operations=io.sha(cases),
            exposures=[],
            clocked=dict(layout=board.core_hash, half_gt=v.HALF_GT),
        )
        io.freeze(destination / "cases.json", cases, replay)
        devices = ports._source(board)
        audits = []
        for i in range(2):
            row = network.simulate(
                board.clocked,
                board.channels,
                cases,
                destination / f"events-{i}.bin.gz",
                reverse=bool(i),
                half_gt=v.HALF_GT,
                replay=replay,
            )
            info["exposures"].append(row)
            audit = hazards._one(destination, i, board.channels, devices, cases, info)
            require(
                audit["endpoints"] == audit["physical_sites"] == len(board.electrodes),
                "partial physical endpoint audit",
            )
            audits.append(audit)
            print(i, row["status"], audit["status"], row["last_gt"], audit["first"], flush=True)
        io.freeze(destination / "result.json", info, replay)
        result.update(
            exposures=info["exposures"],
            wave_audits=audits,
            exposure_sha256=digest(destination / "result.json"),
        )
        if any(item["status"] != "SCREENED" for item in [*info["exposures"], *audits]):
            result.update(status="REJECT", reason="device change outside its allowed aperture")
        else:
            actual = [rates.model(board, folder, "byte", phases, rev)[0] for rev in (False, True)]
            require(
                actual[0]["corrected_events_sha256"] == actual[1]["corrected_events_sha256"],
                "ordering changed driver samples",
            )
            targets = reference["observations"]["A"]
            criteria = compare(targets["ordered_network"], actual)
            smaller = len(board.blocks) < targets["java"]["tested_blocks"]
            # Measured transaction GT is dynamic. A fixed-span estimate
            # cannot impose an additional end-to-end qualification gate.
            physical = ("setup_no_slower", "rise_no_slower", "worst_phase_faster")
            status = (
                "SCREENED"
                if smaller and all(g[k] for g in criteria for k in physical)
                else "REDESIGN"
            )
            result.update(
                status=status,
                fewer_blocks=smaller,
                ordered_network=actual,
                relative_setup_and_rise=criteria,
            )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failed.json",
                dict(
                    format=FORMAT,
                    status="FAILED",
                    scored=False,
                    admission="DEFER",
                    kind=type(exc).__name__,
                    reason=io.public(exc),
                    files={
                        p.relative_to(folder).as_posix(): digest(p)
                        for p in sorted(folder.rglob("*"))
                        if p.is_file()
                    },
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    build = actions.add_parser("screen")
    build.add_argument("folder", type=Path)
    build.add_argument("previous", type=Path)
    actions.add_parser("replay").add_argument("folder", type=Path)
    args = parser.parse_args()
    result = run(args.folder, getattr(args, "previous", None), replay=args.action == "replay")
    print(result["status"], result.get("relative_setup_and_rise", result.get("reason")), flush=True)


if __name__ == "__main__":
    main()
