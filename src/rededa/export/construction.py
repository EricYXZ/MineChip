"""Survival batches, conservative chunk coverage and deterministic assembly commands."""

from __future__ import annotations

from collections import Counter
import json

COLORS = "white orange magenta light_blue yellow lime pink gray light_gray cyan purple blue brown green red black".split()
# Each recipe precedes every component it consumes, so partially used batches
# can be shared across the entire machine (including wall-mounted torches).
RECIPES = {
    "repeater": (1, dict(redstone_torch=2, redstone=1, stone=3)),
    "comparator": (1, dict(redstone_torch=3, quartz=1, stone=3)),
    "observer": (1, dict(cobblestone=6, quartz=1, redstone=2)),
    "redstone_lamp": (1, dict(redstone=4, glowstone=1)),
    "waxed_copper_bulb": (4, dict(copper_ingot=27, honeycomb=3, blaze_rod=1, redstone=1)),
    "copper_bulb": (4, dict(copper_ingot=27, blaze_rod=1, redstone=1)),
    "lever": (1, dict(cobblestone=1, stick=1)),
    "iron_trapdoor": (1, dict(iron_ingot=4)),
    "sticky_piston": (1, dict(piston=1, slime_ball=1)),
    "piston": (1, dict(planks=3, cobblestone=4, iron_ingot=1, redstone=1)),
    "powered_rail": (6, dict(gold_ingot=6, stick=1, redstone=1)),
    "composter": (1, dict(wooden_slab=7)),
    "barrel": (1, dict(planks=6, wooden_slab=2)),
    "wooden_slab": (6, dict(planks=3)),
    "redstone_torch": (1, dict(stick=1, redstone=1)),
    "stick": (4, dict(planks=2)),
    "planks": (4, dict(log=1)),
    "smooth_quartz": (1, dict(quartz=4)),
    "deepslate_brick_wall": (1, dict(cobbled_deepslate=1)),  # stonecutter
    "polished_deepslate": (1, dict(cobbled_deepslate=1)),
    "redstone_block": (1, dict(redstone=9)),
    "slime_block": (1, dict(slime_ball=9)),
}
for color in COLORS:
    dye = {color + "_dye": 1}
    RECIPES[color + "_concrete"] = (8, dict(sand=4, gravel=4, **dye))
    RECIPES[color + "_terracotta"] = (8, dict(terracotta=8, **dye))
    RECIPES[color + "_stained_glass"] = (8, dict(glass=8, **dye))
RECIPES["glass"] = (1, dict(sand=1))
RECIPES["terracotta"] = (1, dict(clay=1))


def materials(blocks):
    aliases = {"redstone_wire": "redstone", "redstone_wall_torch": "redstone_torch"}
    counts = Counter(
        state.partition("[")[0].removeprefix("minecraft:") for state in blocks.values()
    )
    needs = Counter()
    for name, count in counts.items():
        needs[aliases.get(name, name)] += count
    leftover = {}
    for item, (batch, ingredients) in RECIPES.items():
        n = needs.pop(item, 0)
        if not n:
            continue
        crafts = (n + batch - 1) // batch
        if crafts * batch > n:
            leftover[item] = crafts * batch - n
        for part, amount in ingredients.items():
            needs[part] += crafts * amount
    return dict(
        blocks=dict(sorted(counts.items())),
        ingredients=dict(sorted(needs.items())),
        surplus=dict(sorted(leftover.items())),
        estimate=True,
        fuel_included=False,
    )


def loading(origin, size):
    """XZ block coordinates in commands, chunk coordinates for coverage maths."""
    if len(origin) != 3 or any(type(x) is not int for x in origin):
        raise ValueError("expected three integer placement coordinates")
    x, y, z = origin
    end_x, end_y, end_z = (a + n - 1 for a, n in zip(origin, size, strict=True))
    if min(x, z) < -29999984 or max(end_x, end_z) >= 29999984:
        raise ValueError("placement outside world border")
    # Vanilla /place template checks the inclusive far position origin + size.
    # Include that extra column for a tile ending on a chunk boundary.
    extra = int(max(size) > 48)
    ax, az = x // 16, z // 16
    bx, bz = (end_x + extra) // 16, (end_z + extra) // 16
    cx, cz = (ax + bx) // 2, (az + bz) // 2
    chunks = (bx - ax + 1) * (bz - az + 1)
    # 256 chunks is the per-command limit, including for negative coordinates.
    commands = []
    for i in range(ax, bx + 1, 16):
        for j in range(az, bz + 1, 16):
            area = (
                max(x, 16 * i),
                max(z, 16 * j),
                min(end_x + extra, 16 * i + 255),
                min(end_z + extra, 16 * j + 255),
            )
            commands.append("/forceload add " + " ".join(map(str, area)))
    radius = max(bx - cx, bz - cz)
    return dict(
        origin=list(origin),
        last=[end_x, end_y, end_z],
        overworld_height_ok=-64 <= y and end_y < 320,
        chunks=chunks,
        chunk_min=[ax, az],
        chunk_max=[bx, bz],
        anchor=[16 * cx + 8, y, 16 * cz + 8],
        radius_chunks=radius,
        recommended_simulation_distance=max(2, radius + 1),
        add=commands,
        remove=[s.replace(" add ", " remove ") for s in commands],
    )


