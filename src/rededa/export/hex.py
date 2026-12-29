"""A self-contained strength workbench, rendered from checked physical equations."""

from __future__ import annotations

import json

from minechip.paths import WEB, desktop_mode
from ..frontend.hex import stones
from ..verify.device_lab import read, rows


def render(out):
    if desktop_mode() or not (WEB / "hex.html").is_file():
        return
    layout = read(out, "layout.json")
    graph = read(out, "physical.json")
    report = read(out, "report.json")
    game = report["game"]
    closed = game["status"] == "PASS" and read(out, "closure.json")["status"] == "CLOSED"
    samples = rows(out / (game["runs"][-1] + ".csv")) if closed else read(out, "vectors.json")
    held = graph.get("held_at")
    readers = sorted(r["pos"] for r in graph["strength"] if r["op"] in ("compare", "subtract"))
    cuts = held if isinstance(held, dict) else ({"stored": held} if held else {})
    indices = {k: readers.index(v) for k, v in cuts.items()}
    trace = []
    previous = dict.fromkeys(cuts, 0)
    for rec in samples:
        levels = rec["cell_power_hex" if closed else "probes"]
        current = {k: int(levels[index], 16) for k, index in indices.items()}
        trace.append([rec["inputs" if closed else "drive"], rec["observed"], previous, current])
        previous = current
    data = dict(
        layout=layout,
        ops=graph["strength"],
        rows=trace,
        levels=[stones(i) for i in range(16)],
        metrics=dict(
            widths=report["inputs"],
            rtl=(out / "source/original.sv").is_file(),
            closed=closed,
            runs=len(game.get("runs", [])),
            blocks=report["blocks"],
            probes=report["probes"],
            delay=report["delay_rt"],
            period=report["period_gt"],
            activity=report["activity"],
            forecast=report["predicted"],
        ),
    )
    payload = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = (WEB / "hex.html").read_text(encoding="utf8")
    from ..skin import device

    (out / "index.html").write_text(
        device(html).replace("__MODEL__", payload), encoding="utf8", newline="\n"
    )
