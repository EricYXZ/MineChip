"""Source navigation for physical endpoints. No place-and-route tags enter a proof."""

from __future__ import annotations

from collections import deque
from pathlib import Path
import re

from ..export import dump


def write(out, g, physical, chip, files):
    sites = getattr(g, "source_sites", {})
    if not sites:
        return
    roots = {Path(f).resolve(): Path(f).name for f in files}
    graph = physical.graph
    sources = []
    points = {}
    todo = deque()
    labels = {}

    def site(name):
        if name in labels:
            return labels[name]
        location = re.fullmatch(r"(.+):([0-9]+):([0-9]+)", sites.get(name, ""))
        if not location or (path := Path(location[1])) not in roots:
            return None
        labels[name] = index = len(sources)
        sources.append(
            dict(signal=name, file=roots[path], line=int(location[2]), column=int(location[3]))
        )
        return index

    for role in ("inputs", "outputs"):
        for name, p in getattr(chip, role).items():
            if (index := site(name)) is not None:
                points[tuple(p)] = index
    # Each device is associated with the closest downstream observed signal,
    # not falsely labelled as the RTL net itself. Prefer explicit Q/port sites.
    for role in ("state", "inputs", "outputs", "next"):
        for name, node in graph[role].items():
            if (index := site(name)) is not None:
                todo.append((abs(node), index))
    visited = set()
    while todo and len(points) < 200_000:
        node, index = todo.popleft()
        if node in visited:
            continue
        visited.add(node)
        if (p := graph["positions"].get(node)) is not None:
            points.setdefault(tuple(p), index)
        for driver in graph["nodes"][node][1]:
            todo.append((abs(driver), index))
    if sources:
        dump(
            out / "source-map.json",
            dict(
                format="minechip/rtl-locations-1",
                sources=sources,
                points=[[*p, i] for p, i in points.items()],
                truncated=bool(todo),
            ),
        )


def failed_layout(out, top, chip):
    """A counterexample still has real hardware. It is never a release layout."""
    dump(
        out / "debug-layout.json",
        dict(
            top=top,
            format="minechip/failed-layout-1",
            clock=chip.clock,
            inputs=chip.inputs,
            outputs=chip.outputs,
            low=chip.low,
            high=chip.high,
            size=chip.size,
            blocks=[[*q, b, chip.tags[q], chip.classes[q]] for q, b in chip.blocks.items()],
        ),
    )
