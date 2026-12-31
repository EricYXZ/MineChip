"""Four-process GT observer chain and standalone Java/Python trace interop.

Neither command launches a game. For the chain pass four independently approved
collector receipt digests and the accepted phase reference digest. The observer
does not assert host cleanliness, timing or full product qualification.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re

from tools.weave3_micro.meter import digest, require

from . import cold, lab_io as io, mem_proof
from . import voltage_monitor as mon, voltage_monitor_observe as observation


def _link(launch, previous, keys, calculated, expected):
    require(launch["source"] == previous, "cold process did not use the immediately preceding save")
    require(
        set(launch["saved"]) == set(keys)
        and "level.dat" in keys
        and all(re.fullmatch("[0-9a-f]{64}", v) for v in launch["saved"].values()),
        "missing or unsigned world fingerprint",
    )
    require(
        launch["anvil_crosscheck"] == calculated == expected,
        "parked material or comparator amplitude changed",
    )


def verify(reference, approved, folders, launch_sha256):
    reference = Path(reference)
    folders = tuple(Path(f) for f in folders)
    hashes = tuple(launch_sha256)
    require(
        len(folders)
        == len({p.resolve(strict=True) for p in folders})
        == len(set(hashes))
        == len(hashes)
        == 4,
        "need four distinct process receipts",
    )
    require(digest(reference / "result.json") == approved, "unapproved reference")
    result = io.read(reference / "result.json")
    require(
        digest(reference / "anvil.json") == result["hashes"]["anvil.json"]
        and digest(reference / "header.json") == result["hashes"]["header.json"],
        "changed physical reference",
    )
    saved = io.read(reference / "anvil.json")
    files = io.read(reference / "header.json")["files"]
    inputs = reference / "inputs"
    require(
        digest(inputs / "cold/result.json") == files["cold/result.json"]
        and all(
            digest(inputs / "board" / key) == files["board/" + key]
            for key in ("pins.json", "geometry.json")
        ),
        "changed release, pins or reference material",
    )
    signed = io.read(inputs / "cold/result.json")["rounds"]
    board = mem_proof.load_board(inputs / "board")
    bounds = cold.extent(board.blocks)
    previous = None
    records = []
    seen = set()
    for i, (root, approved_launch, prior, parked) in enumerate(
        zip(folders, hashes, signed, saved, strict=True)
    ):
        spec = observation.contract(reference, i, approved)
        report = observation.verify(spec, root, launch_sha256=approved_launch)
        launch = io.read(root / "launch.json")
        require(
            launch["take"] not in seen
            and launch["take"]
            and launch["raw_sha256"]["pid.txt"] == digest(root / "pid.txt")
            and int((root / "pid.txt").read_text(encoding="utf-8-sig")) > 0
            and io.read(root / "status.json")["commands_placed"]
            == (len(board.blocks) if not i else 0),
            "repeated process receipt or unexpected installation",
        )
        seen.add(launch["take"])
        require(not (root / "anvil.json").is_symlink(), "redirected save projection")
        blocks, levels = cold._decode(io.read(root / "anvil.json"), bounds)
        _link(
            launch,
            previous,
            prior["saved"].keys(),
            cold.state_hash(blocks, levels),
            parked["image_sha256"],
        )
        projected = [levels[c.xyz] for c in spec.plan.contacts if c.kind == "A"]
        require(projected == parked["samples"], "wrong independent retained site")
        previous = launch["saved"]
        records.append(
            dict(
                **report,
                take=launch["take"],
                anvil_sha256=digest(root / "anvil.json"),
                physical_sha256=launch["anvil_crosscheck"],
            )
        )
    return dict(
        format="minechip/voltage-monitor-chain-1",
        status="PASS",
        admission="DEFER",
        scored=False,
        scope="per-GT Q and physical save succession only",
        stages=records,
        loads=3,
        reference_sha256=approved,
        frames=sum(r["frames"] for r in records),
        comparator_reads=sum(r["comparator_reads"] for r in records),
    )


def interop(folder):
    """Check the standalone Java fixture. This cannot produce a game receipt."""
    folder = Path(folder)
    plan = mon.Plan.parse((folder / "contacts.txt").read_bytes().decode("ascii"))
    require(
        plan
        == mon.Plan(
            (
                mon.Contact("A", (1, 2, 3), (2, 0, 4, 1)),
                mon.Contact("R", (3, -1, 0), (3,)),
                mon.Contact("B", (-7, 99, 6), (5,)),
            ),
            "0" * 64,
        ),
        "unexpected synthetic fixture",
    )

    def check(path):
        return mon.replay(
            path,
            plan,
            10,
            "001001",
            (mon.Interval(11, 12, "100101"), mon.Interval(13, 14, "110100")),
            trace_sha256=digest(path),
        )

    report = check(folder / "synthetic.csv")
    require(
        report["transitions"] == {"A": 2, "R": 1, "B": 1} and report["frames"] == 5,
        "wrong Java fixture transition counts",
    )
    bad = folder / "duplicate.csv"
    require(bad.is_file() and not bad.is_symlink(), "missing rejected duplicate-GT fixture")
    with (folder / "synthetic.csv").open("rb") as accepted:
        prefix = b"".join(accepted.readline() for _ in range(3))
    require(
        bad.stat().st_size == len(prefix) and bad.read_bytes() == prefix,
        "duplicate-GT attempt must stop after the complete opening value",
    )
    try:
        check(bad)
    except ValueError as exc:
        return dict(
            format="minechip/voltage-interop-1",
            status="PASS",
            scored=False,
            scope="synthetic Java interoperability only",
            accepted=report,
            duplicate_rejection=io.public(exc),
            duplicate_sha256=digest(bad),
        )
    raise ValueError("incomplete duplicate-GT attempt accepted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("interop").add_argument("folder", type=Path)
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("reference", type=Path)
    verify_parser.add_argument("folders", nargs=4, type=Path)
    verify_parser.add_argument("--reference-sha256", required=True)
    verify_parser.add_argument("--launch-sha256", nargs=4, required=True)
    args = parser.parse_args()
    if args.action == "interop":
        print(interop(args.folder))
    else:
        print(verify(args.reference, args.reference_sha256, args.folders, args.launch_sha256))


if __name__ == "__main__":
    main()
