"""Inventory and replay independent installation attempts without a working tree."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from . import address_install_study
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _inventory, _read

FORMAT = "minechip/address-install-manifest-1"


def _sha(files):
    return sha256(_json(files)).hexdigest()


def inventory(project, archive, folders):
    """The original CPU contributes just its layout, PDK and selected bank proof.

    The per-file names are relative to each supplied root. Additional CPU
    activity measurements require osc.json separately. Neither the signed
    world nor game binaries are needed for these static checks.
    """
    project, archive = Path(project), Path(archive)
    frozen = _inventory(archive)
    rows = {}
    masters = set()
    for p in map(Path, folders):
        check(p.name not in rows, "reused installation record")
        result = _read(p / "summary.json")
        check(result["frozen_sha256"] == _sha(frozen)
              and result["format"] == "minechip/address-install-screen-1",
              "different upstream phase or installation record")
        files = _inventory(p)
        rows[p.name] = dict(
            files=files, evidence_sha256=_sha(files), assessed=result["status"], stage=result["stage"],
            verdict=result["verdict"], lift=result["lift"], spaced="spacing" in result,
            brace=result.get("brace", False),
        )
        masters.add(result["original"]["master_sha256"])
    check(bool(rows) and len(masters) == 1, "a manifest must describe one common measured bank")
    matches = []
    for record in (project / "banks").glob("*/boundary.json"):
        if json.loads(record.read_bytes()).get("evidence_sha256") in masters:
            matches.append(record.parent)
    check(len(matches) == 1, "missing or ambiguous native boundary proof")
    source = {k: sha256((project / k).read_bytes()).hexdigest()
              for k in ("layout.json", "process.json")}
    for k, v in _inventory(matches[0]).items():
        source[matches[0].relative_to(project).as_posix() + "/" + k] = v
    for label in rows:
        check(label not in ("", ".", "..") and "/" not in label and "\\" not in label,
              "invalid installation evidence label")
    return dict(
        format=FORMAT, project=dict(files=source, evidence_sha256=_sha(source)),
        archive=dict(files=frozen, evidence_sha256=_sha(frozen)),
        trials=rows, entry="tools.hybrid4.address_install_study.replay",
        call_order=["project", "archive", "trial", "expected_sha256"],
    )


def publish(project, archive, folders, destination):
    result = inventory(project, archive, folders)
    return _file(Path(destination), result, False)


def replay(project, archive, root, manifest, *, expected_sha256=None):
    """Recheck the original failure sequence, not just the first passing overlay."""
    manifest = Path(manifest)
    result = _read(manifest)
    check(result["format"] == FORMAT and result["trials"], "unknown or empty installation index")
    check(expected_sha256 is None or sha256(_json(result)).hexdigest() == expected_sha256,
          "installation manifest changed")
    for name in result["trials"]:
        check(name not in ("", ".", "..") and not set("/\\:").intersection(name),
              "unsafe trial directory")
    folders = [Path(root) / k for k in result["trials"]]
    check(result == inventory(project, archive, folders), "different installation inputs")
    answers = {}
    for folder in folders:
        row = result["trials"][folder.name]
        recorded = address_install_study.replay(
            project, archive, folder, expected_sha256=row["evidence_sha256"],
        )
        check((recorded["measured"], recorded["stage"], recorded["verdict"])
              == (row["assessed"], row["stage"], row["verdict"]), "different physical verdict")
        answers[folder.name] = recorded
    return dict(status="REPLAYED", attempts=answers, evidence_sha256=sha256(_json(result)).hexdigest())


def main(argv=None):
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    for key in ("project", "archive", "root", "manifest"):
        p.add_argument(key, type=Path)
    p.add_argument("--expected-sha256")
    args = p.parse_args(argv)
    print(json.dumps(replay(**vars(args)), indent=2))


if __name__ == "__main__":
    main()
