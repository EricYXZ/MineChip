"""Read-only, self-contained verification of completed or adverse array-gate trees.

The external index binds paths including empty attempted launch directories.
It contains no machine-local root, source checkout path, save or executable.
The original qualification rules remain authoritative. The extra checks
replay the good prefixes of failed attempts and the historical controls
nested in the two independent physical installation receipts.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import re

from tools.weave3_micro.meter import digest, require

from . import array_qualification_cold as chain, array_qualification_gate as gate
from . import array_qualification_meter as timing, byte_lab_meter as transactions
from . import byte_lab_vectors as vectors, cold, lab, lab_io as io, meter

FORMAT = "minechip/array-gate-portable-1"
_SUFFIXES = (".json", ".csv", ".txt", ".trace", ".bin.gz")
_COLD = re.compile(r"cold-([AB])-([0-9]{3})")
_GROUP = re.compile(r"(ABBA|BAAB)-([0-9]{3})")


def _inventory(root):
    """Hash a narrow set of portable files without following filesystem links."""
    paths, directories, names = {}, [], set()
    pending = [root]
    while pending:
        base = pending.pop()
        require(
            base.is_dir()
            and not base.is_symlink()
            and not getattr(base, "is_junction", lambda: False)(),
            "redirected evidence root",
        )
        for p in sorted(base.iterdir()):
            relative = p.relative_to(root).as_posix()
            name = p.name
            folded = relative.casefold()
            require(
                not p.is_symlink()
                and not getattr(p, "is_junction", lambda: False)()
                and folded not in names
                and name == name.rstrip(" .")
                and not re.search(r'[\x00-\x1f<>:"\\|?*]', name)
                and not re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])", name.split(".")[0]),
                "non-portable, aliased or redirected evidence entry",
            )
            names.add(folded)
            if p.is_dir():
                pending.append(p)
                directories.append(relative)
            else:
                require(p.is_file() and name.endswith(_SUFFIXES), "runnable or unknown gate file")
                paths[relative] = digest(p)
    return dict(files=dict(sorted(paths.items())), directories=sorted(directories))


def _entries(path, directories, files):
    found = list(path.iterdir())
    require(
        {p.name for p in found if p.is_dir()} == set(directories)
        and {p.name for p in found if p.is_file()} == set(files),
        f"missing or unreported trial in {path.name}",
    )


def _raw(path, *, cold_stage=None, complete=True):
    """Check the full live-output vocabulary, including split-midnight launches."""
    names = {io.ALIASES.get(name, name) for name in io.STANDARD}
    names.update(("host.json", "launch.json", "lifecycle.txt"))
    if cold_stage is not None:
        names.update(("anvil.json", "levels.csv"))
        if cold_stage:
            names.add("reload.txt")
    found = {p.name for p in path.iterdir() if p.is_file()}
    optional = (
        {"rotation.json"} if complete else {"rotation.json", "failure.txt", "teardown-stall.txt"}
    )
    require(
        not any(p.is_dir() for p in path.iterdir())
        and found <= names | optional
        and (not complete or names <= found),
        "missing or unreported raw launch contents",
    )
    return io.hashes(path)


def _cold_shape(path):
    hit = _COLD.fullmatch(path.name)
    require(hit and 1 <= int(hit[2]) <= gate.COLD_LIMIT, "unknown cold sequence")
    failed = (path / "failed.json").is_file()
    name = "failed.json" if failed else "result.json"
    report = io.read(path / name)
    rows = report["completed" if failed else "rounds"]
    n = len(rows)
    expected = {f"stage{i}" for i in range(n)}
    if failed:
        require(
            report["stage"] == n < 4 and report["status"] == "FAILED", "invalid failed stage number"
        )
        tail = path / f"stage{n}"
        if tail.exists():
            expected.add(tail.name)
            require(
                _raw(tail, cold_stage=n, complete=False) == report["captured"],
                "changed terminal cold failure",
            )
        else:
            require(not report["captured"], "missing failed cold trial")
    else:
        require(
            1 <= n <= 4 and report["side"] == hit[1] and report["loads"] == n - 1,
            "shortened or swapped cold release",
        )
    _entries(path, expected, {"header.json", name})
    for i, row in enumerate(rows):
        require(
            row["stage"] == i and row["hashes"] == _raw(path / f"stage{i}", cold_stage=i),
            "changed pre-failure or released cold stage",
        )
    return dict(
        id=path.name,
        status=report["status"],
        complete=n,
        failure=failed,
        directories=sorted(expected),
        receipt_sha256=digest(path / name),
    )


def _group_shape(path):
    hit = _GROUP.fullmatch(path.name)
    require(hit and 1 <= int(hit[2]) <= timing.MAX_GROUPS_PER_ORDER, "unknown crossover group")
    order = hit[1]
    failed = (path / "failed.json").is_file()
    reports = set()
    if (path / "result.json").is_file():
        reports.add("result.json")
    if failed:
        reports.add("failed.json")
    require(reports, "missing group verdict")
    names = {p.name for p in path.iterdir() if p.is_dir()}
    length = len(names)
    require(
        length <= 4
        and (failed or length == 4)
        and names == {f"{i}{label}" for i, label in enumerate(order[:length])},
        "missing, skipped or reordered trial directory",
    )
    _entries(path, names, reports)
    if failed:
        receipt = io.read(path / "failed.json")
        require(
            receipt["group"] == path.name and receipt["files"] == timing._records(path),
            "changed failed group raw files",
        )
    if "result.json" in reports:
        group = io.read(path / "result.json")
        require(
            length == 4
            and group["id"] == path.name
            and group["order"] == order
            and len(group["runs"]) == 4,
            "completed group lost a trial",
        )
    for i, label in enumerate(order[:length]):
        hashes = _raw(path / f"{i}{label}", complete=not failed or i + 1 < length)
        if "result.json" in reports:
            require(
                group["runs"][i]["board"] == label and group["runs"][i]["hashes"] == hashes,
                "timing receipt belongs to a different or absent trial",
            )
    status = "FAILED" if failed else ("VALID" if group["valid"] else "INVALID")
    return dict(
        id=path.name,
        order=order,
        status=status,
        attempted=length,
        receipt_sha256=digest(path / ("failed.json" if failed else "result.json")),
    )


def _series(path):
    report = io.read(path / "result.json")
    groups = []
    for g in report["groups"]:
        expected = path / g["id"]
        require(
            _GROUP.fullmatch(g["id"]) and expected.is_dir(), "missing accepted or invalid group"
        )
        item = _group_shape(expected)
        require(
            item["status"] == ("VALID" if g["valid"] else "INVALID")
            and g["raw_receipt_sha256"] == item["receipt_sha256"],
            "changed group classification",
        )
        groups.append(item)
    if "failure" in report:
        failure = report["failure"]
        require(
            report["status"] == "FAILED"
            and _GROUP.fullmatch(failure["group"])
            and failure == io.read(path / failure["group"] / "failed.json"),
            "missing or substituted timing failure",
        )
        item = _group_shape(path / failure["group"])
        require(item["status"] == "FAILED", "failed group was replaced")
        groups.append(item)
    names = {g["id"] for g in groups}
    require(len(names) == len(groups), "repeated timed group")
    files = {"header.json", "result.json"}
    if report["scored"]:
        files.add("phase-ledger.json")
    _entries(path, names, files)
    return groups


def inventory(folder):
    """Produce the exact external archive specification. Do not change the gate."""
    folder = Path(folder)
    data = _inventory(folder)
    failed = folder / "preparation-failed.json"
    if failed.exists():
        _entries(folder, {"source"} if (folder / "source").exists() else set(), {failed.name})
        record = io.read(failed)
        require(
            record.get("scored") is False
            and isinstance(record.get("kind"), str)
            and isinstance(record.get("reason"), str),
            "invalid failed preparation",
        )
        return dict(
            format=FORMAT,
            kind="preparation-failed",
            selection_sha256=None,
            inventory_sha256=io.sha(data),
            **data,
            cold=[],
            crossover=[],
            failure=record,
        )
    selection = io.read(folder / "selection.json")
    kind = selection["kind"]
    require(
        kind in ("byte", "file") and selection["format"] == gate.FORMAT,
        "unknown array qualification",
    )
    roles = {"review", "proof"} | ({"center"} if kind == "byte" else set())
    _entries(folder / "source", roles, set())
    _entries(folder / "source/review", {"inputs"}, {"inputs.json", "result.json"})
    names = {"source"}
    files = {"selection.json"}
    chains = []
    for path in sorted(folder.glob("cold-*")):
        chains.append(_cold_shape(path))
        names.add(path.name)
    groups = []
    if (folder / "timing").exists():
        groups = _series(folder / "timing")
        names.add("timing")
        files.add("result.json")
    _entries(folder, names, files)
    return dict(
        format=FORMAT,
        kind=kind,
        selection_sha256=digest(folder / "selection.json"),
        inventory_sha256=io.sha(data),
        **data,
        cold=chains,
        crossover=groups,
    )


def seal(folder, index):
    """Create an external sidecar without adding anything to a frozen result."""
    folder, index = Path(folder), Path(index)
    require(
        not index.resolve().is_relative_to(folder.resolve()) and not index.exists(),
        "archive index must be new and outside the gate",
    )
    return io.freeze(index, inventory(folder), False)


def _launch_failure(path, recorded, tag, previous=None):
    """A launcher failure can be authenticated, never rerun or marked successful."""
    if not path.is_dir() or not any(path.iterdir()):
        return "no launch material"
    info = io.read(path / "launch.json")
    require(
        re.fullmatch(r"hy4_" + re.escape(tag) + r"_[0-9a-f]{16}", info["take"])
        and info["source"] == (previous["saved"] if previous is not None else None),
        "wrong attempt or preceding save on failed launch",
    )
    if "launch_error" not in info:
        return None
    require(info["launch_error"] == recorded["reason"], "changed launcher failure reason")
    for name, checksum in info["raw_sha256"].items():
        if name == "latest.log":
            io.lifecycle(path, checksum)
        elif name == "failure.txt":
            # This projection is intentionally redacted by lab_io._collect.
            require((path / name).is_file(), "missing redacted failure")
        else:
            require(
                digest(path / io.ALIASES.get(name, name)) == checksum, "changed failed Java file"
            )
    return "recorded launcher error"


def _same_failure(recorded, exc):
    require(
        recorded["kind"] == type(exc).__name__ and recorded["reason"] == io.public(exc),
        "failed launch no longer reproduces its original diagnostic",
    )


def _failed_cold(path, board, view, stages):
    failed = io.read(path / "failed.json")
    previous = None
    cfg = io.read(path / "header.json")["config"]
    for n in range(failed["stage"] + 1):
        dest = path / f"stage{n}"
        terminal = n == failed["stage"]
        if terminal:
            tag = f"qualification_{board.side}_{n}"
            blocked = _launch_failure(dest, failed, tag, previous)
            if blocked:
                require(failed["progress"] is None, "launcher error after captured physics")
                return dict(id=path.name, verified_prefix=n, terminal=blocked)
        phases = stages[n]
        current, bounds, air = cold._stage(board.fixture, [p.pins for p in phases])
        reader = None
        try:
            reader = chain.reader(dest, board, view, phases)
            row = chain._verify(dest, board, phases, current, bounds, air, cfg, previous, n, reader)
        except Exception as exc:
            if not terminal:
                raise
            _same_failure(failed, exc)
            require(
                io.sha(failed["progress"]) == io.sha(reader.summary() if reader else None),
                "changed failed GT progress",
            )
            return dict(id=path.name, verified_prefix=n, terminal="reproduced cold audit error")
        require(
            not terminal
            and row["status"] == "PASS"
            and io.sha(row) == io.sha(failed["completed"][n]),
            "failed chain prefix changed",
        )
        previous = row
    raise ValueError("the original cold error disappeared")


def _timed_row(dest, label, trials):
    spec, sources, cfg, probes, expected = trials[label]
    tag = f"{dest.parent.name}_{dest.name}"
    launch = io.validate(dest, spec, tag, sources, cfg, spec.geometry["chunks"])
    evidence = meter.audit(dest, spec, cfg, launch["chunks"], 0, vectors.PREFIX, probes, expected)
    return dict(board=label, **launch, **evidence)


def _failed_group(path, pair, phases, latest, seen):
    failure = io.read(path / "failed.json")
    order = path.name.split("-", 1)[0]
    _, trials = timing.prepare(pair, phases)
    rows = []
    for i, side in enumerate(order):
        dest = path / f"{i}{side}"
        reason = _launch_failure(dest, failure, f"{path.name}_{dest.name}")
        if reason:
            require(
                not (path / "result.json").exists()
                and not any((path / f"{j}{order[j]}").exists() for j in range(i + 1, 4)),
                "another trial follows an aborted launch",
            )
            return dict(id=path.name, verified_prefix=i, terminal=reason)
        try:
            row = _timed_row(dest, side, trials)
        except Exception as exc:
            require(
                not (path / "result.json").exists()
                and not any((path / f"{j}{order[j]}").exists() for j in range(i + 1, 4)),
                "failing launch not last in interrupted group",
            )
            _same_failure(failure, exc)
            return dict(id=path.name, verified_prefix=i, terminal="reproduced timed audit error")
        rows.append(row)
    # A group can be physically complete yet fail the subsequent whole-
    # transaction or chronological check. Replay that stage too.
    try:
        item = lab.group(order, rows)
        item["id"] = path.name
        io.freeze(path / "result.json", item, True)
        for i, row in enumerate(rows):
            require(
                row["take"] not in seen and latest < datetime.fromisoformat(row["start_utc"]),
                "timing overlaps a cold or previous timed take",
            )
            seen.add(row["take"])
            latest = datetime.fromisoformat(row["end_utc"])
            tx = transactions.transaction(path / f"{i}{row['board']}", row, phases)
            if pair[0].depth == 31:
                from . import array_qualification_file as native

                require(
                    row["ticks"] == native.PHASES * native.SPAN
                    and row["probes"] == 992
                    and tx["max_transaction_gt"] == 2 * native.SPAN,
                    "shortened fixed timing or changed exposure",
                )
    except Exception as exc:
        _same_failure(failure, exc)
        return dict(id=path.name, verified_prefix=4, terminal="reproduced transaction error")
    raise ValueError("the original timing error disappeared")


def _failures(root, index):
    incomplete = [record for record in index["cold"] if record["failure"]]
    missing = [g for g in index["crossover"] if g["status"] == "FAILED"]
    if not incomplete and not missing:
        return []
    plan = gate._load(root)
    pair, view, stages, phases, _ = plan
    results = []
    for entry in incomplete:
        path = root / entry["id"]
        side = _COLD.fullmatch(path.name)[1]
        results.append(_failed_cold(path, pair["AB".index(side)], view, stages))
    if missing:
        require(
            len(missing) == 1 and missing[0] == index["crossover"][-1],
            "timing resumed after a failed attempt",
        )
        _, latest = gate._history(root, plan, replay=False)
        earlier = set()
        for entry in index["crossover"][:-1]:
            group = io.read(root / "timing" / entry["id"] / "result.json")
            for row in group["runs"]:
                earlier.add(row["take"])
                latest = datetime.fromisoformat(row["end_utc"])
        results.append(
            _failed_group(root / "timing" / missing[0]["id"], pair, phases, latest, earlier)
        )
    return results


def _originals(root, kind):
    """Restore historical raw hazards, corrected direct observations, and both event orders."""
    from . import async_decode_lab as observed, async_decode_study as study

    source = root / "source/review/inputs"
    correction = source / "retimed"
    adjusted = study.run(correction, replay=True)
    first = observed.observe(correction, replay=True)
    require(
        adjusted["status"] == "SCREENED" and first["status"] == "PASS",
        "binary retiming no longer reproduces",
    )
    reports = dict(control=first["status"], electrical=adjusted["status"])
    if kind == "file":
        from . import byte_rf_observe as native

        verdicts = native.replay(source / "voltage")["observations"]
        require(verdicts == {"A": "REJECT", "B": "PASS"}, "missing original file counterexample")
        reports.update(original_control=verdicts["A"], voltage=verdicts["B"])
    else:
        from . import byte_lab, byte_lab_arm, byte_lab_observe

        original = byte_lab.audit(source / "paired", deep=True)
        before = [
            byte_lab_observe.run(source / f"original_{side}", replay=True)["status"]
            for side in ("a", "b")
        ]
        after = byte_lab_arm.run(source / "voltage", replay=True)
        require(
            original["status"] == "DEFER"
            and not original["scored"]
            and before == ["REJECT", "FAILED"]
            and after["status"] == "PASS",
            "missing rejected control or original commissioning failure",
        )
        reports.update(
            original_control=before[0],
            original_voltage=before[1],
            commissioned=after["status"],
            center="PASS",
        )
    return reports


def replay(folder, index, *, expected_sha256=None):
    """Full offline recheck. A failure stays FAILED and a noisy group stays unscored."""
    root, index = Path(folder), Path(index)
    checksum = digest(index)
    require(expected_sha256 is None or checksum == expected_sha256, "unexpected portable index")
    snapshot = io.freeze(index, inventory(root), True)
    if snapshot["kind"] == "preparation-failed":
        # A missing external input cannot be regenerated from an interrupted
        # copy. Authenticate only the recorded prefix, never a qualification.
        return dict(
            format=FORMAT,
            index_sha256=checksum,
            kind=snapshot["kind"],
            verdict="FAILED",
            scored=False,
            admission="DEFER",
            files=len(snapshot["files"]),
            historical={},
            cold=[],
            crossover=[],
            failed_prefixes=[
                dict(terminal="recorded preparation error", evidence=snapshot["failure"])
            ],
        )
    result = gate.audit(root, deep=True)
    controls = _originals(root, snapshot["kind"])
    failures = _failures(root, snapshot)
    require(
        not failures or (not result["scored"] and result["status"] == "FAILED"),
        "failed qualification was scored",
    )
    return dict(
        format=FORMAT,
        index_sha256=checksum,
        kind=snapshot["kind"],
        verdict=result["status"],
        scored=result["scored"],
        admission=result["admission"],
        files=len(snapshot["files"]),
        historical=controls,
        cold=snapshot["cold"],
        crossover=snapshot["crossover"],
        failed_prefixes=failures,
        qualification_sha256=io.sha(result),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["seal", "replay"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("index", type=Path)
    args = parser.parse_args()
    if args.action == "seal":
        record = seal(args.folder, args.index)
        print("Inventory only", len(record["files"]), digest(args.index))
    else:
        print(replay(args.folder, args.index), flush=True)


if __name__ == "__main__":
    main()
