"""Reproduce the blocked single-face escape and the independent split-bank screen.

The old run never acquired a package signoff. The new board generated here
is diagnostic only, even when its material agrees with a later public build.
"""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from rededa.pnr import io_package
from tools.weave3_micro.meter import digest, require
from . import chip_cold, lab_io as io, pad_alternatives_check
from .chip_lab_board import safe


def obstruction(bare):
    r = io_package.Routing(bare, io_package._Access(io_package._mask(bare)))
    try:
        r.run()
    except ValueError as error:
        require(str(error).startswith("no output escape from "), "different physical refusal")
        done = [row for row in r.routes if row["kind"] == "output"]
        opened = len(bare["outputs"])
        require(0 < len(done) < opened, "no blocked output suffix")
        return dict(reason=str(error), prefix=len(done), pending=opened - len(done),
                    accepted=io.sha(r.routes), removed=len(r.removed), changed=len(r.changed))
    raise ValueError("expected a failed single-face escape")


def _source(root):
    contract = io.read(root / "contract.json")
    failure = io.read(root / "steps/compile-failed.json")
    selection = io.read(root / "compile/selection.json")
    require(contract["base"] == io.BASE and failure["stage"] == "compile"
            and failure["kind"] == "CalledProcessError"
            and failure["contract"] == digest(root / "contract.json")
            and contract["design"] == selection["design"]
            and contract["hash_seeds"][0] == selection["hash_seed"]
            and not (root / "compile/compile.json").exists()
            and not (root / "steps/compile.json").exists(), "not a rejected compile")
    run, = sorted((root / "compile").glob("candidate-*"))
    require(run.name == "candidate-001" and io.read(run / "host.json")["valid"] is False,
            "unexpected or admitted host run")
    die = run / "die"
    require(not (die / "packaged/signoff.json").exists(), "package was already signed")
    sign = io.read(die / "signoff.json")
    for filename, expected in sign["bindings"].items():
        require(digest(safe(die, filename)) == expected, "altered bare project")
    return die, dict(contract=failure["contract"], failure=digest(root / "steps/compile-failed.json"),
                     selection=digest(root / "compile/selection.json"), host=digest(run / "host.json"))


def run(folder, source, *, replay=False):
    die, original = _source(Path(source))
    claim = chip_cold.project_summary(die)
    bare = io.read(die / "layout.json")
    problem = obstruction(bare)
    print("REJECT", problem["reason"], flush=True)
    package = io_package.package(bare, phase=True)
    detail = pad_alternatives_check.inspect(bare, package)
    contacts = package["pads"]
    require(detail["status"] == "PHYSICAL_PASS" and len(contacts) == claim["pins"],
            "incomplete physical repair")
    routes = [row for row in package["io_package"]["routes"] if row["kind"] == "output"]
    normal = routes[0]["facing"]
    groups = Counter(p["facing"] for p in routes)
    i = problem["prefix"]
    require(len(groups) == 2 and groups[normal] == i
            and all(row["facing"] == normal for row in routes[:i]), "different split")
    raw = json.dumps(package, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
    result = dict(format="minechip/rejected-outlet-1", status="REJECT", scored=False,
                  package_signed=False, prior=original, original=claim, single_face=problem,
                  repair=dict(sha256=sha256(raw).hexdigest(), groups=groups, checks=detail))
    print("GEOMETRY", dict(groups), result["repair"]["sha256"], flush=True)
    return io.freeze(Path(folder) / "result.json", result, replay)
