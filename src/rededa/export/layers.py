"""Compact layer sheets. Every coordinate is taken from the final delivery snapshot."""

from __future__ import annotations

from array import array
import base64
from collections import defaultdict
import hashlib
import json
import sys

from minechip.paths import WEB


def data(record, blocks, entities):
    x0, y0, z0 = record["low"]
    palette = sorted(set(blocks.values()))
    states = {s: i for i, s in enumerate(palette)}
    layers = defaultdict(lambda: array("I"))
    for (x, y, z), value in blocks.items():
        layers[y - y0].extend((x - x0, z - z0, states[value]))
    sections = []
    for y, items in sorted(layers.items()):
        if sys.byteorder == "big":
            items.byteswap()
        sections.append(
            dict(y=y, count=len(items) // 3, data=base64.b64encode(items.tobytes()).decode("ascii"))
        )
    if sum(row["count"] for row in sections) != record["blocks"]:
        raise ValueError("missing blocks in construction drawing")
    ports = record["ports"]
    signals = {group: ports[group] for group in ("inputs", "outputs")}
    if "run" in ports:
        signals["control"] = {"RUN": ports["run"]}
    outputs = {
        f"{x - x0},{y - y0},{z - z0}": int(item["OutputSignal"])
        for (x, y, z), item in entities.items()
        if "OutputSignal" in item
    }
    origin = record["construction"]["origin"]
    identity = hashlib.sha256(
        json.dumps([record["files"]["nbt"]["sha256"], origin]).encode()
    ).hexdigest()
    return dict(
        top=record["top"],
        size=record["size"],
        total=record["blocks"],
        origin=origin,
        version=record["target"]["java"],
        id=identity,
        sections=sections,
        palette=palette,
        pins=signals,
        signals=outputs,
        materials=record["materials"]["ingredients"],
        mode=record["state"],
        load=record["construction"],
        rotation=record["rotation"],
    )


def render(path, record, blocks, entities):
    model = data(record, blocks, entities)
    payload = json.dumps(model, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    html = (WEB / "layers.html").read_text(encoding="utf-8")
    mark = (WEB / "minechip-mark.svg").read_text(encoding="utf-8")
    path.write_text(
        html.replace("__MC_MARK__", mark).replace("__LAYERS__", payload),
        encoding="utf-8",
        newline="\n",
    )
