"""Reproduce a CLOSED world's rejected pad guide from its original coordinates."""

from __future__ import annotations

from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import lab_io as io, pad_guide
from .chip_lab_board import safe

FORMAT = "minechip/interior-pad-refusal-1"


def inspect(core, die, pins, plane):
    names, points, bad = set(), set(), []
    for pin in pins:
        key = pin["kind"], pin["name"]
        p = tuple(pin["contact"])
        require(len(p) == 3 and all(type(x) is int for x in p) and p[1] == plane
                and key not in names and p not in points
                and all(a <= x <= b for a, x, b in zip(die["low"], p, die["high"], strict=True)),
                "not an isolated Core-boundary violation")
        names.add(key)
        points.add(p)
        if all(a <= x <= b for a, x, b in zip(core["low"], p, core["high"], strict=True)):
            bad.append(dict(kind=key[0], name=key[1], contact=list(p), facing=pin["facing"]))
    return bad


def run(folder, source, *, replay=False):
    folder, source = Path(folder), Path(source)
    failure = io.read(source / "steps/plates-failed.json")
    guide = source / "guide"
    sign = io.read(guide / "signoff.json")
    package = sign["io_package"]
    pins = io.read(guide / "pin-map.json")["pins"]
    bad = inspect(sign["core"], sign["die"], pins, package["audit"]["pad_y"])
    row = io.read(source / "java/releases.json")["packaged"][-1]
    trial = safe(source / "java", row["name"])
    publication = io.read(trial / "result.json")
    views = io.read(source / "views/views.json")
    require(failure["kind"] == "ValueError" and failure["stage"] == "plates"
            and failure["contract"] == digest(source / "contract.json")
            and row["status"] == publication["status"] == "CLOSED" and publication["clean"]
            and row["digest"] == digest(trial / "result.json")
            and views["boards"][2]["signoff_sha256"] == publication["board"]["signoff_sha256"]
            == digest(guide / "signoff.json")
            and all(digest(guide / f) == digest(trial / "board" / f) for f in pad_guide.FILES)
            and not (guide / "contacts.json").exists() and not (guide / "index.html").exists()
            and bad and len(bad) < len(pins), "wrong rejection or changed product")
    try:
        pad_guide.read(guide)
    except ValueError as exc:
        require(str(exc) == failure["reason"] == "duplicated, interior or unbound pad",
                "different reason for rejecting the pin map")
    else:
        raise ValueError("unacceptable interior terminals escaped review")
    result = dict(format=FORMAT, status="REJECT", hardware=publication["status"], scored=False,
                  signoff=publication["board"]["signoff_sha256"], release=row["digest"],
                  core=sign["core"], die=sign["die"], pins=len(pins), invalid=bad,
                  failed_step=digest(source / "steps/plates-failed.json"), base=io.BASE)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    return io.freeze(folder / "result.json", result, replay)
