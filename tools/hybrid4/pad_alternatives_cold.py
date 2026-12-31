"""Bind a static pad study to an accepted public cold-build receipt.

Use a retained physical screen when the complete bare *and* packaged images
are byte-equivalent. A new geometry can be promoted to an independent static
project here. This entry point never starts a game or writes into a source.
"""

from __future__ import annotations

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

from rededa.pnr import io_package
from rededa.synth import package_flow
from rededa.verify import closure
from tools.quiet_host import clean_record
from tools.weave3_micro.meter import require

from . import lab_io as io, pad_alternatives as alt, pad_alternatives_check as check


def accepted(folder):
    root = Path(folder).resolve()
    receipt = io.read(root / "compile.json")
    key = receipt.get("accepted")
    require(receipt.get("format") == "minechip/public-receipt-1"
            and isinstance(key, str) and re.fullmatch(r"candidate-[0-9]+", key)
            and receipt["selection"] == closure.digest(root / "selection.json"),
            "unbound or unaccepted public build")
    die = root / key / "die"
    require(die.resolve().is_relative_to(root), "redirected cold layout")
    number = int(key.partition("-")[2])
    require(number == len(receipt["hosts"]) > 0 and key == f"candidate-{number:03d}",
            "incorrect accepted sequence")
    for i, digest in enumerate(receipt["hosts"], 1):
        host = root / f"candidate-{i:03d}" / "host.json"
        require(closure.digest(host) == digest and bool(clean_record(io.read(host))) == (i == number),
                "missing, changed or out-of-order host evidence")
    for name, directory in (("bare", die), ("packaged", die / "packaged")):
        member = receipt[name]
        signed = io.read(directory / "signoff.json")
        require(member["signoff"] == closure.digest(directory / "signoff.json")
                and signed["bindings"]["layout.json"] == member["layout"]
                == closure.digest(directory / "layout.json")
                and signed["physical_graph_sha256"] == member["physical"]
                and signed["blocks"] == member["blocks"], "changed cold evidence")
    package_flow._parent(die)
    package = io.read(die / "packaged/io-package.json")
    require(package["parent_signoff_sha256"] == receipt["bare"]["signoff"]
            and package["parent_layout_sha256"] == receipt["bare"]["layout"],
            "unbound cold package")
    return die, receipt


def _load(path):
    report = io.read(path / "audit.json")
    require(report["status"] == "PHYSICAL_PASS", "failed physical study")
    data = gzip.decompress((path / "layout.json.gz").read_bytes())
    require(sha256(data).hexdigest() == report["artifact"], "changed screening material")
    board = json.loads(data)
    require(io_package._hash(board) == report["audit"]["packaged_sha256"],
            "unbound package correspondence")
    return board, report


def _safe(ref, candidate):
    original = {(p["kind"], p["name"]): p["delta_rt"] for p in ref["audit"]["paths"]}
    current = {(p["kind"], p["name"]): p["delta_rt"] for p in candidate["audit"]["paths"]}
    require(original.keys() == current.keys(), "different external endpoint sets")
    diff = check.compare(ref, candidate)
    diff["earlier"] = sum(current[k] < v for k, v in original.items())
    diff["later"] = sum(current[k] > v for k, v in original.items())
    if diff["later"]:
        diff["status"] = "TRADEOFF"
    elif diff["status"] == "STATIC_REDUCTION":
        delta = diff["delta"]
        if delta["blocks"] == delta["frame"] and not any(
            value for key, value in delta.items() if key not in ("blocks", "frame")
        ):
            diff["status"] = "FRAME_ONLY"
    return diff


