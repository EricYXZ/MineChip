"""Run or verify a cold paired transaction experiment on collective_screen inputs.

The default is strict offline replay. --measure creates a new directory and
builds one temporary, version-checked native helper for the entire pair.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from tools.weave3_micro.meter import digest

from . import collective_screen, lab_io as io, mesh_local_probe as probe
from . import mesh_transaction as tx
from .mesh_cluster_route import _metrics, _solve
from .mesh_cluster_screen import evidence, read_pair
from .mesh_cut import require
from .mesh_cut_request import Archive
from .mesh_rescue import Geometry, excess


_RESTORE = re.compile(
    rb"mesh-tx restore pass=(\d+) part=(branch|tree) reverse=([01]) failed=(\d+) "
    rb"size=(\d+) installed=(\d+) refs=(\d+)\r?\n")
_AUDIT = re.compile(
    rb"mesh-tx audit pass=(\d+) arcs=(\d+) claims=(\d+) refs=(\d+) "
    rb"conflicts=(\d+) restored=(\d+)\r?\n")


def controls():
    """The same real solver must connect a complete arm and reject an impossible first pass."""
    def example(blocked):
        masks = ([f"{x} 0 {z} 1" for x in range(5) for z in range(3)] if blocked else [])
        rows = [f"MESH 5 3 1 2 1 {len(masks)} 4 17", "0 0 0 0 0", "1 4 0 4 0", "0 1",
                *masks, "SHELVES 0 0"]
        return ("\n".join(rows) + "\n").encode("ascii")

    return {"open": example(False), "first-blocked": example(True)}


def ledger(progress, arcs, rounds, final):
    """Check all turn numbers, rollback sizes, references, and the terminal congestion."""
    events = []
    turns = []
    cursor = 0
    tokens = sorted([(m.start(), False, m) for m in _RESTORE.finditer(progress)]
                    + [(m.start(), True, m) for m in _AUDIT.finditer(progress)])
    require(len(tokens) == progress.count(b"mesh-tx "), "unrecognized transaction diagnostic")
    for _, audit, match in tokens:
        if audit:
            n, count, claims, refs, conflicts, restored = map(int, match.groups())
            require(n == len(turns) + 1 and n <= rounds and count == arcs
                    and 0 < claims <= refs and refs >= 2 * arcs and 0 <= conflicts < claims
                    and restored == len(events) - cursor, "inconsistent physical owner audit")
            require(not turns or turns[-1]["conflicts"] > 0, "unbudgeted turn after convergence")
            turns.append(dict(turn=n, claims=claims, refs=refs, conflicts=conflicts,
                              restored=restored))
            cursor = len(events)
        else:
            raw = match.groups()
            n, reverse, edge, count, done, refs = map(int, (raw[0], *raw[2:]))
            part = raw[1].decode("ascii")
            require(1 < n == len(turns) + 1 <= rounds and 0 <= edge < arcs
                    and 0 < count <= arcs and 0 <= done < count and refs >= 2 * count,
                    "missing prior routing or invalid bundle size")
            require(reverse == int((n - 1) % 3 == 2)
                    and (part == "branch") == (n - 1 > 7 and (n - 1) % 9 != 0),
                    "unexpected direction or rip-up schedule")
            events.append(dict(turn=n, reverse=bool(reverse), part=part, failed=edge,
                               restored=count, provisional=done, refs=refs))
    require(turns and cursor == len(events) and turns[-1]["conflicts"] == final,
            "missing final pass or uncharged congestion")
    # Native 58-turn runs cannot trigger the long-search stagnation guard.
    require(not final or len(turns) == rounds or rounds > 90, "truncated unresolved solve")
    return dict(passes=turns, rollbacks=events)


def _sources(cut, placed):
    """Bind the anonymous integer geometry, not the original failed solver's paths."""
    pair = read_pair(cut)
    report = io.read(placed / "result.json")
    config = io.read(placed / "settings.json")
    require(report["format"] == "minechip/collective-displacement-1"
            and report["settings"] == digest(placed / "settings.json")
            and config["parent"] == digest(cut / "receipt.json"), "different collective placement")
    cases = {}
    for name, archive in pair.items():
        spec = report["placement"][name]
        path, log = placed / (name + ".mesh"), placed / (name + "-journal.json")
        require(spec["request"] == digest(path) and spec["journal"] == digest(log)
                and config["problems"][name] == sha256(archive.original).hexdigest(),
                "different physical input or placement record")
        data, order = path.read_bytes(), io.read(log)["order"]
        require(not probe._split(data)[1], "transaction experiment contains seeded paths")
        current = Archive.decode(data).net
        require(sorted(order) == sorted(archive.net.rank), "no gate bijection")
        new = replace(archive.net,
                      rank={order[i - 1]: h for i, h in current.rank.items()},
                      positions={order[i - 1]: p for i, p in current.positions.items()}).check()
        collective_screen._check(archive, new, data, order)
        cases[name] = data
    return cases


