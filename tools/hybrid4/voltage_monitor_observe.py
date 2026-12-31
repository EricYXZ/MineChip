"""Prepare blind monitor overlays or verify a separate raw GT observation.

Only payload/ goes into a lab directory. The signer digest, the accepted
phase reference, its schedules and all expected samples stay outside the JVM.
A valid observation is not a timing score or a replacement CLOSED receipt.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import lab_io as io, mem_proof, mem_workload
from . import voltage_monitor as mon, voltage_monitor_archive as archived


@dataclass(frozen=True)
class Contract:
    plan: mon.Plan
    config: dict
    script: str
    initial: str
    phases: list
    source: Path
    reference_sha256: str
    stage: int


def _script(raw, expected):
    """Retain actual pins and public drives. Disallow test operands in the payload."""
    pre = []
    drives = []
    for line in raw.splitlines():
        parts = line.split(" ")
        key = parts[0]
        if key == "test":
            require(
                len(parts) == 3 and all(v and set(v) <= set("01") for v in parts[1:]),
                "unknown signed stimulus",
            )
            drives.append(tuple(parts[1:]))
        else:
            require(
                not drives
                and (
                    key == "wait"
                    and len(parts) == 2
                    or key in {"in", "out", "probe", "watch"}
                    and len(parts) == 4
                )
                and all(str(int(v)) == v for v in parts[1:]),
                "extra monitor command",
            )
            pre.append(line)
    require(drives == [p.pins for p in expected] and drives, "different logical workload")
    return "\n".join([*pre, *(f"observe {drive}" for drive, _ in drives)]) + "\n"


def contract(reference, stage, approved):
    """Bind a prior phase archive and a freshly re-extracted physical registry."""
    reference = Path(reference)
    root = reference / "inputs"
    require(
        type(stage) is int and 0 <= stage < 4 and digest(reference / "result.json") == approved,
        "missing approval or invalid stage",
    )
    signed = io.read(reference / "result.json")
    require(
        signed["format"] == archived.FORMAT
        and signed["status"] == "PASS"
        and signed["every_gt"] is False
        and digest(reference / "header.json") == signed["hashes"]["header.json"],
        "unapproved phase reference",
    )
    hashes = io.read(reference / "header.json")["files"]
    for name in (
        "board/geometry.json",
        "board/pins.json",
        "cold/header.json",
        f"cold/stage{stage}/test.txt",
        f"cold/stage{stage}/samples.csv",
    ):
        path = root / name
        require(
            not path.is_symlink() and hashes[name] == digest(path), "changed input to blind overlay"
        )
    e = mem_proof.Extracted(mem_proof.load_board(root / "board"))
    plan = mon.Plan.parse((reference / "contacts.txt").read_bytes().decode("ascii")).bind(e)
    require(
        plan.sha256 == signed["contact_sha256"] and e.digest == signed["geometry_sha256"],
        "changed approved monitor contacts",
    )
    header = io.read(root / "cold/header.json")
    group = header["board"]["group"]
    require(group in {mem_workload.GROUP, mem_workload.JOINT_GROUP}, "unexpected strobe program")
    stages = mem_workload.cold(e.width, e.reads, joint=group == mem_workload.JOINT_GROUP)
    require(
        io.sha([[p.pins for p in rows] for rows in stages]) == header["vectors_sha256"],
        "program does not reproduce the signed drives",
    )
    prior = root / "cold" / f"stage{stage}"
    phases = stages[stage]
    script = _script((prior / "test.txt").read_text(encoding="ascii"), phases)
    config = header["config"].copy()
    require(
        not config["requireZero"]
        and not {"romProbe", "levelTrace", "voltageTrace", "clockIndex"}.intersection(config),
        "another reader or state override is active",
    )
    config["voltageTrace"] = plan.sha256
    return Contract(
        plan,
        config,
        script,
        archived._q(e, phases[0]),
        [(phase.drive, phase.held, archived._q(e, phase)) for phase in phases],
        prior / "samples.csv",
        approved,
        stage,
    )


def prepare(contract, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    payload = folder / "payload"
    payload.mkdir()
    for filename, text in (("contacts.txt", contract.plan.text), ("test.txt", contract.script)):
        with (payload / filename).open("xb") as f:
            f.write(text.encode("ascii"))
    io.freeze(payload / "lab.json", contract.config, False)
    return io.freeze(
        folder / "receipt.json",
        dict(
            format="minechip/voltage-overlay-1",
            stage=contract.stage,
            reference_sha256=contract.reference_sha256,
            hashes=io.hashes(payload),
            approved_drives=len(contract.phases),
            scope="observation only",
            scored=False,
        ),
        False,
    )


def _intervals(folder, c, initial_gt):
    stream = archived._csv
    columns = "tick,inputs,expected,observed,cell_power_hex,status"
    prior = stream(c.source, columns)
    samples = stream(folder / "samples.csv", columns)
    states = stream(
        folder / "states.csv", "vector,tick,inputs,clock,expected_q,observed_q,status,q_checked"
    )
    timing = stream(
        folder / "timing.csv",
        "vector,start_tick,sample_tick,elapsed_gt,quiet_gt,pending_ticks,changes,status",
    )
    last = initial_gt
    for i, ((drive, held, q), base, sample, state, t) in enumerate(
        zip(c.phases, prior, samples, states, timing, strict=True)
    ):
        start, tick = int(t["start_tick"]), int(t["sample_tick"])
        require(
            start == last + 1
            and tick == start + int(t["elapsed_gt"])
            and c.config["minTicks"] <= tick - start <= c.config["maxTicks"]
            and c.config["quietTicks"] <= int(t["quiet_gt"]) <= tick - start
            and t["pending_ticks"] == "0"
            and str(i) == t["vector"] == state["vector"]
            and state["tick"] == sample["tick"] == str(tick)
            and sample["status"] == t["status"] == state["status"] == base["status"] == "PASS",
            "missing, reordered or unsettled phase",
        )
        require(
            sample["inputs"] == state["inputs"] == base["inputs"] == drive
            and sample["observed"] == base["observed"] == held
            and sample["cell_power_hex"] == base["cell_power_hex"]
            and state["observed_q"] == q
            and state["q_checked"] == "false"
            and state["expected_q"] == sample["expected"] == state["clock"] == "",
            "non-blind, missing or changed settled endpoint",
        )
        yield mon.Interval(start, tick, q)
        last = tick
    require(
        last == io.read(folder / "status.json")["tick"]
        and last - initial_gt <= c.config["vectorSprintLimit"],
        "truncated vector run",
    )


def verify(contract, folder, *, launch_sha256):
    """Check native Q observations. A launch digest must come from the collector."""
    folder = Path(folder)
    launch = folder / "launch.json"
    require(
        not launch.is_symlink() and digest(launch) == launch_sha256, "unbound collector receipt"
    )
    record = io.read(launch)
    require(not record.get("launch_error") and not record.get("scan_error"), "failed observer")
    for name in (*archived._CAPTURE, "contacts.txt", "voltage.csv", "lab.json"):
        p = folder / name
        require(
            not p.is_symlink() and record["raw_sha256"][name] == digest(p), "changed raw GT file"
        )
    require(
        (folder / "contacts.txt").read_bytes() == contract.plan.text.encode("ascii")
        and (folder / "test.txt").read_bytes() == contract.script.encode("ascii")
        and io.read(folder / "lab.json") == contract.config,
        "different data or expectation fed to JVM",
    )
    status = io.read(folder / "status.json")
    require(
        status["status"] == "PASS"
        and status["phase"] == "FINISHED"
        and not status["errors"]
        and status["q_bits"] == contract.plan.width
        and status["voltage_contacts_sha256"] == contract.plan.sha256
        and status["total_vectors"] == len(contract.phases)
        and status["reload"] == bool(contract.stage)
        and bool(record["source"]) == bool(contract.stage)
        and not status["build_only"]
        and (status["commands_placed"] == 0) == bool(contract.stage),
        "wrong monitor mode, installation or vector count",
    )
    (initial,) = archived._csv(
        folder / "initial.csv",
        "tick,inputs,clock,observed,observed_q,settled_gt,quiet_gt,pending_ticks,status",
    )
    t = int(initial["tick"])
    require(
        initial["status"] == "PASS"
        and initial["pending_ticks"] == "0"
        and initial["observed_q"] == contract.initial
        and (initial["inputs"], initial["observed"]) == contract.phases[0][:2]
        and initial["clock"] == ""
        and int(initial["quiet_gt"]) >= contract.config["quietTicks"]
        and int(initial["settled_gt"]) >= contract.config["minTicks"],
        "wrong startup state",
    )
    result = mon.replay(
        folder / "voltage.csv",
        contract.plan,
        t,
        contract.initial,
        _intervals(folder, contract, t),
        trace_sha256=record["raw_sha256"]["voltage.csv"],
    )
    return dict(
        **result,
        admission="DEFER",
        scored=False,
        stage=contract.stage,
        reference_sha256=contract.reference_sha256,
        launch_sha256=launch_sha256,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "verify"])
    parser.add_argument("reference", type=Path)
    parser.add_argument("stage", type=int)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--reference-sha256", required=True)
    parser.add_argument("--launch-sha256")
    args = parser.parse_args()
    if (args.action == "verify") != bool(args.launch_sha256):
        parser.error("only verifying an actual capture takes --launch-sha256")
    c = contract(args.reference, args.stage, args.reference_sha256)
    if args.action == "prepare":
        print(prepare(c, args.folder))
    else:
        print(verify(c, args.folder, launch_sha256=args.launch_sha256))


if __name__ == "__main__":
    main()
