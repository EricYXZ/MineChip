"""Serial public-CLI experiment for the open-instruction CPU.

Only an original empty-directory compile is eligible. Subsequent steps
operate on its exact cold products, never an experimental mesh snapshot.
Keep all three crossovers even when a static target is missed. The signed
observations and quantitative acceptance are distinct.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import traceback

from minechip.paths import ROOT
from tools.quiet_host import clean_record
from tools.weave3_cold import cases
from tools.weave3_identity import ENTRY
from tools.weave3_micro.meter import digest, require
from . import chip_blind, chip_cold, chip_identity, chip_lab, chip_views, family_campaign
from . import lab_io as io, pad_guide, trial_index
from .chip_lab_board import safe

ROLE = "rv32"
FIRMWARE = ENTRY.with_name("ram.S").relative_to(ROOT).as_posix()
STAGES = ("compile", "rename", "hash", "release", "blind", "reference", "packaging", "finished",
          "plates", "join")


def _log(*values):
    print(datetime.now(timezone.utc).isoformat(), *values, flush=True)


def _compiled(root):
    folder = root / "compile"
    record = io.read(folder / "compile.json")
    config = io.read(folder / "selection.json")
    require(config["design"] == chip_cold.describe(config["design"]["index"])
            and config["design"]["family"] == ROLE and config["hash_seed"] == 1729
            and record["selection"] == digest(folder / "selection.json"),
            "different compile requirement")
    project = safe(folder, record["accepted"]) / "die"
    for role, path in (("bare", project), ("packaged", project / "packaged")):
        row = record[role]
        require(row == chip_cold.project_summary(path), "cold implementation changed")
        sign = io.read(path / "signoff.json")
        socket = io.read(path / "firmware/socket/binding.json")
        phase = io.read(path / "firmware/strength/summary.json")
        require(row["checked"] == 1803 and socket["checked_bits"] == 1809
                and socket["free_instruction_bits"] == 32 and socket["address_bits"] == 6
                and socket["rtl_sha256"] == row["rtl"] and socket["status"] == "PROVED"
                and socket["program_sha256"] == sign["bindings"]["firmware/program.hex"]
                and phase["status"] == "PROVED" and phase["masks"] == 512
                and phase["address_phase"]["status"] == "PASS"
                and phase["address_phase"]["offsets_rt"] == [0, 3, 6, 9, 12, 15],
                "incomplete physical readback, alignment or open-instruction proof")
    return project


def _identity(root, project, tag):
    attempts = sorted(root.glob(tag + "-*"))
    require(attempts, "missing identity trial")
    for i, path in enumerate(attempts, 1):
        require(path.name == f"{tag}-{i:02}", "omitted identity trial")
        if i < len(attempts):
            require(not clean_record(io.read(path / "host.json"))
                    and not (path / "identity.json").exists(), "suppressed identity result")
    trial = io.read(attempts[-1] / "identity.json")
    require(trial["status"] == "PASS" and not trial["differences"]
            and trial["mapping_size"] == (247 if tag == "rename" else 0)
            and (trial["seed"] is not None) == (tag == "rename") and trial["hash_seed"] == 87211
            and trial["original_signoff"] == digest(project / "signoff.json")
            and trial["packaged"]["original"] == digest(project / "packaged/signoff.json")
            and trial["geometric"] == trial["candidate"],
            "unverified randomization or hash-seed repeat")
    return trial


def _hash(project, entries, root):
    for i in range(1, 5):
        dest = root / f"hash-{i:02}"
        try:
            chip_identity.run([ROOT / name for name in entries], project, dest,
                              seed=None, hash_seed=87211)
        except ValueError as exc:
            if str(exc) != "contaminated cold trial" or clean_record(io.read(dest / "host.json")):
                raise
            _log("INVALID host", dest.name)
            continue
        return
    raise ValueError("no clean second hash-seed compile")


def _boards(root, project):
    record = io.read(root / "java/releases.json")
    selected = {}
    for key in ("bare", "packaged"):
        accepted = record[key][-1]
        filename = safe(root / "java", accepted["name"]) / "result.json"
        actual = io.read(filename)
        source = project if key == "bare" else project / "packaged"
        board = selected[key] = safe(root / "java", "board-" + accepted["name"])
        require(actual["status"] == accepted["status"] == "CLOSED"
                and actual["clean"] and actual["board"]["loads"] == 2
                and digest(filename) == accepted["digest"]
                and actual["board"]["signoff_sha256"] == digest(board / "signoff.json")
                == digest(source / "signoff.json")
                and actual["board"]["closure_sha256"] == digest(board / "closure.json")
                and actual["board"]["socket_bits"] == 1809 and actual["board"]["skew_gt"] == 0,
                "incomplete double release")
    return selected


def _blind(root, boards):
    for key, board in boards.items():
        destination = root / ("blind-" + key)
        if destination.exists():
            require(not destination.is_symlink() and (destination / "result.json").is_file()
                    and not (destination / "failed.json").exists(),
                    "an unfinished blind attempt requires separate failure evidence")
            result = chip_blind.run(destination, replay=True)
        else:
            result = chip_blind.run(destination, project=board, image=ROOT / FIRMWARE, attempts=5)
        require(result["status"] == "PASS" and result["edges"] == 40
                and result["input_sha256"] == digest(ROOT / FIRMWARE)
                and result["signoff_sha256"] == digest(board / "signoff.json"),
                "wrong program or incomplete blind trial")
        _log("BLIND", key, result["selected"], result["edges"])


def _header(index, root, reference):
    return dict(format="minechip/hybrid-whole-1", design=chip_cold.describe(index), base=io.BASE,
                firmware=FIRMWARE, sha256=digest(ROOT / FIRMWARE), hash_seeds=[1729, 87211],
                reference=digest(reference / "closure.json"), stages=list(STAGES),
                relative=root.name, orders=list(chip_lab.ORDERS))


def run(workspace, root, reference, *, start="compile", stop="join"):
    workspace, root, reference = (Path(p).resolve() for p in (workspace, root, reference))
    index, = (i for i, (family, _) in enumerate(cases()) if family == ROLE)
    require(root != workspace and root.is_relative_to(workspace) and
            STAGES.index(start) <= STAGES.index(stop), "wrong experiment root or order")
    contract = _header(index, root, reference)
    if start == "compile":
        root.mkdir(parents=True, exist_ok=False)
        (root / "steps").mkdir()
    io.freeze(root / "contract.json", contract, start != "compile")
    project = None
    boards = None
    for step in STAGES:
        old = STAGES.index(step) < STAGES.index(start)
        previous = root / "steps" / f"{step}-complete.json"
        failure = root / "steps" / f"{step}-failed.json"
        if not old:
            _log("START", step)
            require(not previous.exists() and not failure.exists(), "already attempted step")
        try:
            if step == "compile":
                if not old:
                    chip_cold.compile_case(root / "compile", index, hash_seed=1729, attempts=4)
                project = _compiled(root)
                receipt = root / "compile/compile.json"
            elif step in ("rename", "hash"):
                if not old:
                    entries = contract["design"]["entry"]
                    if step == "rename":
                        family_campaign.rename(root, project, entries, attempts=4)
                    else:
                        _hash(project, entries, root)
                report = _identity(root, project, step)
                receipt = sorted(root.glob(step + "-*/identity.json"))[-1]
                _log("IDENTICAL", step, report["mapping_size"], report["geometric"]["blocks"])
            elif step == "release":
                if not old:
                    chip_cold.release_case(project, root / "java", attempts=5)
                boards = _boards(root, project)
                receipt = root / "java/releases.json"
            elif step == "blind":
                if not old:
                    _blind(root, boards)
                files = [root / f"blind-{key}/result.json" for key in boards]
                entries = [io.read(path) for path in files]
                require(all(r["status"] == "PASS" and r["input_sha256"] == contract["sha256"]
                            and r["edges"] == 40 and r["signoff_sha256"] == digest(p / "signoff.json")
                            for r, p in zip(entries, boards.values(), strict=True)), "missing blind trial")
                receipt = root / "blind.json"
                io.freeze(receipt, [digest(p) for p in files], old)
            elif step in ("reference", "packaging", "finished"):
                if not old:
                    result = chip_lab.run(root / step,
                                          a=boards["bare"] if step == "packaging" else reference,
                                          b=boards["bare" if step == "reference" else "packaged"],
                                          packaging=step == "packaging", attempts=12)
                    _log("CROSSOVER", step, result["status"], result["gates"], result["metrics"])
                receipt = root / step / "result.json"
            elif step == "plates":
                if not old:
                    chip_views.render(root / "views", [reference, boards["bare"], boards["packaged"]])
                    pad_guide.make(root / "guide", boards["packaged"])
                receipt = root / "plates.json"
                io.freeze(receipt, [digest(root / name) for name in
                                    ("views/views.json", "guide/contacts.json")], old)
            else:
                gather = trial_index.Index(workspace)
                report = gather.campaign(root.relative_to(workspace).as_posix(), "full")
                _log("ASSESSMENT", report)
                receipt = root / "trials.json"
                spec = gather.export()
                spec["supplements"].extend(
                    gather.name(root / p) for p in ("contract.json", "plates.json", "blind.json", "steps"))
                io.freeze(receipt, spec, old)
            io.freeze(previous, dict(stage=step, receipt=receipt.relative_to(root).as_posix(),
                                     sha256=digest(receipt), target=digest(root / "contract.json")), old)
        except (Exception, SystemExit) as exc:
            if not old:
                io.freeze(failure, dict(stage=step, kind=type(exc).__name__,
                          reason=io.public(exc), contract=digest(root / "contract.json")), False)
                traceback.print_exc()
            raise
        if not old:
            _log("COMPLETE", step)
        if step == stop:
            return


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--start", choices=STAGES, default=STAGES[0])
    parser.add_argument("--stop", choices=STAGES, default=STAGES[-1])
    run(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
