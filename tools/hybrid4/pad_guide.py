"""A signed, offline top-view pin finder for a physically closed open-frame board."""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require
from . import lab_io as io

FILES = ("closure.json", "signoff.json", "pin-map.json", "io-package.json")
HUES = {"input": "#018e92", "clock": "#7955ce", "run": "#c45322", "output": "#1267b7"}
NAMES = {"input": "输入", "clock": "时钟", "run": "运行", "output": "输出"}


def read(folder):
    """Use the signed traces, never the visual position of a part in a render."""
    signed = io.read(folder / "signoff.json")
    closure = io.read(folder / "closure.json")
    require(closure.get("status") == "CLOSED" and closure.get("loads") == 2
            and closure.get("game") == "PASS"
            and closure["signoff_sha256"] == digest(folder / "signoff.json")
            and all(closure[k] == v for k, v in signed.items() if k != "bindings")
            and all(digest(folder / k) == signed["bindings"][k] for k in FILES[2:]),
            "pin guide requires the original signed, double-reloaded product")
    case = io.read(folder / "io-package.json")
    pins = io.read(folder / "pin-map.json")
    audit = case["audit"]
    require(case == signed["io_package"] and audit["status"] == pins["status"] == "PASS"
            and audit["contacts"] == pins["contacts"] == len(pins["pins"]) > 0,
            "unverified package or face")
    lookup = {(q["kind"], q["name"]): q for q in audit["paths"]}
    require(len(lookup) == len(audit["paths"]) == pins["contacts"], "missing pin timing")
    low, high = signed["die"]["low"], signed["die"]["high"]
    core = signed["core"]
    plane = audit["pad_y"]
    contacts = set()
    rows = []
    for pin in pins["pins"]:
        xyz = tuple(pin["contact"])
        key = (pin["kind"], pin["name"])
        timing = lookup.pop(key, None)
        require(key[0] in HUES and timing is not None and xyz[1] == plane
                and xyz not in contacts and len(xyz) == 3 and all(type(n) is int for n in xyz)
                and all(a <= b <= c for a, b, c in zip(low, xyz, high, strict=True))
                and any(b < a or b > c for a, b, c in
                        zip(core["low"], xyz, core["high"], strict=True)),
                "duplicated, interior or unbound pad")
        contacts.add(xyz)
        rows.append(dict(kind=key[0], name=key[1], world=list(xyz),
                         local=[v - origin for v, origin in zip(xyz, low, strict=True)],
                         facing=pin.get("facing"), delay_rt=timing["delay_rt"],
                         delta_rt=timing["delta_rt"]))
    return dict(format="minechip/physical-face-1", signoff=closure["signoff_sha256"],
                top=closure["top"], size=closure["size"], low=low, high=high, y=plane,
                contacts=rows, bare=case["bare"], finished=case["finished"],
                frame=case["frame_blocks"], opening=case.get("service_window"),
                program_contacts=audit.get("rom_contacts", 0))


def _position(xyz):
    return "　".join(str(v) for v in xyz)


