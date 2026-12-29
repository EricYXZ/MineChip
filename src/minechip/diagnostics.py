"""Keep compiler messages searchable while giving the operator one specific next step."""

from __future__ import annotations

from dataclasses import dataclass
import re

_BUDGET = re.compile(r"(blocks|area|volume|delay|period_gt) budget exceeded: (\d+) > (\d+) (\S+)")
_SOURCE = re.compile(r"([^;\n]*?\.(?:svh?|vh?|inc)):(\d+)(?::(\d+))?:\s*", re.I)


@dataclass(frozen=True)
class Diagnostic:
    location: str
    reason: str
    suggestion: str

    def __str__(self):
        return f"MineChip: {self.location} | {self.reason} | 建议 {self.suggestion}"


def explain(exc, args):
    detail = str(exc).strip() or type(exc).__name__
    lower = detail.lower()
    budgets = _BUDGET.findall(detail)
    if budgets:
        key, actual, limit, unit = min(budgets, key=lambda b: int(b[1]) - int(b[2]))
        option = "--max-" + key.replace("_", "-")
        objective = {"delay": "speed", "period_gt": "throughput"}.get(key, "compact")
        excess = int(actual) - int(limit)
        return Diagnostic(
            option,
            f"{key} budget exceeded: {actual} > {limit} {unit.rstrip(';')}，超出 {excess}",
            f"尝试 --objective {objective} --effort high，或核对 {option} 上限。",
        )
    location = "编译"
    source = _SOURCE.search(detail)
    if source:
        location = ":".join(value for value in source.groups() if value)
        detail = detail[source.end() :] or detail
    elif "pipeline:" in lower or "latency proof" in lower:
        return Diagnostic("--pipeline-stages", detail, "前馈和存储读响应可指定 1–16 级，反馈用 retime 或 retime+N。查看 pipeline/latency 内的证明或反例。")
    elif "anvil audit failed" in lower:
        return Diagnostic("Anvil", detail, "核对 audit.json 的方块坐标、材料和初态，再按端口连接检查实际存档。")
    elif "incremental build" in lower:
        return Diagnostic(
            "--reuse-macros", detail, "核对原工程、工艺、实例名和宏尺寸。需要移动宏时移除复用参数再编译。"
        )
    elif "max_period_gt requires" in lower:
        return Diagnostic(
            "--max-period-gt", detail, "改用 --clock-source ring 或移除板钟周期上限。"
        )
    elif "clock board requires" in lower:
        return Diagnostic(
            "--clock-source", detail, "使用 --topology grid --cts tree，或选择外部时钟。"
        )
    elif any(
        word in lower
        for word in ("no legal physical", "congest", "routing failed", "unroutable", "no route")
    ):
        return Diagnostic(
            "布局布线", detail, "尝试 --effort high，增大 --grid 或取消固定网格，检查引脚和禁布区。"
        )
    elif args and str(args[0]).lower().endswith((".sv", ".v")):
        location = str(args[0])
    elif args:
        location = str(args[0])
    if lower.startswith("events:") and ("window" in lower or "pulses" in lower):
        hint = "对照 vectors.json 与 loadN_events.csv 检查锁定和脉冲宽度，核对游戏版本与区块加载。"
    elif lower.startswith("events:") and any(word in lower for word in ("settle", "separately", "step")):
        hint = "先在单独一步设置数据或使能，等电路稳定后再切换时钟。复位和锁存开关也请单独操作。"
    elif lower.startswith("hex:"):
        hint = "检查强度是否在 0 到 15 之间、使能是否为 0 或 1。先关闭锁存器再改数据。"
    elif lower.startswith("logic link:"):
        hint = "请选已通过证明的组合模块和周边引脚，核对 --connect 输出:输入。可能有毛刺时用 --io pads。"
    elif "always_latch" in lower or "multiple clocks" in lower or "unsupported edge or sensitivity" in lower:
        hint = "独立时钟、异步复位和显式锁存器请用 minechip events 或 --clock-domains。时钟应为独立标量输入。"
    elif "one direct tff" in lower:
        hint = "单个带使能位可使用铜灯。多位寄存器请用 minechip events，按使能门控整组写入。"
    elif any(word in lower for word in ("latch", "incomplete assignment", "combinational loop")):
        hint = "检查组合反馈。先给输出默认值，再补齐 if/else 和 case 的所有赋值分支。"
    elif "include" in lower:
        hint = "检查头文件名和相对路径，使用 -I 指定包含目录。"
    elif "unknown top" in lower or "unknown module" in lower:
        hint = "核对 --top 与模块名的大小写，并将所有实例所需的源文件加入编译清单。"
    elif "undriven" in lower or "multiple drivers" in lower:
        hint = "检查端口方向和位选，确保每一位恰有一个驱动源。"
    elif any(word in lower for word in ("width", "index", "slice", "out of bounds")):
        hint = "核对声明位宽、拼接和下标范围，显式扩展或截取所需位。"
    elif "initial" in lower or "preset" in lower:
        hint = "只给时钟驱动的 reg 或 logic 指定常量初值，每位写一次。运行时赋值请使用同步复位。"
    elif "clock" in lower or "edge" in lower:
        hint = "检查时钟端口、触发边沿和复位方式，在同一时钟域内使用同步使能。"
    elif "equivalence" in lower:
        hint = "检查 formal/equivalence.json 及反例中的输入、当前状态和输出位。"
    elif "has no" in lower and "java " in lower:
        hint = "运行 minechip export --list-targets，选择包含所用器件的版本。"
    elif "fresh --out" in lower:
        hint = "省略 --out 自动分配新目录，或选择空目录保留旧版证据。"
    elif isinstance(exc, OSError):
        hint = "检查文件路径、目录权限和空间，确认本机工具可用。"
    elif source or "expected" in lower or "unterminated" in lower:
        hint = "从标记位置向前检查括号、分号、begin/end 和模块声明。"
    else:
        hint = "核对命令参数与输入文件，可用 --help 查看支持的选项。"
    return Diagnostic(location, detail, hint)
