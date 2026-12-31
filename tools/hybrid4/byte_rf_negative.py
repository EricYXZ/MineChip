"""Independent falsifications for the two-read contract.

The M2 lab intentionally switches its first read bus to input data while
writing. These prior devices retain their own signed results. Here we test
the stronger continuous-read requirement, and a wrong grant permutation on
a single-copy two-port cell. Neither control may be used to price a 1R bank.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from itertools import product
from pathlib import Path
import shutil

from rededa import redproof
from tools.weave3_micro.meter import digest, require

from . import byte_rf_dual as dual, lab_io as io, mem_proof
from .workload import bits


def _grant_swap(folder, replay):
    board = dual.build()
    changed = deepcopy(board)
    changed.inputs[-1], changed.inputs[-2] = changed.inputs[-2], changed.inputs[-1]
    require(
        changed.blocks == board.blocks
        and changed.outputs == board.outputs
        and set(changed.inputs) == set(board.inputs),
        "a grant fault cannot replace a circuit",
    )
    bad = dual.Cell(changed)
    good = dual.Cell(board)
    require(bad.digest != good.digest, "grant swap was ignored")
    ref, physical, n = dual.miter(bad)
    if not replay:
        folder.mkdir()
    io.freeze(folder / "reference.json", asdict(ref), replay)
    io.freeze(folder / "physical.json", physical, replay)
    io.freeze(
        folder / "contacts.json",
        dict(
            unchanged=sorted(board.blocks.items()),
            wanted=board.inputs,
            actual=changed.inputs,
            outputs=board.outputs,
        ),
        replay,
    )
    if not replay:
        redproof.prove(ref, physical, folder, timeout_ms=20_000, lemmas=True)
    value = redproof.replay(ref, physical, folder, timeout_ms=20_000)
    require(
        value["status"] == "COUNTEREXAMPLE"
        and value["checked_bits"] == n
        and value["state_bits"] == 4
        and value["counterexample"]["mismatches"],
        "a crossed sense mask was accepted",
    )
    return dict(
        status="REJECT",
        native_result=value["status"],
        state_bits=4,
        checked_bits=n,
        contacts_sha256=bad.digest,
        counterexample=digest(folder / "counterexample.json"),
        files=io.hashes(folder),
    )


def _old(folder, source, replay):
    if not replay:
        folder.mkdir()
        for name in (
            "selection.json",
            "proofs/B/geometry.json",
            "proofs/B/pins.json",
            "proofs/B/summary.json",
            "proofs/B/redproof.json",
            "proofs/B/redproof.trace",
        ):
            origin = Path(source) / name
            require(
                origin.is_file() and not origin.is_symlink(),
                "missing independently signed M2 input",
            )
            shutil.copyfile(origin, folder / origin.name)
            require(digest(origin) == digest(folder / origin.name), "incomplete M2 copy")
    selected = io.read(folder / "selection.json")["boards"]["B"]
    receipt = io.read(folder / "summary.json")
    require(
        selected["details"]["certificate_sha256"] == digest(folder / "summary.json")
        and receipt["status"] == "PROVED"
        and receipt["reads"] == 2
        and all(
            receipt["hashes"][name] == digest(folder / name)
            for name in ("geometry.json", "pins.json", "redproof.json", "redproof.trace")
        ),
        "different M2 dual-return trial",
    )
    board = mem_proof.load_board(folder)
    e = mem_proof.Extracted(board)
    ref, physical, n = mem_proof.miter(e)
    check = redproof.replay(ref, physical, folder, timeout_ms=120_000)
    require(
        check["status"] == "PROVED"
        and check["checked_bits"] == n == receipt["checked_bits"]
        and e.digest == receipt["contacts_sha256"],
        "original M2 contract changed",
    )
    unit = ((1 << e.width) - 1) // 15
    # WE alone must not substitute D for either live read before the edge.
    # Each addressed row is distinct, even at a write/read alias.
    previous = tuple(unit * ((r + 1) % 16) for r in range(e.depth))
    data = 11 * unit
    observations = []
    rejected = []
    for ant, enable in product(range(e.depth), (0, 1)):
        requested = (ant, (ant + 3) % e.depth)
        address = (ant + 1) % e.depth
        drive = (
            bits(data, e.width)
            + "".join(bits(i, e.aw) for i in (address, *requested))
            + f"{enable}00"
        )
        values = e.levels(drive, "0" * len(e.outputs), previous)
        observed = [
            sum(values[e.probes["bus", k, j]] << (4 * j) for j in range(e.lanes))
            for k in range(e.reads)
        ]
        expected = [previous[index] for index in requested]
        row = dict(
            drive=drive,
            write_enable=enable,
            write_address=address,
            addresses=requested,
            required=expected,
            actual=observed,
        )
        observations.append(row)
        if observed != expected:
            rejected.append(row)
    require(
        rejected
        and all(r["write_enable"] == 1 for r in rejected)
        and any(r["actual"][0] == data and r["required"][0] != data for r in rejected),
        "the independent continuous-read control was not falsified",
    )
    return dict(
        status="REJECT",
        scope="only the stronger concurrent read contract",
        original_status="PROVED",
        original_endpoints=n,
        contacts_sha256=e.digest,
        prior_word=previous,
        data=data,
        observations=observations,
        incompatible=len(rejected),
        first=rejected[0],
        files=io.hashes(folder),
    )


def run(folder, *, source=None, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        crossed = _grant_swap(folder / "swapped", replay)
        prior = _old(folder / "prior", source, replay)
        return io.freeze(
            folder / "result.json",
            dict(
                format="minechip/dual-read-controls-1",
                status="REJECT",
                scored=False,
                java=False,
                swapped=crossed,
                prior=prior,
            ),
            replay,
        )
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failed.json",
                dict(
                    reason=io.public(exc),
                    kind=type(exc).__name__,
                    hashes={
                        p.relative_to(folder).as_posix(): digest(p)
                        for p in folder.rglob("*")
                        if p.is_file()
                    },
                ),
                False,
            )
        raise
