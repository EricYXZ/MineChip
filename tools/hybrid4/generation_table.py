"""Read published history and bind the fifth column to the matched bare run.

The first four columns retain their historical batches. The new same-host
Weave 3 observation is shown separately. No historical rate is a denominator
for an experimental result.
"""

from __future__ import annotations

from hashlib import sha256
from math import prod
import re

from tools.weave3_micro.meter import require
from . import lab_io as io


def publication_paths():
    """Use exactly the repository paths of the CPU receipt publisher."""
    from .published_cpu import DEFAULT, REPORT, ROOT

    return REPORT.relative_to(ROOT).as_posix(), (DEFAULT / "summary.json").relative_to(ROOT).as_posix()


def _number(text):
    if text in ("—", "…"):
        return None
    require(re.fullmatch(r"(?:0|[1-9]\d{0,2}(?:,\d{3})*|[1-9]\d*)(?:\.\d+)?%?", text),
            "invalid historical number")
    value = float(text.rstrip("%").replace(",", ""))
    return value / 100 if text.endswith("%") else value


def _matrix(source):
    lines = source.decode("utf8").splitlines()
    first, = [n for n, line in enumerate(lines) if line.startswith("| 实物指标 |")]
    rows = []
    for line in lines[first:]:
        if not line.startswith("|"):
            break
        cells = [s.strip() for s in line.removeprefix("|").removesuffix("|").split("|")]
        require(len(cells) == 7, "unexpected generation table width")
        rows.append(cells)
    require(len(rows) == 12 and rows[0][1:6] == [
        "Gen 1 初代", "Gen 2 紧凑", "Gen 3 stacked", "Weave 3", "Weave 4 默认裸片"
    ], "wrong five-generation comparison")
    names = ("加载区块", "裸片方块", "外廓 X × Y × Z", "包围盒体积", "板钟周期 GT",
             "邻居调用 / 拍", "实机满载 Hz", "转发占比", "跨层均衡度", "离群率")
    require(tuple(r[0] for r in rows[2:]) == names, "ambiguous or incomplete hardware measures")
    return rows[0], rows[2:]


def _published(header, rows, i):
    size = [int(v) for v in rows[2][i].split(" × ")]
    names = ("chunks", "blocks", "size", "volume", "period_gt", "calls_per_cycle", "hz",
             "forwarding_fraction", "section_balance", "protrusion_ratio")
    result = {key: size if key == "size" else _number(row[i])
              for key, row in zip(names, rows, strict=True)}
    require(len(size) == 3 and min(size) > 0 and prod(size) == result["volume"]
            and all(result[k] and result[k].is_integer()
                    for k in ("period_gt", "chunks", "blocks", "volume"))
            and result["blocks"] <= result["volume"] and result["hz"] > 0
            and all(result[k] is None or 0 <= result[k] <= 1
                    for k in ("section_balance", "forwarding_fraction", "protrusion_ratio")),
            "inconsistent dimensions or units in published history")
    return dict(label=header[i], **result)


def read(source, board, *, final=False):
    """Cross-check rounded prose against raw evidence at the printed precision."""
    require(board["role"] == "full" and set(board["trials"]) >= {
        "reference", "finished", "packaging"
    }, "need all three independently measured crossovers")
    header, rows = _matrix(source)
    prior = [_published(header, rows, i) for i in range(1, 5)]
    reference = board["trials"]["reference"]["metrics"]
    a, b = reference["A"], reference["B"]
    require(all(prior[-1][k] == a[k] for k in ("chunks", "blocks", "volume", "period_gt"))
            and round(a["calls_per_cycle"]) == prior[-1]["calls_per_cycle"],
            "wrong Weave 3 reference")
    chip = board["devices"]["bare"]
    shape = board["geometry"]["bare"]
    actual = [b["chunks"], b["blocks"], chip["size"], b["volume"], b["period_gt"],
              b["calls_per_cycle"], b["hz"], chip["forwarding_fraction"],
              shape["section_balance"], shape["protrusion_ratio"]]
    if final:
        require(all(row[5] not in ("—", "…") for row in rows),
                "unreported result in the bare CPU column")
        values = _published(header, rows, 5)
        require(values["size"] == chip["size"], "wrong bare dimensions in comparison")
        for i, (row, value) in enumerate(zip(rows, actual, strict=True)):
            if i == 2:
                continue
            number = row[5]
            percent = i in (7, 8, 9)
            places = len(number.rstrip("%").partition(".")[2])
            require(number.endswith("%") == percent and places >= (4 if i == 6 else 0)
                    and abs(_number(number) - value) <= 0.5 * 10**(-places - 2*percent) + 1e-12,
                    f"report differs from raw bare observation for {row[0]}")
    return dict(previous=prior, report_sha256=sha256(source).hexdigest(), final=final)


def checked(source, board, chips, results):
    """Validate the five generations and all four tables of this measurement."""
    from . import published_tables

    history = read(source, board, final=True)
    geometry = board["geometry"]
    package = dict(geometry, frame_blocks=geometry["frame"],
                   functional_blocks=geometry["wired"]["blocks"])
    published_tables.check(source, chips, package, results)
    return history


def matches(publication, board, chips):
    """Identify the published measurement even when the same worlds ran twice."""
    from .published_cpu import FORMAT

    result = publication.get("result", {})
    require(result.get("format") == FORMAT and result.get("base") == io.BASE,
            "invalid published CPU summary")
    seeds = result.get("hash_seeds")
    require(isinstance(seeds, list) and len(seeds) == 2 and all(type(v) is int for v in seeds)
            and seeds[0] != seeds[1] and result.get("clock_edges") == 240
            and result.get("blind") == [40, 40], "incomplete published CPU qualification")
    comparisons = {}
    for mode, trial in board["trials"].items():
        groups = trial["attempts"]
        comparisons[mode] = dict(status=trial["status"], metrics=trial["metrics"],
                                 gates=trial["gates"], attempts=[g["id"] for g in groups],
                                 scored=[g["id"] for g in groups if g["valid"]])
    projection = dict(boards=[b["signoff_sha256"] for b in chips],
                      loaded=[b["chunks"] for b in chips], closure=[b["status"] for b in chips],
                      identifiers=board["identifiers"], comparisons=comparisons)
    return board["repeat"] == seeds[1] and io.sha(projection) == io.sha({k: result.get(k) for k in projection})
