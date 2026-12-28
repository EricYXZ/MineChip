"""A/B VexRiscv traces, with optional independent verification of two installations.

The default is CPU-only. --game reads evidence already collected by MineChip.
No mode launches Minecraft, places logic, changes worlds or calls an HDL tool.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.vexriscv import generate as original, prepare, replay as viewer
from examples.vexriscv.observe import require
from examples.vexrom import assembler, flash_trace, socket, source

EVENTS = {
    "fetches": ("pc", "word"),
    "retired": ("pc", "word"),
    "rf": ("rd", "data"),
    "writes": ("address", "data", "byte_en", "led_hex", "cleared"),
}


def _index(run):
    records = []
    for i, (lamp, flips, controls) in enumerate(run["samples"]):
        sample = run["observed"].get(i)
        require(not sample or sample[0] == lamp, f"sample differs from RTL at rise {i + 1}")
        records.append(
            dict(
                lamps=lamp,
                flips=flips,
                controls=controls,
                evidence=sample[2] if sample else "rtl",
                sample_gt=sample[1] if sample else "",
            )
        )
    for kind, fields in EVENTS.items():
        for event in run[kind]:
            k = event["edge"]
            require(
                0 <= k < len(records) and kind not in records[k], f"duplicate or misplaced {kind}"
            )
            records[k][kind] = tuple(event[col] for col in fields)
    return records


def _cells(row):
    fetch = row.get("fetches")
    commit = row.get("retired")
    rf = row.get("rf")
    w = row.get("writes")
    return dict(
        controls=f"0x{row['controls']:02X}",
        fetch_pc=f"0x{fetch[0]:08X}" if fetch else "",
        instruction="0x" + fetch[1].upper() if fetch else "",
        retire_pc=f"0x{commit[0]:08X}" if commit else "",
        retired="0x" + commit[1].upper() if commit else "",
        rd=f"x{rf[0]}" if rf else "",
        writeback=f"0x{rf[1]:08X}" if rf else "",
        mmio=f"0x{w[0]:03X}" if w else "",
        data=f"0x{w[1]:08X}" if w else "",
        byte_en=f"0x{w[2]:X}" if w else "",
        clear=int(w[4]) if w else "",
        lamps="0x" + row["lamps"],
        q_flips=row["flips"],
        sample=row["evidence"],
        sample_gt=row["sample_gt"],
    )


def _stats(run, records):
    measured = [r for r in records if r["evidence"] != "rtl"]
    return dict(
        log_sha256=run["digest"],
        recorded_four_state=(run["fourState"] or {}).get("sha256"),
        measured_lamps=len(measured),
        measured_state=sum(r["evidence"] in ("manual", "clock") for r in measured),
        q_flips=sum(r["flips"] for r in records),
        peak_q_flips=max(r["flips"] for r in records),
    )


def compare(case, a, b):
    """Compare accepted electrical events. State encodings and wall-clock ticks may differ."""
    left, right = _index(a), _index(b)
    require(len(left) == len(right) > 0, f"{case}: trace length mismatch")
    changes = []
    previous = 0
    flat = []
    for edge, (x, y) in enumerate(zip(left, right, strict=True), 1):
        for k in ("controls", *EVENTS, "lamps"):
            require(x.get(k) == y.get(k), f"{case}, rise {edge}, {k}: {x.get(k)} != {y.get(k)}")
        lamp = int(x["lamps"], 16)
        if lamp != previous:
            changes.append(edge)
        previous = lamp
        flat.append(
            dict(
                case=case,
                rise=edge,
                **{
                    f"{side}_{name}": value
                    for side, row in (("a", x), ("b", y))
                    for name, value in _cells(row).items()
                },
            )
        )
    require(a["digest"] == b["digest"], f"{case}: complete native transaction logs differ")
    return dict(
        case=case,
        edges=len(left),
        **{k: len(a[k]) for k in EVENTS},
        light_changes=changes,
        both_measured=sum(
            x["evidence"] != "rtl" and y["evidence"] != "rtl"
            for x, y in zip(left, right, strict=True)
        ),
        a=_stats(a, left),
        b=_stats(b, right),
    ), flat


def _device(payload):
    board = payload["board"]
    return dict(
        top=payload["top"],
        source_q=payload["fullQ"],
        physical_q=board.get("registers"),
        blocks=board.get("blocks"),
        period_gt=board.get("periodGT"),
        archive_sha256=board.get("archive"),
        status=board.get("status", "NATIVE"),
    )


def _native(folder, observer, *, image=None, patches=None, edges=None):
    summary = flash_trace.generate(
        folder, observer=observer, image=image, patches=patches, count=edges
    )
    return viewer._trace(summary, json.loads((folder / "edges.json").read_bytes()))


def _meters(old, new, lab):
    """Keep the same Java meters and stimuli, allowing different state encodings."""
    from examples.falling.measure import observations

    records = []
    for folder in (old, new):
        path = Path(folder)
        measured, _ = observations(path, Path(lab))
        spec = viewer.read(path / "osc.json")
        records.append(
            dict(
                counts=measured["automatic"],
                chunks=measured["chunks"],
                trace_sha256=viewer._sha(path / "run-trace.csv"),
                activity_sha256=measured["clock_activity_sha256"],
                meter_sha256=measured["meter_sha256"],
                pause_after=spec["pauseAfter"],
                inputs=spec["inputs"],
                edges=measured["edges"],
            )
        )
    a, b = records
    require(
        a["edges"] == b["edges"] == 94
        and all(a[key] == b[key] for key in ("meter_sha256", "pause_after", "inputs")),
        "incompatible Java meters, inputs or pause boundary",
    )
    return dict(a=a, b=b)


def measure(*, old=None, new=None, game=False, burn=None, lab=None):
    require(not game or old and new, "--game needs both finished projects")
    require(not burn or new, "--burn needs the reusable --new project")
    require(not lab or game, "--lab needs both measured worlds and --game")
    a = viewer.dataset(project=old, game=game)
    require(a["top"] in (prepare.TOP, source.TOP), "--old needs vex_well8 or vex_rom8")
    rows = []
    cases = []

    def collect(case, left, right):
        record, samples = compare(case, left, right)
        cases.append(record)
        rows.extend(samples)

    with TemporaryDirectory(prefix="minechip-vex-ab-") as tmp:
        path = Path(tmp)
        compact = None
        if new:
            b = viewer.dataset(project=new, game=game, burn=burn)
        else:
            compact = flash_trace.Observer()
            b = dict(
                top=socket.TOP,
                board={},
                fullQ=len(compact.graph.state_bits),
                runs=[
                    _native(path / str(i), compact, patches=pair)
                    for i, pair in enumerate((None, original.PATCHED))
                ],
            )
        require(b["top"] == socket.TOP, "--new needs vex_flash8")
        for i, (case, n) in enumerate((("factory", 94), ("panel", 98))):
            collect(case, a["runs"][i], b["runs"][i])
            entry = cases[-1]
            require(
                entry["edges"] == n
                and entry["writes"] == 32
                and entry["a"]["recorded_four_state"]
                and entry["a"]["recorded_four_state"] == entry["b"]["recorded_four_state"],
                f"missing upstream reference for {case}",
            )
            if game:
                require(
                    entry["both_measured"] == (16 if i else 94), f"missing game evidence for {case}"
                )

        # The hardwired old board cannot accept a different program. Compare
        # the two cores behind the *same* memory interface on the third run.
        installed = b["runs"][2] if burn else None
        image = assembler.assemble(
            installed["firmware"]["source"]
            if installed
            else flash_trace.PAIRED.read_text(encoding="utf-8-sig")
        )
        count = len(installed["samples"]) if installed else 98
        rhs = installed or _native(
            path / "alternate", compact or flash_trace.Observer(), image=image, edges=count
        )
        full = flash_trace.Observer(full_core=True)
        lhs = _native(path / "complete", full, image=image, edges=count)
        collect("replacement", lhs, rhs)
        third = dict(
            hex_sha256=hashlib.sha256(image.hex().encode("ascii")).hexdigest(),
            full_core_sha256=full.core_sha256,
            compact_core_sha256=viewer._sha(socket.CPU),
            burn=rhs.get("burn"),
            source="burn" if burn else "paired.S",
        )
    return dict(
        format="minechip/vex-ab-1",
        status="PASS",
        old=_device(a),
        new=_device(b),
        revision=prepare.REVISION,
        meters=_meters(old, new, lab) if lab else None,
        replacement=third,
        cases=cases,
    ), rows


def markdown(report):
    a, b = report["old"], report["new"]
    third = report["replacement"]

    def fmt(value):
        return str(value) if value is not None else "—"

    lines = [
        "# VexRiscv 新旧硬件逐拍对照",
        "",
        "三组轨迹通过。逐拍核对输入、有效取指与机器字、提交、寄存器写回、总线地址与数据、字节使能以及 128 盏灯。",
        "",
        f"前两组中 A 为 `{a['top']}`，B 为 `{b['top']}`。两组均额外核对已有的上游四态记录。",
        "",
        "第三组将完整两态 VexRiscv 核与红石专用核接到同一开放接口，再运行"
        + ("烧录副本的程序。" if third["burn"] else "`paired.S`。")
        + "旧板自身无法直接更换固件。",
        "",
        "| 程序 | 上升沿 | 取指 | 提交 | 写回 | 写屏 | 变灯 | A / B 游戏灯值拍数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for title, c in zip(("出厂", "拨杆 FC F3", "换固件"), report["cases"], strict=True):
        lines.append(
            f"| {title} | {c['edges']} | {c['fetches']} | {c['retired']} | {c['rf']} | "
            f"{c['writes']} | {len(c['light_changes'])} | {c['a']['measured_lamps']} / {c['b']['measured_lamps']} |"
        )
    lines.extend(
        [
            "",
            "## 前两组的状态活动",
            "",
            "| 指标 | A | B |",
            "| --- | ---: | ---: |",
            f"| 综合后原始 Q | {a['source_q']} | {b['source_q']} |",
            f"| 物理保留 Q | {fmt(a['physical_q'])} | {fmt(b['physical_q'])} |",
            f"| 方块数 | {fmt(a['blocks'])} | {fmt(b['blocks'])} |",
            f"| 板钟周期（游戏刻） | {fmt(a['period_gt'])} | {fmt(b['period_gt'])} |",
        ]
    )
    for title, c in zip(("出厂", "拨杆"), report["cases"][:2], strict=True):
        lines.append(
            f"| {title} Q 翻转总数 / 单拍峰值 | {c['a']['q_flips']} / {c['a']['peak_q_flips']} | "
            f"{c['b']['q_flips']} / {c['b']['peak_q_flips']} |"
        )
    if report["meters"]:
        left, right = report["meters"]["a"], report["meters"]["b"]
        lines.extend(
            [
                "",
                "## 出厂程序的原版红石活动量",
                "",
                f"两个验收副本均运行 94 拍，在第 {left['pause_after']} 拍后停钟再恢复，测量代码摘要相同。"
                "下表使用两段游戏运行的合计值，峰值取两段中的较大值。",
                "",
                "| 指标 | A | B | B 相对 A |",
                "| --- | ---: | ---: | ---: |",
            ]
        )

        def metric(label, x, y):
            pct = f"{100 * (y - x) / x:+.1f}%" if x else "—"
            lines.append(f"| {label} | {x:,} | {y:,} | {pct} |")

        metric("方块数", a["blocks"], b["blocks"])
        metric("覆盖区块", left["chunks"], right["chunks"])
        metric("物理保留 Q", a["physical_q"], b["physical_q"])
        metric("板钟周期（游戏刻）", a["period_gt"], b["period_gt"])
        for key, label in (
            ("changes", "方块状态变化"),
            ("neighbor_calls", "邻居更新调用"),
            ("max_changes_per_gt", "单游戏刻变化峰值"),
            ("repeater_changes", "中继器变化"),
            ("observer_changes", "侦测器变化"),
            ("torch_changes", "火把变化"),
        ):
            metric(label, left["counts"][key], right["counts"][key])
        lines.extend(
            [
                "",
                "两块板的程序存储、寄存器范围、状态编码与布线均有差异。"
                "这些数字反映整板的取舍，无法单独归因于某一种优化。",
            ]
        )
    lines.extend(
        [
            "",
            "有物理工程时使用保留 Q，否则使用原始 Q。状态位集合不同，翻转数仅反映各自状态活动，不能换算为电脑功耗。",
            "游戏读数仅覆盖表内标注的拍数。内部 CPU 总线事件由原生 RTL 观察，未采样的灯值也来自原生 RTL。",
            "",
            "逐拍数据见 [trace.csv](trace.csv)，拍号从 1 开始。控制字按低位到高位依次为 reset、prog、slot 和 nibble。"
            "采样列中的 `clock` 表示自动运行，`manual` 表示手动脉冲，`rtl` 表示该拍未使用游戏数据。"
            "归档、程序与日志摘要见 [ab.json](ab.json)。",
            "",
        ]
    )
    return "\n".join(lines)


def run(out, *, old=None, new=None, game=False, burn=None, lab=None):
    out = Path(out).resolve()
    for folder in (old, new, burn, lab):
        require(
            not folder or not out.is_relative_to(Path(folder).resolve()),
            "keep output outside evidence",
        )
    require(not out.exists(), "choose a new A/B output directory")
    report, rows = measure(old=old, new=new, game=game, burn=burn, lab=lab)
    out.mkdir(parents=True, exist_ok=False)
    with (out / "trace.csv").open("w", encoding="ascii", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    report["csv_sha256"] = viewer._sha(out / "trace.csv")
    (out / "ab.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="ascii", newline="\n"
    )
    (out / "README.md").write_text(markdown(report), encoding="utf8", newline="\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, help="legacy vex_well8 or vex_rom8 project")
    parser.add_argument("--new", type=Path, help="reusable vex_flash8 project")
    parser.add_argument("--burn", type=Path, help="burned directory belonging to --new")
    parser.add_argument(
        "--lab", type=Path, help="optional Java lab root for matched activity meters"
    )
    parser.add_argument(
        "--game", action="store_true", help="read both CLOSED boards and available burn evidence"
    )
    parser.add_argument("--out", type=Path, required=True)
    result = run(**vars(parser.parse_args()))
    for item in result["cases"]:
        print(
            f"PASS | {item['case']} | {item['edges']} edges | {item['fetches']} fetches | "
            f"{item['retired']} retired | {item['writes']} MMIO | "
            f"measured {item['a']['measured_lamps']}/{item['b']['measured_lamps']}"
        )
