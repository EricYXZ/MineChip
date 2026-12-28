"""Match Studio template results against the corresponding released worlds.

Only identical top-level user RTL, parameters, defines and port order qualify
for geometry/period comparisons. Activity requires identical observed drives,
outputs and state throughout a complete reload. This is an end-to-end
comparison of chosen implementations, not a head-to-head synthesis trial.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
from statistics import geometric_mean

from rededa import studio
from rededa.qualify import read

ROOT = Path(__file__).resolve().parents[2]
METRICS = ("area", "volume", "blocks", "delay_rt", "period_gt")
ACTIVITY = ("changes", "neighbor_calls", "observer_changes", "max_changes_per_gt")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def source(folder):
    """Remove only a byte-for-byte generated model suffix after normalizing CRLF."""
    src = (folder / "input.sv").read_text(encoding="utf-8-sig")
    stub = folder / "memory-models.v"
    if stub.exists():
        suffix = "\n" + stub.read_text(encoding="utf-8-sig")
        require(
            src.endswith(suffix),
            "unrecognized generated model suffix in " + folder.name,
        )
        src = src[: -len(suffix)]
    return src.rstrip("\n")


def identity(folder):
    recipe = read(folder / "recipe.json")
    layout = read(folder / "layout.json")
    return (
        recipe["top"],
        source(folder),
        recipe["parameters"],
        recipe["defines"],
        list(layout["inputs"]),
        list(layout["outputs"]),
        list(layout["registers"]),
        layout["clock"],
    )


def trace(folder, label):
    with (folder / (label + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sample(folder, auto):
    if auto:
        data = trace(folder, "run-trace")
        states = data
    else:
        data = trace(folder, "reloaded")
        states = trace(folder, "reloaded_states")
    result = []
    for i, (r, q) in enumerate(zip(data, states, strict=True)):
        require(
            r["status"] == q["status"] == "PASS" and r["inputs"] == q["inputs"],
            "failed or unaligned sample",
        )
        require(
            r["expected"] == r["observed"] and q["expected_q"] == q["observed_q"],
            "unexpected observed state",
        )
        require(int(q["edge" if auto else "vector"]) == i, "row order")
        control = (q["inputs"], q["segment"] if auto else q["clock"])
        result.append((control, r["observed"], q["observed_q"]))
    require(result, "missing sample")
    return result


def same_trace(a, b):
    if [r[0] for r in a] != [r[0] for r in b]:
        return False
    require(a == b, "same controls and RTL, but a lamp or Q differs")
    return True


def activity(folder, n):
    raw = trace(folder, "reloaded_activity")
    require(
        [int(t["vector"]) for t in raw] == list(range(n)), "incomplete activity meter"
    )
    result = {
        k: (max if k == "max_changes_per_gt" else sum)(int(t[k]) for t in raw)
        for k in ACTIVITY
    }
    report = read(folder / "report.json")["activity"]
    require(
        all(
            v == report["peak" if k == "max_changes_per_gt" else k]
            for k, v in result.items()
        ),
        "wrong meter totals",
    )
    return result


def pair(a, b):
    seals = [read(d / "closure.json") for d in (a, b)]
    name = seals[0]["top"]
    require(
        all(
            c["top"] == name and c["status"] == "CLOSED" and c["loads"] == 2
            for c in seals
        ),
        "unqualified pair",
    )
    rec = dict(
        top=name,
        old_folder=a.name,
        old_archive=seals[0]["archive_sha256"],
        new_archive=seals[1]["archive_sha256"],
        same_rtl=False,
        manual=0,
        automatic=0,
    )
    first, second = identity(a), identity(b)
    if first != second:
        rec["reason"] = "user source, parameters, definitions or port order differ"
        return rec
    rec.update(
        same_rtl=True, source_sha256=hashlib.sha256(first[1].encode()).hexdigest()
    )
    rec["metrics"] = {k: [c[k] for c in seals] for k in ("area", "volume", "blocks")}
    rec["metrics"]["delay_rt"] = [read(d / "report.json")["delay_rt"] for d in (a, b)]
    if all(c.get("clock") for c in seals):
        rec["metrics"]["period_gt"] = [c["clock"]["period_gt"] for c in seals]
        x, y = (sample(d, True) for d in (a, b))
        require(
            all(
                len(z) == c["clock"]["edges"]
                for z, c in zip((x, y), seals, strict=True)
            ),
            "edge count",
        )
        if same_trace(x, y):
            rec["automatic"] = len(x)
    x, y = (sample(d, False) for d in (a, b))
    require(
        all(
            len(z) == c["samples_per_load"] for z, c in zip((x, y), seals, strict=True)
        ),
        "manual count",
    )
    if same_trace(x, y):
        rec["manual"] = len(x)
        counts = [activity(d, len(x)) for d in (a, b)]
        rec["activity"] = {k: [t[k] for t in counts] for k in ACTIVITY}
    return rec


def aggregate(values):
    require(bool(values) and all(a > 0 and b > 0 for a, b in values), "invalid metric")
    return dict(
        n=len(values),
        lower=sum(y < x for x, y in values),
        higher=sum(y > x for x, y in values),
        equal=sum(x == y for x, y in values),
        geomean_ratio=round(geometric_mean(y / x for x, y in values), 8),
        before=sum(x for x, y in values),
        after=sum(y for x, y in values),
    )


def compare(root):
    results = []
    for path in studio.TEMPLATES:
        name = Path(path).stem
        a = root / "build/v2" / ("stack20" if name == "serial_stack" else name)
        b = root / "build/template-validation" / name
        rec = pair(a, b)
        require(rec["top"] == name, "folder mismatch")
        results.append(rec)
    matched = [r for r in results if r["same_rtl"]]
    summary = {
        k: aggregate([r["metrics"][k] for r in matched if k in r["metrics"]])
        for k in METRICS
    }
    meter = [r for r in matched if r["manual"]]
    amount = {
        k: [
            (max if k == "max_changes_per_gt" else sum)(
                r["activity"][k][i] for r in meter
            )
            for i in range(2)
        ]
        for k in ACTIVITY
    }
    return dict(
        format="minechip/template-comparison-1",
        same_rtl=len(matched),
        automatic_boards=sum(bool(r["automatic"]) for r in results),
        automatic_edges=sum(r["automatic"] for r in results),
        manual_boards=len(meter),
        manual_samples=sum(r["manual"] for r in meter),
        metrics=summary,
        activity=amount,
        projects=results,
    )


def csv_text(record):
    out = io.StringIO()
    w = csv.writer(out)
    headers = [
        k + "_" + label
        for k in (*METRICS, *ACTIVITY)
        for label in ("original", "studio")
    ]
    w.writerow(["top", "same_rtl", "matched_manual", "matched_auto", *headers])
    for row in record["projects"]:
        data = {**row.get("metrics", {}), **row.get("activity", {})}
        w.writerow(
            [row[k] for k in ("top", "same_rtl", "manual", "automatic")]
            + [v for k in (*METRICS, *ACTIVITY) for v in data.get(k, (None, None))]
        )
    return out.getvalue()


def markdown(record):
    """Human-readable summary, with a named denominator for every metric."""
    labels = {
        "area": "水平面积",
        "volume": "包围盒体积",
        "blocks": "非空气方块",
        "delay_rt": "最长路径 RT",
        "period_gt": "板钟周期 GT",
    }
    rows = []
    for k, label in labels.items():
        m = record["metrics"][k]
        pct = (m["geomean_ratio"] - 1) * 100
        rows.append(
            f"| {label} | {m['n']} | {m['lower']} | {m['equal']} | {m['higher']} | {pct:+.2f}% |"
        )
    metrics = "\n".join(rows)
    activity_labels = {
        "changes": "方块状态变化",
        "neighbor_calls": "邻居调用",
        "observer_changes": "侦测器状态变化",
        "max_changes_per_gt": "单刻最高状态变化数",
    }
    activity = "\n".join(
        f"| {activity_labels[k]} | {x:,} | {y:,} |"
        for k, (x, y) in record["activity"].items()
    )
    lines = []
    excluded = []
    for row in record["projects"]:
        name = row["top"]
        if not row["same_rtl"]:
            excluded.append(name)
            continue
        vals = row["metrics"]
        links = f"[{name}]({name}/index.html) · [原版](../v2/{row['old_folder']}/index.html)"
        pairs = " | ".join(
            " → ".join(f"{v:,}" for v in vals[k]) if k in vals else "—" for k in METRICS
        )
        lines.append(
            f"| {links} | {pairs} | {row['manual'] or '—'} | {row['automatic'] or '—'} |"
        )
    table = "\n".join(lines)
    exclusion = "、".join(excluded) if excluded else "无"
    return f"""# 默认模板与原工程的实物比较

