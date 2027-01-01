"""Reproduce a failed service bay and compare the two complete switch routes.

No launch is inferred from a cabinet geometry. The reference screen and
both rejected and successful mechanical offers use the old unphased path.
The replacement is generated independently from the same signed bare input.
"""

from __future__ import annotations

import gc
from pathlib import Path

from rededa.pnr import io_package
from rededa.synth import package_flow
from tools.weave3_micro.meter import digest, require

from . import lab_io as io, pad_alternatives_check as screen

FORMAT = "minechip/paired-wall-review-1"


def _sections(board):
    frame = set(map(tuple, board["io_package"]["frame"]))

    def key(p):
        return tuple(v // 16 for v in p[:3])

    active = {key(t) for t in board["blocks"] if tuple(t[:3]) not in frame}
    return len(active), len({key(p) for p in frame} - active)


def _compare(bare, board, former, sample):
    meta = board["io_package"]
    active, unused = _sections(board)
    metrics = dict(geometry=meta["finished"], aperture=meta["service_window"],
                   active_sections=active, frame_only_sections=unused,
                   frame=len(meta["frame"]), layout=io_package._hash(board))
    io.freeze(sample / "metrics.json", metrics, True)
    current = screen.inspect(bare, board)
    io.freeze(sample / "audit.json", current, True)
    delta = screen.compare(former, current)
    delays = {(r["kind"], r["name"]): r["delta_rt"] for r in former["audit"]["paths"]}
    paths = current["audit"]["paths"]
    require(len(paths) == len(delays) == len({(p["kind"], p["name"]) for p in paths}),
            "missing or duplicated terminal")
    shifts = [p["delta_rt"] - delays[p["kind"], p["name"]] for p in paths]
    io.freeze(sample / "delta.json", dict(delta=delta, delta_rt=shifts), True)
    require(delta["status"] == "STATIC_REDUCTION" and delta["delta"]["active"] < 0
            and delta["delta"]["crossings"] <= 0 and delta["delta"]["blocks"] < delta["delta"]["frame"]
            and not unused and max(shifts) <= 0, "a frame or unobserved port hides an inferior route")
    return dict(metrics=metrics, delta=delta["delta"], earlier=sum(d < 0 for d in shifts),
                unchanged=shifts.count(0), contacts=len(shifts), audit=io.sha(current))


def run(source, offers, sample, folder, *, replay=False):
    """Read only committed receipts, replay the controls and audit actual signed devices."""
    source, offers, sample, folder = map(Path, (source, offers, sample, folder))
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    original = source / "bare"
    before = package_flow._parent(original)
    old = screen.run(original, offers, profiles=("lever", "lever-open"), replay=True)
    require(old["choices"]["lever"]["status"] == "STATIC_REDUCTION"
            and old["choices"]["lever-open"]["status"] == "REJECT"
            and "service aperture differs" in io.read(offers / "lever-open/audit.json")["reason"],
            "lost original aperture fault")
    gc.collect()
    bare = io.read(original / "layout.json")
    former = io.read(offers / "reference/audit.json")
    earlier = io_package.package(bare)
    sections, new_sections = _sections(earlier)
    del earlier
    gc.collect()
    candidate = io_package.package(bare, phase=True)
    signature = io.read(source / "signoff.json")
    sealing = io.read(source / "closure.json")
    package = io.read(source / "io-package.json")
    for sub in ("layout.json", "io-package.json", "firmware/socket/binding.json",
                "firmware/strength/summary.json"):
        require(signature["bindings"][sub] == digest(source / sub), "changed prototype file " + sub)
    require(before["bindings"]["layout.json"] == package["parent_layout_sha256"]
            and digest(original / "signoff.json") == package["parent_signoff_sha256"]
            and sealing["status"] == "LAYOUT_PROVED" and signature["formal"]["status"] == "PROVED"
            and digest(source / "signoff.json") == sealing["signoff_sha256"]
            and candidate == io.read(source / "layout.json"), "not the independently signed prototype")
    amended = _compare(bare, candidate, former, sample)
    socket = io.read(source / "firmware/socket/binding.json")
    strength = io.read(source / "firmware/strength/summary.json")
    require(socket["status"] == strength["status"] == "PROVED"
            and strength["masks"] > 0 and socket["free_instruction_bits"] > 0,
            "contact, mask or open instruction certificate missing")
    result = dict(format=FORMAT, status="SCREENED", verdict="DEFER", scored=False, java=False,
                  signoff=sealing["signoff_sha256"], parent=package["parent_signoff_sha256"],
                  former_sections=sections, former_frame_only=new_sections, revised=amended,
                  terminal_failures=["lever-open"], closed=signature["formal"]["checked_bits"],
                  strength=strength["checked_bits"], socket=socket["checked_bits"])
    return io.freeze(folder / "result.json", result, replay)