def _control(folder, key, data):
    row = io.read(folder / "solve.json")
    progress = probe._archived(folder, row, "diagnostic", "progress.txt.gz")
    output = probe._archived(folder, row, "response", "paths.txt.gz")
    require(not row["timeout"], "native control timed out")
    if key == "first-blocked":
        require(row["code"] != 0 and not output and b"isolated mesh contact 0" in progress
                and b"mesh-tx " not in progress, "the cold failure was waived")
        return dict(status="EXPECTED_REJECTION", native=digest(folder / "solve.json"))
    result = probe._score(data, output, row["code"])
    require(result["status"] == "ROUTED" and result["rounds"] == 1,
            "unobstructed control did not resolve immediately")
    verified = ledger(progress, 1, 4, 0)
    require(len(verified["passes"]) == 1 and not verified["rollbacks"],
            "first-pass control used a transaction")
    return dict(status="ROUTED", native=digest(folder / "solve.json"))


def _measurements(folder, name, data, replay):
    case = folder / name
    saved = io.read(case / "solve.json")
    progress = probe._archived(case, saved, "diagnostic", "progress.txt.gz")
    response = probe._archived(case, saved, "response", "paths.txt.gz")
    header = data.splitlines()[0].split()
    count, turns = int(header[5]), int(header[7])
    metrics = _metrics(case, data, turns)
    if saved["code"]:
        # The actual failure and its last diagnostic remain bound on replay.
        require(metrics["status"] == "REJECT", "accepted a native process failure")
        lines = progress.decode("utf8", errors="replace").splitlines()
        return dict(**metrics, failure=(lines[-1] if lines else "no native diagnostic")[-256:])
    require("rounds" in metrics, "native response failed electrical validation")
    final = metrics.get("collisions", 0)
    journal = ledger(progress, count, turns, final)
    require(len(journal["passes"]) == metrics["rounds"], "changed native round count")
    if final:
        # Failed native searches never enter the mobile post-route polish.
        # This path verifies even the unselected competing trees and beds.
        board = Geometry(data, response)
        require(excess(board.disputes) == final and metrics["status"] == "REJECT",
                "changed contention or promoted an unresolved graph")
        last = journal["passes"][-1]
        require(last["claims"] == len(board.cells) + final
                and last["refs"] == sum(map(len, board.cells.values())),
                "native resource ledger differs from the actual final paths")
        journal["disputes"] = [[board.point(p), sorted(owners)]
                               for p, owners in sorted(board.disputes.items())]
        del board
    else:
        require(metrics["status"] == "ROUTED", "not independently validated")
    log = case / "transactions.json"
    io.freeze(log, journal, replay)
    return dict(**metrics, journal=digest(log), rollbacks=len(journal["rollbacks"]),
                restored_limbs=sum(x["restored"] for x in journal["rollbacks"]))


def run(source, placed, folder, *, measure=False):
    source, placed, folder = map(Path, (source, placed, folder))
    require(all(not folder.resolve().is_relative_to(p.resolve())
                and not p.resolve().is_relative_to(folder.resolve()) for p in (source, placed)),
            "overlapping transaction archives")
    cases = _sources(source, placed)
    cpp = tx.source()
    control = controls()
    prior = io.read(placed / "result.json")
    spec = dict(format="minechip/transaction-mesh-1", base=tx.BASE, patched=sha256(cpp).hexdigest(),
                proof=digest(source / "receipt.json"),
                proof_files=evidence(source, io.read(source / "receipt.json")),
                placement=digest(placed / "result.json"), parent_status=prior["status"],
                native_inputs={k: sha256(v).hexdigest() for k, v in {**control, **cases}.items()})
    if measure:
        folder.mkdir(parents=True, exist_ok=False)
    io.freeze(folder / "settings.json", spec, not measure)
    if measure:
        with TemporaryDirectory(prefix="mesh-tx-") as temp:
            command = tx.build(temp, cpp)
            for name, data in control.items():
                _solve(folder / name, command, temp, data)
                _control(folder / name, name, data)
            for name, data in cases.items():
                _solve(folder / name, command, temp, data)
    checked = {k: _control(folder / k, k, data) for k, data in control.items()}
    observations = {}
    for name, data in cases.items():
        result = _measurements(folder, name, data, not measure)
        observations[name] = result
        print(name, result, flush=True)
    a, b = observations.values()
    both = all(x["status"] == "ROUTED" for x in (a, b))
    win = (both and b["mesh_rt"] <= a["mesh_rt"]
           and b["horizontal"] + b["torches"] < a["horizontal"] + a["torches"])
    result = dict(format="minechip/paired-transaction-1", production=False, both_routed=both,
                  status="SCREENED" if win else "REJECT", settings=digest(folder / "settings.json"),
                  controls=checked, observations=observations)
    return io.freeze(folder / "result.json", result, not measure)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("source", "placed", "folder"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--measure", action="store_true")
    print(run(**vars(parser.parse_args()))["status"])