[新模板实测库](../../templates.html) · [原工程库](../../index.html) · [完整 CSV](comparison.csv) · [来源摘要](comparison.json) · [复核脚本](../../benchmarks/studio/compare.py)

所有数值按原工程 → 新模板列出。{record["same_rtl"]} 对有相同的用户 RTL、参数、条件定义和端口顺序。源文件只统一换行，剥除逐字匹配的自动生成存储模型附录。因源码或接口差异排除的工程为 {exclusion}。本轮允许映射、板型、布局和时钟方案一起改变，结果反映两个实际构建版本的差异。

## 版图和周期

每对先计算新值与旧值之比，再按工程等权取几何均值。负值表示减少。周期只统计两版都带板钟的设计，反映游戏里实际测到的时钟周期。即使自动驱动序列不同，仍可比较固定振荡器周期。输出功能由另一组匹配测试核对。

| 指标 | 可比数 | 更低 | 持平 | 更高 | 几何平均变化 |
| --- | ---: | ---: | ---: | ---: | ---: |
{metrics}

## 相同输入下的切换和读回

{record["manual_boards"]} 对的独立重载测试具有完全相同的开关和时钟序列，共对齐 {record["manual_samples"]:,} 组输入，逐行核对全部灯和寄存器。以下计数只使用这批逐行匹配的重载数据。前三项按样本累加，最后一项取最大值。这些指标不能直接预测其他机器上的平均 TPS 或峰值停顿。

