"""Bind the printed hardware and timing rows to the first valid pairs.

The old rejected batch stays in the same document. Only the uniquely
labelled final tables are eligible evidence for the released geometry.
"""

from __future__ import annotations

from tools.weave3_micro.meter import require
from . import physical_delta


def _row(*items):
    return "| " + " | ".join(items) + " |"


def _metric_columns(board):
    data = physical_delta._census(board)
    binary, analog = data["binary"], data["strength"]
    total, proof = data["electrical"], data["proof"]
    inclusive = (total["forwarding"] + total["classes"].get("MAX_RESTORE", 0)) / total["nodes"]

    def fraction(lane):
        return f"{lane['forwarding']:,} / {lane['nodes']:,}"

    return (
        f"{binary['classes']['BUF']:,} / {binary['classes']['NOT']:,}",
        fraction(binary), fraction(analog) if analog["nodes"] else "无强度域",
        fraction(total), f"**{total['fraction']:.4%}**", f"{inclusive:.4%}",
        fraction(proof), f"{proof['fraction']:.4%}",
    )


def census(chips):
    labels = ("实体 BUF / NOT", "二值转发 / 二值器件", "四位 BUF4 / 四位器件",
              "合计物理转发 / 数据器件", "**物理转发占比**", "同时计入 MAX_RESTORE",
              "布尔图 BUF+NOT / 节点", "布尔图转发占比")
    return [_row("同一口径", "Weave 3", "Weave 4 裸片", "Weave 4 开放封装"),
            _row("---", "---:", "---:", "---:"),
            *(_row(*r) for r in zip(labels, *map(_metric_columns, chips), strict=True))]


def geometry(chips, package):
    labels = ("总方块", "功能实体 / 独立框架", "X × Y × Z", "体积", "实占区块",
              "跨层均衡度 / 离群率", "最长组合路径 / 时钟周期", "端子数 / Y")
    columns = []
    for role, board in zip(("bare", "finished"), chips[1:], strict=True):
        shape = package[role]
        require(all(shape[k] == board[k] for k in ("size", "volume", "blocks"))
                and shape["loaded_chunks"] == board["chunks"], "published die differs from the world")
        frame = 0 if role == "bare" else package["frame_blocks"]
        count = board["blocks"] - frame
        require(not frame or count == package["functional_blocks"], "frame counted as logic")
        heights = "、".join(map(str, board["pin_y"])).replace("-", "−")
        columns.append((
            f"{board['blocks']:,}", f"{count:,} / {frame:,}", " × ".join(map(str, board["size"])),
            f"{board['volume']:,}", f"{board['chunks']:,}",
            f"{shape['section_balance']:.4%} / {shape['protrusion_ratio']:.0%}",
            f"{board['delay_rt']:,} RT / {board['period_gt']:,} GT",
            f"{board['io_contacts']:,} / {heights}",
        ))
    return [_row("经新检查器核验", "新裸片", "开放封装"), _row("---", "---:", "---:"),
            *(_row(*r) for r in zip(labels, *columns, strict=True))]


def timings(results):
    pairs = [_row("终版对照", "版本", "拍", "有效 GT", "秒", "GT/s", "Hz", "调用 / 拍",
                  "变化 / 拍", "GT 变化峰值", "最大同板波动"),
             _row("---", "---", *(["---:"] * 9))]
    verdicts = [_row("终版裁决", "尝试组数", "计分组", "正序第 1 对", "正序第 2 对",
                     "反序第 1 对", "反序第 2 对", "GT/s 变化", "Hz 变化", "调用变化", "裁决"),
                _row("---", "---:", "---", *(["---:"] * 7), "---")]
    for key, label, a, b in (
        ("reference", "基线与裸片", "Weave 3", "裸片"),
        ("packaging", "裸片与封装", "裸片", "封装"),
        ("finished", "基线与封装", "Weave 3", "封装"),
    ):
        result = results[key]
        metrics = result["metrics"]
        for name, side in ((a, "A"), (b, "B")):
            v = metrics[side]
            pairs.append(_row(
                label, name, f"{v['edges']:,}", f"{v['ticks']:,}", f"{v['elapsed_ns']/1e9:,.6f}",
                f"{v['gt_per_s']:,.3f}", f"{v['hz']:.6f}", f"{v['calls_per_cycle']:,.2f}",
                f"{v['changes_per_cycle']:,.2f}", f"{v['peak_per_gt']:,}", f"{v['worst_jitter']:.3%}",
            ))
        groups = result["groups"]
        selected = "、".join(g["id"] for g in groups if g["valid"])
        gains = (*result["adjacent_hz_gains"], metrics["B"]["gt_per_s"]/metrics["A"]["gt_per_s"]-1,
                 result["hz_gain"], result["calls_gain"])
        require(len(gains) == 7, "missing direction or pair")
        verdicts.append(_row(label, str(len(groups)), selected,
                            *(f"{v:+.2%}".replace("-", "−") for v in gains), result["status"]))
    return pairs, verdicts


def check(report, chips, package, results):
    lines = report.decode("utf-8").splitlines()
    for section in (census(chips), geometry(chips, package), *timings(results)):
        head = section[0]
        require(lines.count(head) == 1, "missing or repeated comparison " + head)
        index = lines.index(head)
        require(lines[index:index + len(section)] == section, "observations differ from " + head)
