import base64
import csv
import json

from ..layout import DUST


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def render(out):
    """Regenerate the standalone viewer, embedding only the verified trace."""
    from minechip.paths import WEB as here
    report, layout, vectors = [
        json.loads((out / f"{k}.json").read_text(encoding="utf8"))
        for k in ("report", "layout", "vectors")
    ]
    samples = []
    if report["game"]["status"] == "PASS":
        with (out / "reloaded.csv").open() as f:
            samples = list(csv.DictReader(f))[:-1]
    payload = json.dumps(
        [report, layout, vectors, samples], ensure_ascii=False
    ).replace("</", "<\\/")
    font = base64.b64encode((here / "Geist.woff2").read_bytes()).decode()
    html = (
        (here / "viewer.html")
        .read_text(encoding="utf8")
        .replace("__CHIP__", payload)
        .replace("__FONT__", font)
    )
    (out / "index.html").write_text(html, encoding="utf8")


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
                sign = (
                    "birch_wall_sign[facing=east]{is_waxed:1b,front_text:{messages:"
                    + sms
                    + "}}"
                )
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