| 指标 | 原工程 | 默认模板 |
| --- | ---: | ---: |
{activity}

另有 {record["automatic_boards"]} 对自动时钟测试使用相同静态控制、相同分段和相同步数，共对齐 {record["automatic_edges"]:,} 个上升沿，所有 Q 和灯逐位相同。测试长度或输入不匹配时整轮排除。下表最后两列的横线表示没有可对照的完整序列，实际游戏验收数据仍可从各自的工程查看。

## 每对实现

| 版图 | 面积 | 体积 | 方块 | 延迟 RT | 周期 GT | 同输入样本 | 同控制时钟沿 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{table}
"""


def save_summary(folder, record):
    (folder / "comparison.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    (folder / "comparison.csv").write_bytes(csv_text(record).encode("utf8"))
    (folder / "comparison.md").write_text(
        markdown(record), encoding="utf8", newline="\n"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--write", action="store_true")
    option = p.parse_args()
    overview = compare(ROOT)
    directory = ROOT / "build/template-validation"
    if option.write:
        save_summary(directory, overview)
    else:
        require(
            read(directory / "comparison.json") == overview, "recorded campaign changed"
        )
        require(
            (directory / "comparison.md").read_text(encoding="utf8")
            == markdown(overview),
            "guide changed",
        )
        require(
            (directory / "comparison.csv").read_bytes() == csv_text(overview).encode(),
            "table changed",
        )
    print(json.dumps({k: v for k, v in overview.items() if k != "projects"}, indent=2))
