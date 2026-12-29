import json

from ..layout import DUST


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def render(out):
    """Regenerate the standalone viewer, embedding only the verified trace."""
    from minechip.paths import WEB
    from ..inspector import _trace
    from ..skin import device

    report, layout = [
        json.loads((out / f"{k}.json").read_text(encoding="utf-8-sig"))
        for k in ("report", "layout")
    ]
    # Older runs counted only the user vectors, before the final return-to-zero.
    # Normalize this one difference and reuse the inspector's trace validation.
    game = dict(report.pop("game", {}))
    if (
        game.get("return_to_zero")
        and type(game.get("vectors_per_run")) is int
        and game["vectors_per_run"] == report.get("vectors")
    ):
        game["vectors_per_run"] += 1
    trace = _trace(out, layout, {"game": game})
    if not trace["lines"]:
        raise ValueError("no validation vectors for the legacy viewer")
    # No absolute game paths or server details belong in a shareable page.
    data = dict(
        report=report,
        layout=layout,
        trace=trace,
        game_status=game.get("status", "NOT_RUN"),
        layers=(out / "exports/layers.html").is_file(),
        source=(out / "input.sv").is_file(),
    )
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    page = device((WEB / "viewer.html").read_text(encoding="utf8"))
    (out / "index.html").write_text(page.replace("__CHIP__", payload), encoding="utf8")


def xyz(p):
    return " ".join(map(str, p))


def export(l, top, out, vectors, period):
    clock = getattr(l, "clock", None)
    spawn = [22, 59, -4] if l.panel else ([14, 59, 9] if clock else [9, 59, 0])
    data = dict(
        top=top,
        spawn=spawn,
        inputs=l.inputs,
        outputs=l.outputs,
        stages=l.stages,
        cells=l.cells,
        vias=l.vias,
        size=l.size,
        blocks=[[*p, b, l.tags[p]] for p, b in l.blocks.items()],
    )
    dump(out / "layout.json", data)

    def phase(p):
        b = l.blocks[p]
        return (
            int(b.startswith(("lever", "repeater", "redstone_wire", "redstone_torch"))),
            p[1],
            p,
        )

    cmds = []
    if l.panel:
        cmds.extend(
            [
                "fill 15 58 -11 24 58 3 minecraft:smooth_quartz",
                "fill 17 58 -11 17 58 3 minecraft:polished_deepslate",
            ]
        )
    for p in sorted(l.blocks, key=phase):
        b = l.blocks[p]
        if b == DUST:
            b += "[north=side,east=side,south=side,west=side]"
        cmds.append(f"setblock {xyz(p)} minecraft:{b}")
    if l.panel:
        for ports, is_out in [(l.inputs, False), (l.outputs, True)]:
            for name, (x, y, z) in ports.items():
                # Labels sit next to the interface and carry no circuit signals.
                cmds.append(f"setblock {x} {y} {z + 1} minecraft:polished_deepslate")
                label = "OUT" if is_out else "IN"
                sms = (
                    '["",{"text":"'
                    + label
                    + '","color":"gray"},{"text":"'
                    + name
                    + '","bold":true},""]'
                )
                sign = "birch_wall_sign[facing=east]{is_waxed:1b,front_text:{messages:" + sms + "}}"
                cmds.append(f"setblock {x + 1} {y} {z + 1} minecraft:{sign}")
    else:
        for name, (x, y, z) in l.inputs.items():
            cmds.append(f"setblock {x + 1} {y - 1} {z + 1} minecraft:smooth_quartz")
            sign = (
                'birch_sign[rotation=12]{is_waxed:1b,front_text:{messages:["","IN","'
                + name
                + '",""]}}'
            )
            cmds.append(f"setblock {x + 1} {y} {z + 1} minecraft:{sign}")
        for p in dict.fromkeys(l.outputs.values()):
            x, y, z = p
            odd = (len(l.stages) - 1) % 2
            direction = "north" if odd else "west"
            if clock:
                direction = "south"
            label = " ".join(n for n, q in l.outputs.items() if p == q)
            sign = (
                "birch_wall_sign[facing="
                + direction
                + ']{is_waxed:1b,front_text:{messages:["","OUT","'
                + label
                + '",""]}}'
            )
            loc = (x, y, z + 1) if clock else (x - 1 + odd, y, z - odd)
            cmds.append(f"setblock {xyz(loc)} minecraft:{sign}")
    (out / "place.mcfunction").write_text("\n".join(cmds) + "\n", encoding="utf8")
    tasks = [f"wait {period}"]
    for kind, ports in [("in", l.inputs), ("out", l.outputs)]:
        tasks += [f"{kind} {xyz(p)}" for p in ports.values()]
    tasks += ["probe " + xyz(c["pos"]) for c in l.cells]
    tasks += [f"test {a or '-'} {b}" for a, b in vectors + [vectors[0]]]
    (out / "test.txt").write_text("\n".join(tasks) + "\n", encoding="ascii")
    return data