def run(folder, dest, *, screen=None, previous=None, profile="guarded-open",
        project=False, replay=False):
    """A retained proof is reusable only with an exact accepted material binding."""
    root, dest = Path(folder).resolve(), Path(dest).resolve()
    require(not root.is_relative_to(dest) and not dest.is_relative_to(root),
            "overlapping public and experimental projects")
    require(bool(screen) != bool(previous), "provide one archived study or previous project")
    die, receipt = accepted(root)
    if not replay:
        dest.mkdir(parents=True, exist_ok=False)
    bare = io.read(die / "layout.json")
    packaged = io.read(die / "packaged/layout.json")
    require(io_package.restore(packaged) == bare, "unmatched cold package")
    record = dict(
        format="minechip/pad-transfer-1", accepted=receipt["accepted"],
        receipt=closure.digest(root / "compile.json"), bare=receipt["bare"]["layout"],
        packaged=receipt["packaged"]["layout"], profile=profile, java="NOT_RUN",
    )
    if previous:
        prior = Path(previous)
        require(closure.digest(prior / "layout.json") == record["packaged"]
                and closure.digest(prior / "bare/layout.json") == record["bare"]
                and io.read(prior / "signoff.json")["bindings"]["layout.json"] == record["packaged"],
                "previous signed assembly is physically different")
        record["previous"] = closure.digest(prior / "signoff.json")
        record["status"] = "SAME_SIGNED_LAYOUT"
        io.freeze(dest / "result.json", record, replay)
        return record

    base = Path(screen)
    settings = io.read(base / "settings.json")
    require(settings["layout"] == record["bare"]
            and settings["bare_sha256"] == io_package._hash(bare), "changed source placement")
    prior, reference = _load(base / "reference")
    require(prior == packaged, "old reference differs from the cold package")
    record["screen"] = closure.digest(base / "settings.json")
    record["reference"] = closure.digest(base / "reference/audit.json")
    archive = {reference["audit"]["packaged_sha256"]: ("reference", reference)}
    choices = {}
    for name in settings["profiles"]:
        item = io.read(base / name / "audit.json")
        if item["status"] == "PHYSICAL_PASS":
            _, checked = _load(base / name)
            archive[checked["audit"]["packaged_sha256"]] = name, checked
            choices[name] = _safe(reference, checked)
    record["retained"] = choices
    params = dict(check.PROFILES[profile], budget=4096)
    with alt.policy(**params) as events:
        board = io_package.package(bare)
    io.freeze(dest / "offers.json", events, replay)
    board_hash = io_package._hash(board)
    if board_hash in archive:
        name, candidate = archive[board_hash]
        old, _ = _load(base / name)
        require(board == old, "hash key did not match the complete archived layout")
        record["reuse"] = name
    else:
        record["artifact"] = check._archive(dest / "layout.json.gz", board, replay)
        candidate = check.inspect(bare, board)
        io.freeze(dest / "audit.json", candidate, replay)
    original_tickets = check._installation(bare)
    new_tickets = check._installation(board)
    require(new_tickets <= original_tickets, "added installation chunks")
    record.update(
        result=_safe(reference, candidate), geometry=candidate["geometry"],
        original_tickets=len(original_tickets), final_tickets=len(new_tickets),
        status="STATIC_ONLY",
    )
    if project and record["result"]["status"] == "STATIC_REDUCTION":
        out = dest / "project"
        if replay:
            contract = package_flow.verify(out)
        else:
            with alt.policy(**params):
                package_flow.build(die, out)
            contract = io.read(out / "signoff.json")
        require(io.read(out / "layout.json") == board and contract["formal"]["status"] == "PROVED",
                "project differs from the independently screened proposal")
        record.update(status="LAYOUT_PROVED", signoff=closure.digest(out / "signoff.json"),
                      graph=contract["physical_graph_sha256"])
    require(accepted(root)[1] == receipt, "cold evidence changed during experiment")
    io.freeze(dest / "result.json", record, replay)
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--screen", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--profile", choices=tuple(check.PROFILES), default="guarded-open")
    parser.add_argument("--project", action="store_true")
    parser.add_argument("--replay", action="store_true")
    print(json.dumps(run(**vars(parser.parse_args())), sort_keys=True, indent=2))
