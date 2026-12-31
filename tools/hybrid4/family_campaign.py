"""Serial public compiles, metamorphic trials and independent Java releases.

The qualified clock runner owns the machine. This controller never parallelizes
captures, ranks timings, edits a failed attempt or runs a game for other roles.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import traceback

from minechip.paths import ROOT
from tools.quiet_host import clean_record
from tools.weave3_cold import cases
from tools.weave3_micro.meter import digest, require
from . import chip_cold, chip_identity, lab_io as io, trial_index


def _log(*values):
    print(datetime.now(timezone.utc).isoformat(), *values, flush=True)


def rename(home, project, entries, *, attempts, seed=9503, repeat=87211):
    """An incomplete or differing recompile is a failure, never a new seed draw."""
    for j in range(1, attempts+1):
        path = home / f"rename-{j:02}"
        try:
            data = chip_identity.run([ROOT / v for v in entries], project, path,
                                     seed=seed, hash_seed=repeat)
        except ValueError as exc:
            if (str(exc) != "contaminated cold trial" or not (path / "host.json").exists()
                    or clean_record(io.read(path / "host.json"))):
                raise
            _log("INVALID host", path.name)
            continue
        _log("IDENTICAL", path.name, data["mapping_size"], "identifiers",
             data["geometric"]["blocks"], data["packaged"]["physical"]["blocks"])
        return path
    raise ValueError("no clean metamorphic trial")


def run(root, batch, indices, *, cold_attempts=4, release_attempts=5):
    """A failure in one family does not suppress the evidence for another."""
    root = Path(root).resolve()
    batch = Path(batch).resolve()
    plans = cases()
    require(batch != root and batch.is_relative_to(root) and len(set(indices)) == len(indices)
            and indices and all(0 <= i < len(plans) for i in indices)
            and min(cold_attempts, release_attempts) >= 1, "invalid family selection")
    batch.mkdir(parents=True, exist_ok=False)
    io.freeze(batch / "selection.json", dict(
        format="minechip/public-series-1", cases=[chip_cold.describe(i) for i in indices],
        hash_seed=1729, rename_hash_seed=87211, permutation_seed=9503,
        cold_attempts=cold_attempts, release_attempts=release_attempts), False)
    all_trials = []
    for i in indices:
        label, entries = plans[i]
        home = batch / label
        _log("START", i, label)
        home.mkdir()
        step = "compile"
        try:
            project = chip_cold.compile_case(home / "compile", i, hash_seed=1729,
                                             attempts=cold_attempts)
            result = io.read(home / "compile/compile.json")
            _log("COLD", label, result["accepted"], result["bare"]["blocks"],
                 result["packaged"]["blocks"], result["packaged"]["heights"])
            step = "identity"
            variant = rename(home, project, entries, attempts=cold_attempts)
            step = "release"
            chip_cold.release_case(project, home / "java", attempts=release_attempts)
            step = "join"
            index = trial_index.Index(root)
            match = index.campaign(home.relative_to(root).as_posix(), "family")
            io.freeze(home / "replay-plan.json", index.export(), False)
            row = dict(**match, index=i, identity=digest(variant / "identity.json"),
                       releases=digest(home / "java/releases.json"),
                       replay=digest(home / "replay-plan.json"))
            _log("QUALIFIED", label, match)
        except Exception as exc:
            traceback.print_exc()
            row = dict(family=label, index=i, status="FAILED", step=step, reason=io.public(exc))
            _log("FAILED", label, step, row["reason"])
        io.freeze(home / "terminal.json", row, False)
        all_trials.append(row)
    io.freeze(batch / "summary.json", all_trials, False)
    _log("BATCH", [(item["family"], item["status"]) for item in all_trials])
    return all_trials


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("batch", type=Path)
    parser.add_argument("indices", nargs="+", type=int)
    args = parser.parse_args(argv)
    trials = run(args.root, args.batch, args.indices)
    return int(any(r["status"] != "CLOSED" for r in trials))


if __name__ == "__main__":
    raise SystemExit(main())
