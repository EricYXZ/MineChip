"""Self-contained physical checks for alternative exit selection.

Four isolated west/east/south-facing readout opportunities share a northern
input row. The signed-state check uses the ordinary extractor and controller
recovery, without evaluating gate labels or trusting the proposed routes.
"""

from __future__ import annotations

from copy import deepcopy
from itertools import product
import json

from rededa.pnr import io_package
from rededa.pnr.clocktree import SOUTH, pad
from rededa.pnr.die import Geometry
from rededa.verify import hybrid_package, lvs, padcheck
from tools.weave3_micro.meter import require

from . import pad_alternatives as alt
from .pad_alternatives_check import compare, inspect


def board():
    physical = Geometry()
    for i, (x, z) in enumerate(((3, 11), (11, 24), (20, 30), (28, 19))):
        name, output = f"d{i}", f"q{i}"
        p = physical.inputs[name] = x, 64, 0
        seat, root = (x, 64, 1), (x, 64, z)
        physical.put(p, "lever[face=wall,facing=north]")
        physical.solid(seat, "input")
        pad(physical, name, "input", p, seat, "north")
        physical.solid(root, "input")
        physical.route(seat, root)
        socket = physical.up(root, 8)
        endpoint = physical.outputs[output] = x, 72, z + 1
        physical.diode(endpoint, SOUTH)
        pad(physical, output, "output", endpoint, socket, "south")
        physical.pads[-1]["source"] = "logic"
    for place in ((0, 63, 0), (31, 74, 31)):
        physical.put(place, "gray_stained_glass")
    return json.loads(json.dumps(dict(physical.layout("fixture"), distributed_io=True)))


def selfcheck():
    bare = board()
    immutable = deepcopy(bare)
    reference = io_package.package(bare)
    existing = inspect(bare, reference)
    result, events = alt.package(bare)
    quality = inspect(bare, result)
    require(bare == immutable == io_package.restore(result), "irreversible terminal choice")
    require(quality["output_delta_rt"] < existing["output_delta_rt"], "no shorter escape")
    require(quality["kept"] and len(quality["output_faces"]) > 1, "lost a usable external tap")
    require(any(row["kind"] == "outputs" for row in events), "missing selection evidence")
    raw, wrapped = lvs.extract(bare), lvs.extract(result)
    padcheck.verify(bare, raw)
    padcheck.verify(result, wrapped)
    for vector in product((0, 1), repeat=len(bare["inputs"])):
        drive = dict(zip(bare["inputs"], vector, strict=True))
        require(raw.values(drive) == wrapped.values(drive), "changed truth table")
    renamed = deepcopy(bare)
    names = {row["name"]: f"k{117 - i}" for i, row in enumerate(renamed["pads"])}
    for row in renamed["pads"]:
        row["name"] = names[row["name"]]
    renamed["pads"].reverse()
    for table in ("inputs", "outputs"):
        renamed[table] = {names[k]: v for k, v in reversed(renamed[table].items())}
    second, _ = alt.package(renamed)
    renamed_quality = inspect(renamed, second)
    require(renamed_quality["geometry"] == quality["geometry"], "name-dependent outlet")
    invalid = deepcopy(result)
    path = next(row for row in invalid["io_package"]["routes"] if row["mode"] == "route")
    path["delta_rt"] += 1
    try:
        hybrid_package.audit(bare, invalid)
    except ValueError:
        pass
    else:
        raise AssertionError("false relay length accepted")
    return dict(before=existing["output_delta_rt"], after=quality["output_delta_rt"],
                terminal_faces=quality["output_faces"], retained=quality["kept"],
                truth_vectors=2 ** len(bare["inputs"]), renamed=True, audit=compare(existing, quality))


if __name__ == "__main__":
    print(json.dumps(selfcheck(), sort_keys=True, indent=2))