def function_name(top):
    return "minechip:" + top.lower() + "/assemble"


def placement_commands(rows, profile):
    suffix = " none none 1 0 strict" if profile.strict else ""
    lines = ["# Empty site only. Keep RUN and CLK off. All offsets share this origin."]
    for name, x, y, z, *_ in rows:
        lines.append(f"place template {name} ~{x} ~{y} ~{z}{suffix}")
    return ("\n".join(lines) + "\n").encode("ascii")


def pack_entries(top, profile, rows):
    """Fixed member names. No file path or command is copied from a manifest."""
    function = function_name(top).split(":")[1]
    return {
        "pack.mcmeta": (
            json.dumps(profile.metadata(top), ensure_ascii=False, indent=2) + "\n"
        ).encode(),
        f"data/minechip/{profile.functions}/{function}.mcfunction": placement_commands(
            rows, profile
        ),
    }


def guide(record):
    plan = record["construction"]
    cost = record["materials"]
    target = record["target"]

    def coords(point):
        return " ".join(map(str, point))

    lines = [
        f"MineChip · {record['top']} · Java {target['java']} · DataVersion {target['data_version']}",
        f"最低角 {coords(plan['origin'])}   最高角 {coords(plan['last'])}   方块 {record['blocks']}",
        "仅在空白区域施工，先备份。移位后请用 export --at X Y Z 重新计算区块与命令。",
        "保持 RUN 与 CLK 关闭。导出校验只核对文件，不能代替实机验收。",
        "",
        f"加载范围 {plan['chunks']} 个区块，推荐站位或区块加载器锚点 {coords(plan['anchor'])}。",
        f"从锚点覆盖边界至少 {plan['radius_chunks']} 区块，建议模拟距离 {plan['recommended_simulation_distance']}，已含一圈余量。",
        "若服务器上限不足，请使用加载票据。先记录已有 /forceload query 结果。",
        *plan["add"],
    ]
    if "power_on" in record:
        lines += ["", "首次开钟前请核对灯态。手搭时须保持从锁存器与回传铜灯同相。"]
        for name, bit in record["power_on"]["outputs"].items():
            lines.append(f"{name}   {'亮' if bit else '灭'}")
    if not plan["overworld_height_ok"]:
        lines.append("警告：超出主世界高度，请调整最低角或版图高度后再施工。")
    if "datapack" in record["files"]:
        item = record["files"]["datapack"]
        lines += [
            "",
            f"把 {item['name']} 放入世界的 datapacks/ 目录，执行 /reload。",
            "待上述区块加载完毕后执行以下一条命令，或站在最低角执行 " + item["command"],
            f"/execute positioned {coords(plan['origin'])} run {item['command'][1:]}",
            "函数仅放置结构，不清场、不切换拉杆、不添加永久加载票据。",
        ]
        if not target["strict_placement"]:
            lines.append("该版本没有 strict 放置，分片更新可能触发红石。请复查接缝、控制端和初态。")
    lines += [
        "",
        "停机后只移除本次新增的加载票据，勿取消其他装置的票据。",
        *plan["remove"],
        "",
        "引脚（世界坐标）",
    ]
    ports = record["ports"]
    for key in ("inputs", "outputs"):
        for name, q in ports[key].items():
            lines.append(
                f"{key} {name}   {coords([v + a for v, a in zip(q, plan['origin'], strict=True)])}"
            )
    if "run" in ports:
        lines.append(
            "RUN   " + coords([v + a for v, a in zip(ports["run"], plan["origin"], strict=True)])
        )
    lines += [
        "",
        "生存备料估算（按整批合成，深板岩使用切石机，不含燃料与施工辅助材料；未展开的物品按成品计）",
    ]
    for name, amount in cost["ingredients"].items():
        lines.append(f"{name}   {amount}")
    return ("\n".join(lines) + "\n").encode("utf-8")
