"""One-file, read-only orthographic inspector for macro and chip abstracts.

The embedded viewer does not read other files. Routes, positions and layer
limits come entirely from the build. A missing block layout stays abstract.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import sys
from array import array
from collections import Counter
from pathlib import Path

from minechip.paths import WEB
LIMIT = (1 << 31) - 1


def _point(p):
    if (
        not isinstance(p, (tuple, list))
        or len(p) != 3
        or any(type(x) is not int or abs(x) > LIMIT for x in p)
    ):
        raise ValueError(f"expected three signed integer coordinates, got {p!r}")
    return list(p)


def _box(value):
    lo, hi = _point(value["low"]), _point(value["high"])
    if any(b < a for a, b in zip(lo, hi, strict=True)):
        raise ValueError("inverted macro bounds")
    size = [b - a + 1 for a, b in zip(lo, hi, strict=True)]
    return {"low": lo, "high": hi, "size": size}


def _packed(values):
    if values.itemsize != 4:
        raise RuntimeError("macro viewer requires 32-bit integers")
    if sys.byteorder != "little":
        values.byteswap()
    return base64.b64encode(values).decode("ascii")


def _bounds(points):
    lo = [LIMIT] * 3
    hi = [-LIMIT] * 3
    for p in points:
        for i, x in enumerate(p):
            lo[i] = min(lo[i], x)
            hi[i] = max(hi[i], x)
    return _box({"low": lo, "high": hi})


def _physical(layout):
    raw = layout.get("blocks", [])
    if not raw:
        return None, ""
    cells = array("i")
    states, roles, tags = {}, {}, {}
    counts = Counter()
    for block in raw:
        if len(block) < 4:
            raise ValueError("layout block must contain coordinates and material")
        pos = _point(block[:3])
        state = str(block[3]).removeprefix("minecraft:")
        tag = str(block[4]) if len(block) > 4 else ""
        role = str(block[5]) if len(block) > 5 else "other"
        cells.extend(
            (
                *pos,
                states.setdefault(state, len(states)),
                roles.setdefault(role, len(roles)),
                tags.setdefault(tag, len(tags)),
            )
        )
        counts[state.split("[", 1)[0]] += 1
    info = _bounds(b[:3] for b in raw)
    info.update(
        count=len(raw),
        states=list(states),
        tags=list(tags),
        roles=list(roles),
        materials=counts,
    )
    return info, _packed(cells)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def payload(out: Path):
    """Normalize the declared boxes and index physical contacts in world XYZ."""
    out = Path(out)
    src = out / "floorplan.json"
    if not src.is_file():
        src = out / "abstract.json"
    if not src.is_file():
        raise FileNotFoundError(f"no floorplan.json or abstract.json in {out}")
    raw = _read(src)
    data = _box(raw)
    if "size" in raw and list(raw["size"]) != data["size"]:
        raise ValueError("declared size disagrees with inclusive low/high bounds")
    for key in (
        "name",
        "kind",
        "format",
        "depth",
        "width",
        "address_bits",
        "timing",
        "placement",
        "behavior",
    ):
        if key in raw:
            data[key] = raw[key]
    data.setdefault("name", out.name)
    data.setdefault("kind", "chip" if src.name == "floorplan.json" else "macro")
    data["source"] = src.name
    data["core"] = _box(raw["core"]) if raw.get("core") else None
    data["die"] = _box(raw["die"]) if raw.get("die") else None
    objects = []
    pins = []
    lookup = {}
    obstacles = []
    extents = [data["low"], data["high"]]
    for key in ("core", "die"):
        if data[key]:
            extents.extend((data[key]["low"], data[key]["high"]))

    def add(obj, owner=-1):
        name = objects[owner]["name"] if owner >= 0 else ""
        declared = {}
        for field in ("input_nets", "output_nets"):
            if isinstance(obj.get(field), dict):
                declared.update(obj[field])
        for port in obj.get("pins", []):
            pin_name = str(port["name"])
            qualified = f"{name}.{pin_name}" if name else pin_name
            point = _point(port["position"])
            aperture = (
                _point(port["socket"]) if port.get("socket") is not None else None
            )
            for p in (point, aperture):
                if p is not None:
                    ids = lookup.setdefault(tuple(p), [])
                    if not ids or ids[-1] != len(pins):
                        ids.append(len(pins))
                    extents.append(p)
            pins.append(
                {
                    "name": pin_name,
                    "full": qualified,
                    "owner": owner,
                    "direction": str(port.get("direction", "")),
                    "use": str(port.get("use", "")),
                    "position": point,
                    "socket": aperture,
                    "face": str(port.get("face", "")),
                    "declared": declared.get(pin_name),
                    "nets": [],
                }
            )
        for obstruction in obj.get("obstructions", []):
            envelope = _box(obstruction)
            envelope.update(owner=owner, kind=str(obstruction.get("kind", "")))
            obstacles.append(envelope)
            extents.extend((envelope["low"], envelope["high"]))

    add(raw)
    for v in raw.get("instances", []):
        box = _box(v)
        box.update(
            name=str(v["name"]),
            master=str(v.get("master", "")),
            kind=str(v.get("kind", "logic")),
        )
        for key in ("orient", "depth", "width"):
            if key in v:
                box[key] = v[key]
        extents.extend((box["low"], box["high"]))
        box["pinStart"] = len(pins)
        objects.append(box)
        add(v, len(objects) - 1)
        box["pinCount"] = len(pins) - box["pinStart"]

    # Some generators place the obstruction on the chip, even for a hard
    # macro. Associate only an unambiguous exact box, never a 2D overlap.
    boxes = {}
    for i, box in enumerate(objects):
        key = (*box["low"], *box["high"])
        boxes[key] = i if key not in boxes else -1
    for item in obstacles:
        if item["owner"] == -1:
            item["owner"] = boxes.get((*item["low"], *item["high"]), -1)

    nets = []
    points = array("i")
    for net in raw.get("nets", []):
        paths = []
        connected = set()
        verts = length = vertical = 0
        lo = [LIMIT] * 3
        hi = [-LIMIT] * 3
        for path in net.get("paths", []):
            if not path:
                continue
            start = len(points) // 3
            prev = None
            prev_direction = None
            for xyz in path:
                p = _point(xyz)
                for i, x in enumerate(p):
                    lo[i] = min(lo[i], x)
                    hi[i] = max(hi[i], x)
                direction = None
                if prev is not None:
                    delta = [x - y for x, y in zip(p, prev, strict=True)]
                    length += sum(map(abs, delta))
                    vertical += abs(delta[1])
                    # Collapse straight monotone runs only. Preserve U-turns,
                    # repeated points, path breaks and non-orthogonal segments.
                    if delta.count(0) == 2:
                        direction = next(
                            (axis, value > 0)
                            for axis, value in enumerate(delta)
                            if value
                        )
                if direction is not None and direction == prev_direction:
                    points[-3:] = array("i", p)
                else:
                    points.extend(p)
                prev_direction = direction
                verts += 1
                prev = p
            paths.append([start, len(points) // 3 - start])
            for p in (path[0], path[-1]):
                connected.update(lookup.get(tuple(p), ()))
        bounds = _box({"low": lo, "high": hi}) if verts else {}
        if verts:
            extents.extend((lo, hi))
        for owner in sorted(connected):
            pins[owner]["nets"].append(len(nets))
        nets.append(
            {
                "name": str(net["name"]),
                "paths": paths,
                "pins": sorted(connected),
                "vertices": verts,
                "length": length,
                "vertical": vertical,
                **bounds,
            }
        )

    layout = out / "layout.json"
    physical, cells = _physical(_read(layout)) if layout.is_file() else (None, "")
    if physical:
        extents.extend((physical["low"], physical["high"]))
        tags = {t: i for i, t in enumerate(physical["tags"]) if t}
        for net in nets:
            net["tag"] = tags.get(net["name"])
    for pin in pins:
        if pin["declared"] is not None:
            pin["aligned"] = {str(pin["declared"])} == {
                nets[i]["name"] for i in pin["nets"]
            }
    data.update(
        scene=_bounds(extents),
        physical=physical,
        pins=pins,
        instances=objects,
        obstructions=obstacles,
        nets=nets,
        vertices=sum(n["vertices"] for n in nets),
        draw_vertices=len(points) // 3,
    )
    return data, _packed(points), cells


def render(out: Path) -> Path:
    out = Path(out)
    meta, paths, cells = payload(out)
    serialized = json.dumps(
        meta, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    serialized = (
        serialized.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    from .skin import inline
    template = (WEB / "macro_view.html").read_text(encoding="utf8")
    title = html.escape(str(meta["name"])).replace("_", "&#95;")
    page = (
        inline(template)
        .replace("__TITLE__", title)
        .replace("__PATHS__", paths)
        .replace("__BLOCKS__", cells)
        .replace("__SCENE__", serialized)
    )
    target = out / "macro.html"
    target.write_text(page, encoding="utf8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    print(render(parser.parse_args().out))