def render(data):
    rows = data["contacts"]
    dx, dy, dz = data["size"]
    title = escape(data["top"])
    labels = "".join(f'<span style="--color:{color}"><i></i>{NAMES[k]}</span>'
                     for k, color in HUES.items() if any(t["kind"] == k for t in rows))
    pins, table = [], []
    width, depth = max(16, dx), max(16, dz)
    pitch = max(width, depth) / 100
    dot = min(.82, max(.22, pitch * .83))
    for i, row in enumerate(rows, 1):
        kind = row["kind"]
        name = escape(row["name"])
        pos = _position(row["world"])
        relative = _position(row["local"])
        x, _, z = row["local"]
        tint = HUES[kind]
        pins.append(f'<a href="#p{i}" data-id="{i}" aria-label="{name}">'
                    f'<circle cx="{x+.5}" cy="{z+.5}" r="{dot}" fill="{tint}">'
                    f'<title>{name}　{pos}</title></circle></a>')
        table.append(f'<tr id="p{i}" data-id="{i}" tabindex="0" style="--color:{tint}">'
                     f'<th><i></i>{name}</th><td>{NAMES[kind]}</td>'
                     f'<td class="world">{pos}</td><td class="local">{relative}</td>'
                     f'<td>{row["delay_rt"]}</td><td>{row["delta_rt"]:+d}</td></tr>')
    offsets = data["low"]
    xs = "".join(f'<path d="M{x},0V{dz}"/>' for x in range((-offsets[0]) % 16, dx, 16))
    zs = "".join(f'<path d="M0,{z}H{dx}"/>' for z in range((-offsets[2]) % 16, dz, 16))
    v = data["opening"]
    border = ""
    if v:
        axis = v["axis"]
        require(axis in (0, 2), "service corridor has no horizontal projection")
        side = 2-axis
        u = v["plane"] - offsets[axis] + .5
        a, b = (v[k] - offsets[side] + .5 for k in ("start", "end"))
        line = f"M{u},{a}V{b}" if not axis else f"M{a},{u}H{b}"
        border = f'<path d="{line}" stroke="#dc9426" stroke-width="{1.2*dot}" />'
    caption = ("金色线段标出 ROM 检修窗。共 " + str(data["program_contacts"]) +
               " 个可刷写接点。" if border else "")
    return f"""<!doctype html><html lang="zh-Hans"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · 共面引脚图</title>
<style>
*{{box-sizing:border-box}}body{{background:#f2f5f6;color:#183245;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;margin:0}}
main{{max-width:1520px;margin:auto;padding:clamp(18px,4vw,62px)}}header,nav,.legend{{display:flex;align-items:baseline;justify-content:space-between;gap:16px;flex-wrap:wrap}}
small,.mono,td,.detail{{font:13px/1.65 Consolas,monospace}}small{{color:#357177;letter-spacing:.12em}}
h1{{font-size:clamp(26px,3.6vw,48px);line-height:1.15;margin:.55em 0}}.sub,footer,figcaption{{color:#4b6375}}
.grid{{display:grid;grid-template-columns:minmax(300px,9fr) minmax(420px,11fr);gap:26px;margin:24px 0;align-items:start}}
figure{{margin:0;position:sticky;top:12px}}.sheet,svg{{border:1px solid #c6d3db;background:white;border-radius:8px}}
svg{{width:100%;height:min(53vh,580px);display:block}}.sheet{{max-height:72vh;overflow:auto}}table{{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap}}
th,td{{padding:11px 12px;border-bottom:1px solid #e1e8ed}}td:last-child,td:nth-last-child(2){{text-align:right}}
thead th{{position:sticky;top:0;background:#e5edf1;z-index:1;font-weight:600}}td{{font-variant-numeric:tabular-nums}}
tbody th{{font:600 14px/1.4 Consolas,monospace}}tr.active{{background:#d8f3f0}}tr:focus-visible{{outline:2px solid #29685f;outline-offset:-2px}}
i{{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;background:var(--color)}}.legend{{justify-content:flex-start;padding:10px 0 0;font-size:13px}}
a.active circle{{stroke:#132427;stroke-width:{.65*dot}}}.detail{{font-size:15px;font-weight:600;min-height:48px;overflow-wrap:anywhere;margin:9px 0}}
button{{font:inherit;color:inherit;padding:6px 11px;background:white;border-radius:5px;border:1px solid #aebec7;cursor:pointer}}
button[aria-pressed=true]{{background:#173b4c;color:white}}.local,body.relative .world{{display:none}}body.relative .local{{display:table-cell}}
figcaption,footer{{font-size:13px;overflow-wrap:anywhere}}footer{{border-top:1px solid #c2d0d8;padding-top:16px}}header{{border-bottom:1px solid #aebec7;padding-bottom:13px}}
@media(max-width:860px){{.grid{{display:block}}figure{{position:static}}svg{{height:40vh}}.sheet{{margin-top:16px}}}}
@media print{{.grid{{display:block}}figure{{position:static}}.sheet{{max-height:none;overflow:visible}}button{{display:none}}}}
</style><main><header><small>MINECHIP　/　WEAVE 4</small><span class="mono">JAVA 26.4　·　CLOSED × 2</span></header>
<h1>{title}　共面引脚图</h1>
<nav><div class="sub">{len(rows)} 个端口　·　世界坐标 Y = {data["y"]}　·　{dx} × {dy} × {dz} 格</div>
<div><button aria-pressed="true" id="absolute">世界坐标</button> <button aria-pressed="false" id="relative">相对坐标</button></div></nav>
<div class="grid"><figure>
<svg viewBox="{-5*pitch} {-7*pitch} {width+10*pitch} {depth+14*pitch}" xmlns="http://www.w3.org/2000/svg" aria-label="引脚坐标俯视投影">
<rect x="0" y="0" width="{dx}" height="{dz}" fill="#f1f6f8" stroke="#9cb1bc" stroke-width="{.2*pitch}"/>
<g stroke="#cfdee5" stroke-width="{.13*pitch}">{xs}{zs}</g>
<text x="0" y="{-2*pitch}" fill="#486576" font-size="{2.8*pitch}">N　↑　　　　　+X　→</text>
<text x="0" y="{dz+4*pitch}" fill="#486576" font-size="{2.8*pitch}">+Z　↓　　　　　16 × 16</text>
{border}{"".join(pins)}
<circle id="focus" r="{2*dot}" visibility="hidden" fill="none" stroke="#163241" stroke-width="{.35*dot}" pointer-events="none"/>
</svg><div class="legend">{labels}</div><div class="detail" aria-live="polite" id="desc"></div>
<figcaption>选中端口或表格行查看位置。网格按世界区块对齐，边线为成品投影范围。{caption}</figcaption>
</figure><div class="sheet"><table><thead><tr><th>端口</th><th>用途</th><th class="world">世界 X　Y　Z</th><th class="local">相对 X　Y　Z</th><th>延时 RT</th><th>变化 RT</th></tr></thead>
<tbody>{"".join(table)}</tbody></table></div></div>
<footer>相对坐标以包围盒最小角 ({", ".join(map(str, offsets))}) 为原点。延时变化相对同一裸片，负值表示缩短。<br>
裸片 {data["bare"]["blocks"]:,} 块　·　封装 {data["finished"]["blocks"]:,} 块，其中框架 {data["frame"]:,} 块。<br>
签核 SHA-256　<span class="mono">{data["signoff"]}</span></footer></main>
<script>
const d=document,focusRing=d.querySelector('#focus'),info=d.querySelector('#desc');
let active='1';
function show(i){{
  active=i;
  const row=d.getElementById('p'+i),target=d.querySelector('a[data-id="'+i+'"] circle');
  d.querySelectorAll('.active').forEach(x=>x.classList.remove('active'));
  row.classList.add('active');target.parentElement.classList.add('active');
  for(const a of ['cx','cy'])focusRing.setAttribute(a,target.getAttribute(a));
  focusRing.setAttribute('visibility','visible');
  info.textContent=row.cells[0].textContent+'　'+row.cells[d.body.classList.contains('relative')?3:2].textContent+'　'+row.cells[4].textContent+' RT';
}}
d.querySelectorAll('[data-id]').forEach(o=>{{for(const event of ['pointerenter','focus','click'])o.addEventListener(event,()=>show(o.dataset.id))}});
for(const key of ['absolute','relative'])d.getElementById(key).onclick=()=>{{
  d.body.classList.toggle('relative',key==='relative');
  for(const n of ['absolute','relative'])d.getElementById(n).setAttribute('aria-pressed',n===key);
  show(active);
}};
show('1');
</script></html>"""


def make(folder, project=None):
    folder = Path(folder)
    replay = project is None
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
        for name in FILES:
            shutil.copyfile(Path(project) / name, folder / name)
    data = read(folder)
    page = render(data).encode("utf8")
    path = folder / "index.html"
    if not replay:
        path.write_bytes(page)
    require(page == path.read_bytes(), "changed pin guide")
    data["html_sha256"] = digest(path)
    return io.freeze(folder / "contacts.json", data, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--project", type=Path)
    args = parser.parse_args(argv)
    info = make(args.folder, args.project)
    print("PASS", len(info["contacts"]), "pins in Y", info["y"])


if __name__ == "__main__":
    main()
