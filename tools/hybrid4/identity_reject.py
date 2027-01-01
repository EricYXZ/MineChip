"""Reproduce a historical library-label failure without recompiling the board.

The old global permutation is reconstructed from the original seed, then the
real native macro elaborator must diagnose that exact renamed formal. The
new scope-aware permutation must elaborate the same memories as the source.
Neither result substitutes for a successful public cold identity trial.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from minechip.paths import ROOT
from rededa.frontend import native_macro
from tools.quiet_host import clean_record
from tools.weave3_identity import permutation
from tools.weave3_micro.meter import digest, require

from . import chip_cold, chip_identity, lab_io as io


def _failure(files, top, mapping):
    try:
        native_macro.explicit(files, top, ())
    except ValueError as exc:
        message = re.search(r"unknown or duplicated memory connection '([A-Za-z0-9_]+)'", str(exc))
        require(message, "different macro elaboration failure")
        name = message[1]
        original, = [old for old, new in mapping.items() if new == name]
        return dict(formal=original, rewritten=name, error=message[0])
    raise ValueError("formerly invalid library names unexpectedly passed")


def _memories(files, top):
    result = native_macro.explicit(files, top, ())
    slots = sorted((m.kind, m.depth, m.width) for m in result.instances)
    require(slots, "original explicit storage disappeared")
    return slots


def run(source, folder, *, replay=False):
    source, folder = Path(source), Path(folder)
    trial = source / "rename-01"
    old = io.read(trial / "selection.json")
    log = io.read(source / "terminal.json")
    design = io.read(source / "compile/selection.json")["design"]
    require(log["status"] == "FAILED" and log["step"] == "identity"
            and log["index"] == design["index"] and log["family"] == design["family"]
            and design == chip_cold.describe(log["index"]) and len(design["entry"]) == 1
            and not (trial / "identity.json").exists() and not (trial / "die/signoff.json").exists()
            and not clean_record(io.read(trial / "host.json")), "not a failed public permutation")
    entry = ROOT / design["entry"][0]
    bad, mapping, previous = permutation(entry, old["seed"])
    originals = [trial / "rtl" / name for name in bad]
    require(old["files"] == list(bad) and old["identifiers"] == len(mapping)
            and io.sha(mapping) == old["mapping_sha256"]
            and old["source_sha256"] == [digest(p) for p in originals]
            and sorted(p.name for p in (trial / "rtl").iterdir()) == sorted(bad)
            and all(p.read_bytes() == bad[p.name] for p in originals)
            and io.read(trial / "die/constraints.json")["top"] == previous,
            "different invalid input, mapping or top")
    invalid = _failure(originals, previous, mapping)
    fixed, names, target = chip_identity._permutation([entry], old["seed"])
    initial = _memories([entry], design["top"])
    with TemporaryDirectory(prefix="scope-") as tmp:
        files = []
        for key, data in fixed.items():
            path = Path(tmp) / key
            path.write_bytes(data)
            files.append(path)
        require(_memories(files, target) == initial, "memory interface changed after correction")
        corrected = [digest(p) for p in files]
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    return io.freeze(folder / "result.json", dict(
        format="minechip/permutation-failure-1", status="FAILED", family=log["family"],
        old=old["identifiers"], corrected=len(names), negative=invalid, corrected_files=list(fixed),
        corrected_sha256=corrected, memories=initial, recovered="ELABORATED", cold_claim=False,
        originals={rel: digest(source / rel) for rel in (
            "terminal.json", "compile/selection.json", "rename-01/selection.json",
            "rename-01/host.json", "rename-01/die/constraints.json")},
    ), replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    row = run(**vars(p.parse_args(argv)))
    print(row["status"], row["negative"], row["old"], row["corrected"], row["memories"])


if __name__ == "__main__":
    main()
