"""Characterize placed Weave 3 cells with real pads and independent proof.

Every area, materials count and propagation path belongs to a complete test
fixture. The measurements are not intrinsic delays or hard-macro abstracts.
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import itertools
import json
import math
import sys
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from .. import closure, formal, inspector, lvs, optimize, padcheck, patterns, redproof, weave

from minechip.paths import ROOT

DEFAULT = ROOT / "build/pdk/cells"
FORMAT = "rededa/cellbook-1"
FAMILIES = {
    "interconnect": "互连",
    "primitive": "基本门",
    "compound": "复合逻辑",
    "register": "寄存器",
    "oscillator": "时钟源",
}


def _check(ok, why):
    if not ok:
        raise ValueError(f"cellbook: {why}")


def _json(obj):
    return (
        json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)
        + "\n"
    )


def _plain(obj):
    return json.loads(json.dumps(obj))


def _read(path):
    return redproof._read(path)


def _put(path, text):
    path.write_text(text, encoding="utf8", newline="\n")


@dataclass(frozen=True)
class Spec:
    name: str
    family: str
    title: str
    inputs: tuple
    outputs: tuple
    equation: str
    body: str
    io: str = "pads"
    topology: str = "auto"

    @property
    def top(self):
        return "wv_" + self.name.lower()

    @property
    def clocked(self):
        return self.family in ("register", "oscillator")

    @property
    def rtl(self):
        inputs = (*self.inputs, *(["clk"] if self.clocked else []))
        out = "reg" if self.clocked else "wire"
        return (
            f"module {self.top} (\n    input wire {', '.join(inputs)},\n"
            f"    output {out} {', '.join(self.outputs)}\n);\n"
            f"    {self.body}\nendmodule\n"
        )

    def function(self, pins, state):
        """Specification independent of the HDL text and of both compilers."""
        n = self.name
        if self.clocked:
            q = state["q"]
            if n in ("CLK_DIV2","TFF_BULB"):
                d = 1 - q
            elif n=="TFFE_BULB":
                d = 1 - q if pins["en"] else q
            elif n in ("DFFE","DFFE_BULB"):
                d = pins["d"] if pins["en"] else q
            elif n == "DFFR":
                d = 0 if pins["reset"] else pins["d"]
            else:
                d = pins["d"]
            return {"q": q}, {"q": d}
        a = list(pins.values())
        if n in ("HA", "FA"):
            value = sum(a)
            return {"sum": value & 1, "cout": value >> 1}, {}
        if n in ("BUF", "RAIL_BUF"):
            y = a[0]
        elif n == "INV":
            y = 1 - a[0]
        elif n.startswith("AND"):
            y = all(a)
        elif n.startswith("NAND"):
            y = not all(a)
        elif n == "OR2":
            y = any(a)
        elif n == "NOR2":
            y = not any(a)
        elif n == "GT1":
            y = a[0] > a[1]
        elif n == "XOR2":
            y = sum(a) == 1
        elif n == "XNOR2":
            y = a[0] == a[1]
        elif n == "AOI21":
            y = not ((a[0] and a[1]) or a[2])
        elif n == "OAI21":
            y = not ((a[0] or a[1]) and a[2])
        elif n == "MUX2":
            y = a[a[2]]
        else:
            raise ValueError(n)
        return {"y": int(y)}, {}


def specifications(fanin=6):
    """The width of the variable-fanin family is taken from the actual PDK."""
    _check(type(fanin) is int and 2 <= fanin <= 8, "unsupported fan-in")
    buf = Spec(
        "BUF", "interconnect", "同相缓冲", ("a",), ("y",), "y = a", "assign y = a;"
    )
    yield buf
    yield Spec(
        "RAIL_BUF",
        "interconnect",
        "铁轨边沿接收",
        buf.inputs,
        buf.outputs,
        buf.equation,
        buf.body,
        "rail",
        "grid",
    )
    yield Spec("INV", "primitive", "反相器", ("a",), ("y",), "y = ¬a", "assign y = ~a;")
    for n in range(2, fanin + 1):
        names = tuple("abcdefgh"[:n])
        body = " & ".join(names)
        logical = " ∧ ".join(names)
        yield Spec(
            "AND" + str(n),
            "primitive",
            f"{n} 输入与门",
            names,
            ("y",),
            "y = " + logical,
            f"assign y = {body};",
        )
        yield Spec(
            "NAND" + str(n),
            "primitive",
            f"{n} 输入与非门",
            names,
            ("y",),
            f"y = ¬({logical})",
            f"assign y = ~({body});",
        )
    for name, title, args, eq, expr in [
        ("OR2", "或门", "a b", "a ∨ b", "a | b"),
        ("NOR2", "或非门", "a b", "¬(a ∨ b)", "~(a | b)"),
        ("XOR2", "异或门", "a b", "a ⊕ b", "a ^ b"),
        ("XNOR2", "同或门", "a b", "¬(a ⊕ b)", "~(a ^ b)"),
        ("AOI21", "与或非门", "a b c", "¬((a ∧ b) ∨ c)", "~((a & b) | c)"),
        ("OAI21", "或与非门", "a b c", "¬((a ∨ b) ∧ c)", "~((a | b) & c)"),
        ("MUX2", "二选一", "d0 d1 sel", "sel ? d1 : d0", "sel ? d1 : d0"),
    ]:
        yield Spec(
            name,
            "compound",
            title,
            tuple(args.split()),
            ("y",),
            "y = " + eq,
            f"assign y = {expr};",
        )
    yield Spec(
        "HA",
        "compound",
        "半加器",
        ("a", "b"),
        ("sum", "cout"),
        "2 × cout + sum = a + b",
        "assign sum = a ^ b;\n    assign cout = a & b;",
    )
    yield Spec(
        "FA",
        "compound",
        "全加器",
        ("a", "b", "cin"),
        ("sum", "cout"),
        "2 × cout + sum = a + b + cin",
        "wire ab = a ^ b;\n    assign sum = ab ^ cin;\n    assign cout = (a & b) | (cin & ab);",
    )
    for name, title, signals, eq, statement, topology in [
        ("DFF", "上升沿触发器", "d", "d", "q <= d;", "grid"),
        ("DFF_WALL", "墙体返回触发器", "d", "d", "q <= d;", "grid"),
        ("DFFE", "带使能触发器", "d en", "en ? d : q", "if (en) q <= d;", "auto"),
        (
            "DFFR",
            "同步复位触发器",
            "d reset",
            "reset ? 0 : d",
            "if (reset) q <= 1'b0; else q <= d;",
            "auto",
        ),
        ("CLK_DIV2", "门控环振与二分频", "", "¬q", "q <= ~q;", "grid"),
    ]:
        yield Spec(
            name,
            "oscillator" if name == "CLK_DIV2" else "register",
            title,
            tuple(signals.split()),
            ("q",),
            "q⁺ = " + eq,
            "always @(posedge clk) " + statement,
            topology=topology,
        )


def _selection(tech, cells):
    specs = list(specifications(tech["fanin"]))
    if cells is None:
        return specs
    names = [s.upper() for s in ([cells] if isinstance(cells, str) else list(cells))]
    _check(len(names) == len(set(names)) and names, "expected distinct cell names")
    # Keep the standard 27-member selection compatible with archived books.
    if "GT1" in names:
        specs.append(Spec("GT1", "compound", "单比特大于", ("a", "b"), ("y",),
                          "y = a > b", "assign y = a > b;"))
    for name,pins,equation,assignment in (
        ("TFF",(),"¬q","q <= ~q;"),
        ("TFFE",("en",),"q ⊕ en","if (en) q <= ~q;"),
        ("DFF",("d",),"d","q <= d;"),
        ("DFFE",("d","en"),"en ? d : q","if (en) q <= d;"),
    ):
        if name+"_BULB" in names:
            specs.append(Spec(name+"_BULB","register","铜灯 "+name,pins,("q",),
                              "q′ = "+equation,"always @(posedge clk) "+assignment))
    unknown = set(names) - {s.name for s in specs}
    _check(not unknown, "unknown cells " + ", ".join(sorted(unknown)))
    return [s for s in specs if s.name in names]


def _options(spec, *, native=False):
    return optimize.Options(
        base=72,
        io=spec.io,
        topology=spec.topology,
        mapper="bulb" if spec.name.endswith("_BULB") else
               "compound" if native and spec.family == "compound" else "factor",
        objective="compact",
        effort="fast",
        seed=17,
        clock_source="ring" if spec.family == "oscillator" else "external",
        clock_span=7 if spec.name == "DFF_WALL" else None,
    )


def _fabricate(dest, spec, process, timeout_ms, proof_engine="yosys-z3"):
    _check(not dest.exists(), f"{dest.name} exists, use a fresh output directory")
    source = dest / "rtl" / (spec.top + ".sv")
    source.parent.mkdir(parents=True)
    _put(source, spec.rtl)
    weave.compile_chip(
        [source],
        spec.top,
        dest,
        _options(spec, native=proof_engine == "redproof-native"),
        process=process,
        macro="logic",
        display=False,
        timeout_ms=timeout_ms,
        power_on=True,
        frontend="native" if proof_engine == "redproof-native" else "slang",
        proof_engine=proof_engine,
    )
    result = closure.certify(dest)
    _check(
        result["status"] == "LAYOUT_PROVED",
        f"fixture failed physical signoff for {spec.name}",
    )
    inspector.render(dest)


def _truth(spec, dest, physical):
    states = ["q"] if spec.clocked else []
    plan = SimpleNamespace(
        inputs=list(spec.inputs),
        outputs=list(spec.outputs),
        clock="clk" if states else None,
        state=dict.fromkeys(states),
    )
    oracle = patterns.Oracle(dest, spec.top, plan)
    rows = []
    for values in itertools.product((0, 1), repeat=len(spec.inputs) + len(states)):
        split = len(spec.inputs)
        inputs = dict(zip(spec.inputs, values[:split], strict=True))
        q = dict(zip(states, values[split:], strict=True))
        outputs, d = spec.function(inputs, q)
        red = physical.values(inputs, q)
        raw = "".join(str(v) for v in values)
        golden = oracle.step(raw[:split], raw[split:])

        def decode(group):
            return "".join(str(v) for v in group.values())

        _check(
            red == {"outputs": outputs, "next": d}
            and golden == (decode(outputs), decode(d)),
            f"{spec.name} truth mismatch at {raw}",
        )
        rows.append({"inputs": inputs, "state": q, "outputs": outputs, "next": d})
    return rows


def _sensitivity(rows, src, dst):
    """Count each pair once while the other inputs and current state stay fixed."""
    kind, name = src
    role, target = dst
    if kind == "clock" or role not in ("output", "d"):
        return "clock", None
    group = "inputs" if kind == "input" else "state"
    port = "outputs" if role == "output" else "next"
    table = {}
    for r in rows:
        key = tuple(
            v
            for section in ("inputs", "state")
            for k, v in sorted(r[section].items())
            if (section, k) != (group, name)
        )
        table.setdefault(key, {})[r[group][name]] = r[port][target]
    signs = [s[1] - s[0] for s in table.values() if s[1] != s[0]]
    label = (
        "none"
        if not signs
        else "mixed"
        if len(set(signs)) > 1
        else "positive"
        if signs[0] > 0
        else "negative"
    )
    return label, len(signs)


def _arcs(e, rows):
    """Longest extracted path per source/endpoint, with state cuts at physical Q."""
    reached = {}
    by_q = {r["q"]: name for name, r in e.reg.items()}
    for p in e.order:
        if p in e.inputs:
            name = e.inputs[p]
            reached[p] = {
                ("clock" if name == e.clock else "input", name): (
                    e.delay.get(p, 0),
                    (p,),
                )
            }
        elif p in by_q:
            reached[p] = {("state", by_q[p]): (0, (p,))}
        else:
            paths = {}
            for parent in e.inputs_by_device[p]:
                for src, (delay, seq) in reached[parent].items():
                    cand = (delay + e.delay.get(p, 0), (*seq, p))
                    if src not in paths or paths[src] < cand:
                        paths[src] = cand
            reached[p] = paths
    arcs = []

    def record(src, dst, rt, points):
        start_rt = e.arr[points[0]] if src[0] == "state" else 0
        sense, pairs = _sensitivity(rows, src, dst)
        details = [
            [*p, e.kind(p), 0 if i == 0 and src[0] == "state" else e.delay.get(p, 0)]
            for i, p in enumerate(points)
        ]
        _check(sum(v[4] for v in details) == rt, "arc sum mismatch")
        _check(rt + start_rt <= e.arr[points[-1]], "path exceeds extracted arrival")
        arcs.append(
            {
                "source": src[1],
                "from_role": src[0],
                "target": dst[1],
                "to_role": dst[0],
                "path_rt": rt,
                "launch_rt": start_rt,
                "arrival_rt": rt + start_rt,
                "sense": sense,
                "sensitive_pairs": pairs,
                "path": details,
            }
        )

    def emit(dst, pos):
        for src, (rt, points) in sorted(reached[pos].items()):
            record(src, dst, rt, points)

    for name, pos in e.outputs.items():
        emit(("output", name), pos)
    for name, r in e.reg.items():
        if r.get("storage")=="copper_bulb":
            if "mask" in r:
                emit(("d",name),r["mask"])
                emit(("master_lock",name),r["lock_driver"])
            else:
                record(("state",name),("d",name),0,(r["q"],))
            rt,points=reached[r["gate"]]["clock",e.clock]
            _check(rt==r["gate_rt"]==e.arr[r["q"]],"copper capture timing mismatch")
            record(("clock",e.clock),("state",name),rt,(*points,r["q"]))
            continue
        emit(("d", name), r["d"])
        if r.get("storage") == "locked_repeater":
            # A DFFE samples a single side lock. Trace the data qualifier
            # through this lock as an input to the next-state function,
            # and the pulse itself as the clock launch path.
            lock = e.locks[r["slave"]]
            for src, (rt, points) in sorted(reached[lock].items()):
                role = "slave_lock" if src[0] == "clock" else "d"
                record(src, (role, name), rt, points)
                if src[0] == "clock":
                    _check(rt == r["close_rt"], "write aperture close mismatch")
                    record(src, ("state", name), rt + e.delay[r["q"]], (*points, r["q"]))
            continue
        for role in ("master", "slave"):
            emit((role + "_lock", name), e.locks[r[role]])
        lock = e.locks[r["slave"]]
        rt, points = reached[lock]["clock", e.clock]
        _check(
            rt == r["slave_rt"] and e.arr[r["q"]] == rt + e.delay[r["q"]],
            "clock launch mismatch",
        )
        record(
            ("clock", e.clock), ("state", name), rt + e.delay[r["q"]], (*points, r["q"])
        )
    return arcs


def _characterize(dest, spec, tech):
    layout = _read(dest / "layout.json")
    report = _read(dest / "report.json")
    proof = _read(dest / "formal/equivalence.json")
    proof_engine = formal.engine_for(proof)
    status = _read(dest / "closure.json")
    signoff = _read(dest / "signoff.json")
    _check(
        proof["status"] == "PROVED"
        and report["formal"] == proof
        and report["game"]["status"] == "NOT_RUN"
        and status["status"] == "LAYOUT_PROVED"
        and status["signoff_sha256"] == closure.digest(dest / "signoff.json")
        and signoff["drc"] == signoff["lvs"] == signoff["timing"]["status"] == "PASS",
        f"{spec.name} requires offline physical signoff",
    )
    _check(
        _read(dest / "process.json") == tech
        and layout["top"] == spec.top
        and (dest / "input.sv").read_bytes() == spec.rtl.encode()
        and (dest / "rtl" / (spec.top + ".sv")).read_bytes() == spec.rtl.encode(),
        "different process or cell RTL",
    )
    extractor = lvs.Extractor(layout)
    physical = extractor.extract()
    stats = physical.stats
    _check(
        _plain(physical.graph) == _read(dest / "physical.json"),
        "physical graph mismatch",
    )
    for key, value in _plain(stats).items():
        _check(report[key] == value, f"extracted {key} differs from report")
    pins = padcheck.verify(layout, physical)
    _check(
        pins["status"] == "PASS" and not pins["nc"], f"{spec.name} needs connected pins"
    )
    _check(
        pins["contacts"]
        == len(spec.inputs)
        + len(spec.outputs)
        + int(spec.clocked)
        + int(spec.family == "oscillator"),
        f"{spec.name} contact count",
    )
    mapped = _read(dest / "netlist.json")["cells"]
    mix = Counter(v["op"] for v in mapped.values())
    fixed = report["core"]["mapper"] == "compound"
    if fixed:
        _check(spec.family == "compound" and mix == {spec.name: 1}
               and report["core"].get("compound") == spec.name
               and report["core"]["topology"] == "fixed", "compound identity mismatch")
    if report["core"]["mapper"]=="bulb":
        family=spec.name.removesuffix("_BULB")
        _check(spec.name.endswith("_BULB") and mix=={family:1}
               and report["core"]["storage"]==family and extractor.bulb_reads,"wrong copper storage identity")
        fixed=True
    if spec.family == "primitive":
        expected = spec.name.rstrip("0123456789")
        _check(
            len(mapped) == 1
            and mix[expected] == 1
            and len(next(iter(mapped.values()))["pins"]) == len(spec.inputs),
            f"{spec.name} is not a single mapped primitive",
        )
    mats = Counter(lvs.parse(b)[0] for b in extractor.b.values())
    _check(
        dict(mats) == stats["materials"] and not mats["redstone_wire"],
        "powder or bad material count",
    )
    points = set(extractor.b)
    extent = [max(a) - min(a) + 1 for a in zip(*points, strict=True)]
    _check(
        layout["size"] == extent
        and math.prod(extent) == report["volume"]
        and extent[0] * extent[2] == report["area"]
        and len(points) == report["blocks"],
        "bad fixture measurements",
    )
    truth = _truth(spec, dest, physical)
    arcs = _arcs(extractor, truth)
    _check(
        arcs and all(arc["arrival_rt"] <= stats["delay_rt"] for arc in arcs),
        "path outside fixture bound",
    )
    for role, names in (("output", spec.outputs), ("d", ["q"] if spec.clocked else [])):
        for name in names:
            _check(
                any(a["to_role"] == role and a["target"] == name for a in arcs),
                f"{spec.name} missing path to {name}",
            )
    if spec.family == "oscillator":
        _check(
            stats["cts"]["source"]["period_gt"] == layout["oscillator"]["period_gt"]
            and stats["cts"]["skew_rt"] == 0
            and pins["run"] == 1,
            "invalid clock source fixture",
        )
    return _plain(
        {
            "name": spec.name,
            "top": spec.top,
            "title": spec.title,
            "family": spec.family,
            "equation": spec.equation,
            "kind": "fixed_cell" if fixed else "placed_fixture",
            "hard_macro": fixed,
            **({"proof_engine": proof_engine} if proof_engine != "yosys-z3" else {}),
            "independent_proof": proof["status"],
            "game": "NOT_RUN",
            "inputs": spec.inputs,
            "outputs": spec.outputs,
            "state": ["q"] if spec.clocked else [],
            "clock": layout["clock"],
            "pads": pins["pins"],
            "interface": layout.get("oscillator"),
            "events": layout["events"],
            "registers": layout["registers"],
            "geometry": {
                "low": layout["low"],
                "high": layout["high"],
                "size": extent,
                "core": signoff["core"],
                "area": report["area"],
                "volume": report["volume"],
                "blocks": len(points),
                "occupied_xz": len({(x, z) for x, y, z in points}),
                "active_devices": stats["devices"],
                "routing_stages": report["stages"],
                "vias": report["vias"],
            },
            "mapping": {
                "mapper": report["core"]["mapper"],
                "topology": report["core"]["topology"],
                "io": spec.io,
                "gate_counts": dict(mix),
                "logic_cells": mapped,
                "placements": layout["cells"],
            },
            "bom": dict(mats),
            "truth": truth,
            "timing": {
                "scope": "placed fixture including pads, routes, level restoration and register returns",
                "delay_rt": stats["delay_rt"],
                "settle_gt": stats["settle_gt"],
                "sample_gt": report["period_gt"],
                "critical_path": stats["critical_path"],
                "clock_tree": stats["cts"],
                "clock_paths": stats["clock_paths"],
                "arcs": arcs,
            },
            "signoff": {
                "drc": "PASS",
                "lvs": "PASS",
                "pads": pins["status"],
                "timing": signoff["timing"],
                "formal": {
                    k: proof[k]
                    for k in (
                        "status",
                        "scope",
                        "checked_bits",
                        "assumptions",
                        "rtl_sha256",
                        "miter_sha256",
                        "physical_graph_sha256",
                        "reference_json_sha256",
                        "reference",
                        "solver",
                    )
                },
            },
        }
    )


# Section drawings are generated from the electrical voxel file. A cuboid for
# every rock and a small glyph for each device preserve the real X/Y/Z site.
_COLORS = {
    "blue": "#385ecc",
    "cyan": "#138995",
    "lime": "#82bf3c",
    "orange": "#eb8132",
    "yellow": "#f0c532",
    "red": "#c64139",
    "magenta": "#be50a1",
    "observer": "#657078",
    "deepslate_brick_wall": "#596066",
    "polished_deepslate": "#414c55",
    "iron_trapdoor": "#a1a9af",
    "redstone_lamp": "#d99a49",
    "waxed_copper_bulb": "#c4733f",
}


def _paint(color, amount):
    return "#" + "".join(
        f"{int(int(color[i : i + 2], 16) * amount):02x}" for i in (1, 3, 5)
    )


def _projection(x, y, z):
    return (x - z) * 16, -(x + z) * 8 - y * 16


def _box(color, *, x=0, y=0, z=0, w=1, h=1, d=1):
    def point(a, b, c):
        u, v = _projection(x + a * w / 2, y + b * h / 2, z + c * d / 2)
        return f"{u:.2f},{v:.2f}"

    a = point(-1, 1, -1)
    b = point(1, 1, -1)
    c = point(1, 1, 1)
    f = point(-1, 1, 1)
    j = point(-1, -1, -1)
    k = point(1, -1, -1)
    m = point(-1, -1, 1)
    return "".join(
        f'<path fill="{_paint(color, factor)}" d="M{" ".join(path)}Z"/>'
        for factor, path in [
            (1, (a, b, c, f)),
            (0.69, (a, b, k, j)),
            (0.85, (f, a, j, m)),
        ]
    )


def _symbol(block):
    kind, props = lvs.parse(block)
    dx, _, dz = lvs.SIDE.get(props.get("facing"), (1, 0, 0))
    if kind in lvs.DIODES:
        pieces = [_box("#d6d9cf", w=0.98, h=0.16, d=0.98, y=-0.42)]
        for offset, side in (
            [(0.28, 0), (-0.24, 0)]
            if kind == "repeater"
            else [(0.25, -0.2), (0.25, 0.2), (-0.25, 0)]
        ):
            x, z = dx * offset - dz * side, dz * offset + dx * side
            pieces.append(_box("#97392b", x=x, y=-0.25, z=z, w=0.12, h=0.25, d=0.12))
            pieces.append(_box("#ed543b", x=x, y=-0.09, z=z, w=0.2, h=0.12, d=0.2))
        return "".join(pieces)
    if kind in lvs.TORCH:
        wall = kind == "redstone_wall_torch"
        x, z = (-dx * 0.23, -dz * 0.23) if wall else (0, 0)
        return (
            _box("#a27249", x=x, y=-0.22, z=z, w=0.13, h=0.57, d=0.13)
            + _box("#d7422d", x=x, y=0.12, z=z, w=0.31, h=0.24, d=0.31)
            + _box("#ffb75d", x=x, y=0.265, z=z, w=0.18, h=0.06, d=0.18)
        )
    if kind == "lever":
        return _box(
            "#7e898b",
            x=-dx * 0.3,
            z=-dz * 0.3,
            w=0.58 if dz else 0.34,
            d=0.58 if dx else 0.34,
            h=0.55,
        ) + _box(
            "#bd8852",
            x=dx * 0.02,
            z=dz * 0.02,
            w=0.18 if dz else 0.54,
            d=0.18 if dx else 0.54,
            h=0.2,
        )
    if kind == "powered_rail":
        return (
            _box("#725948", h=0.08, y=-0.46)
            + _box("#dfb849", z=-0.26, h=0.08, d=0.14, y=-0.38)
            + _box("#dfb849", z=0.26, h=0.08, d=0.14, y=-0.38)
            + _box("#be3c37", h=0.07, d=0.12, y=-0.38)
        )
    if kind == "iron_trapdoor":
        return _box(_COLORS[kind], h=0.18, y=-0.41)
    if kind == "deepslate_brick_wall":
        return _box(_COLORS[kind], w=0.58, d=0.58)
    if kind in ("redstone_lamp", "waxed_copper_bulb"):
        fill = _COLORS[kind]
        return (
            _box("#855439")
            + _box(fill, y=0.505, h=0.03, w=0.76, d=0.76)
            + _box(fill, x=-0.505, w=0.03, h=0.76, d=0.76)
            + _box(fill, z=-0.505, d=0.03, h=0.76, w=0.76)
            + _box("#ffcf78", y=0.53, h=0.035, w=0.39, d=0.39)
        )
    if kind == "observer":
        return (
            _box(_COLORS[kind])
            + _box("#a4acaf", h=0.04, y=0.51, w=0.67, d=0.67)
            + _box("#363c40", h=0.08, w=0.22, d=0.22, y=0.53)
        )
    color = _COLORS.get(kind, _COLORS.get(kind.split("_")[0], "#a0a7aa"))
    shape = _box(color)
    return '<g opacity=".46">' + shape + "</g>" if lvs.glass(kind) else shape


def _svg(spec, layout):
    blocks = lvs.layout_blocks(layout)
    symbols = {k: f"v{i}" for i, k in enumerate(sorted(set(blocks.values())))}
    xy = {pos: _projection(*pos) for pos in blocks}
    x, y = zip(*xy.values(), strict=True)
    x0, x1 = min(x) - 18, max(x) + 18
    y0, y1 = min(y) - 20, max(y) + 20
    height = max(y1 - y0, 120)
    font = max(10, min(24, height / 22))
    margin = max(42, font * 4.5)
    width = x1 - x0 + 2 * margin
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0 - margin} {y0 - 6} {width} {height + 12}" role="img" aria-labelledby="t">',
        f'<title id="t">{spec.name} · {spec.title} · {len(blocks)} 方块</title>',
        "<defs>",
    ]
    for raw, key in symbols.items():
        out.append(
            f'<g id="{key}" stroke="#1a2d34" stroke-opacity=".33" stroke-width=".54" stroke-linejoin="round">{_symbol(raw)}</g>'
        )
    out.append("</defs>")
    for p in sorted(blocks, key=lambda v: (v[1] - v[0] - v[2], v[1], v[0], v[2])):
        u, v = xy[p]
        label = html.escape(f"{p} {blocks[p]}")
        out.append(
            f'<g data-y="{p[1]}"><title>{label}</title><use href="#{symbols[blocks[p]]}" x="{u}" y="{v}"/></g>'
        )
    for side in (-1, 1):
        pins = [
            p for p in layout["pads"] if (1 if p["kind"] == "output" else -1) == side
        ]
        pins.sort(key=lambda p: xy[tuple(p["contact"])][1])
        ys = []
        spacing = font * 1.5
        for i, p in enumerate(pins):
            _, v = xy[tuple(p["contact"])]
            high = y0 + height - font * 0.6 - (len(pins) - 1 - i) * spacing
            low = ys[-1] + spacing if ys else y0 + font * 0.6
            ys.append(min(high, max(low, v)))
        for p, ty in zip(pins, ys, strict=True):
            u, v = xy[tuple(p["contact"])]
            tx = x0 - font * 0.8 if side < 0 else x1 + font * 0.8
            anchor = "end" if side < 0 else "start"
            text = html.escape(p["name"])
            out.append(
                f'<path stroke="#5b6468" stroke-width=".85" fill="none" d="M{u} {v} L{tx - side * font * 0.7} {ty} H{tx}"/>'
                f'<circle cx="{u}" cy="{v}" r="2.25" fill="#233535" stroke="white" stroke-width=".85"/>'
                f'<text x="{tx + side * font * 0.28}" y="{ty + font * 0.32}" text-anchor="{anchor}" font-size="{font}" font-weight="600" font-family="Consolas,monospace" fill="#263333">{text}</text>'
            )
    return "\n".join([*out, "</svg>", ""])


def _csv(header, rows):
    s = io.StringIO(newline="")
    writer = csv.writer(s, lineterminator="\n")
    writer.writerow(header.split(","))
    writer.writerows(rows)
    return s.getvalue()


def _text_bits(row, field, names):
    return "".join(str(row[field][key]) for key in names)


def _tables(book):
    records = book["cells"]
    basic = []
    pins = []
    materials = []
    timing = []
    truth = []
    for c in records:
        name = c["name"]
        g, t = c["geometry"], c["timing"]
        basic.append(
            [
                name,
                c["family"],
                c["top"],
                c["mapping"]["topology"],
                *g["size"],
                g["area"],
                g["volume"],
                g["blocks"],
                g["occupied_xz"],
                g["active_devices"],
                len(c["pads"]),
                t["delay_rt"],
                t["settle_gt"],
                t["sample_gt"],
                (t["clock_tree"].get("source") or {}).get("period_gt", ""),
                c["independent_proof"],
                c["game"],
                f"{name}/index.html",
            ]
        )
        for pin in c["pads"]:
            pins.append(
                [
                    name,
                    pin["name"],
                    pin["kind"],
                    pin["facing"],
                    *pin["contact"],
                    *pin["socket"],
                    pin["material"],
                    pin["connection"],
                    len(pin["drivers"]),
                    len(pin["loads"]),
                ]
            )
        for kind, n in sorted(c["bom"].items()):
            materials.append([name, kind, n])
        for arc in t["arcs"]:
            timing.append(
                [
                    name,
                    *[
                        arc[k]
                        for k in (
                            "from_role",
                            "source",
                            "to_role",
                            "target",
                            "path_rt",
                            "launch_rt",
                            "arrival_rt",
                            "sense",
                            "sensitive_pairs",
                        )
                    ],
                    len(arc["path"]),
                ]
            )
        for row in c["truth"]:
            truth.append(
                [
                    name,
                    " ".join(c["inputs"]),
                    _text_bits(row, "inputs", c["inputs"]),
                    " ".join(c["state"]),
                    _text_bits(row, "state", c["state"]),
                    " ".join(c["outputs"]),
                    _text_bits(row, "outputs", c["outputs"]),
                    _text_bits(row, "next", c["state"]),
                ]
            )
    return {
        "cells.csv": _csv(
            "name,family,top,topology,sx,sy,sz,area_xz,volume,blocks,occupied_xz,devices,contacts,delay_rt,settle_gt,sample_gt,source_period_gt,proof,game,viewer",
            basic,
        ),
        "pins.csv": _csv(
            "cell,pin,kind,facing,x,y,z,socket_x,socket_y,socket_z,material,connection,drivers,loads",
            pins,
        ),
        "bom.csv": _csv("cell,block,count", materials),
        "arcs.csv": _csv(
            "cell,from_role,source,to_role,target,path_rt,launch_rt,arrival_rt,sense,sensitive_pairs,vertices",
            timing,
        ),
        "truth.csv": _csv(
            "cell,input_order,inputs,state_order,state,output_order,outputs,next", truth
        ),
    }


def _book(tech, cells):
    return {
        "format": FORMAT,
        "process": tech,
        "families": FAMILIES,
        "units": {
            "position": "block: X Y Z",
            "area": "block^2: XZ",
            "volume": "block^3",
            "gt_per_rt": 2,
        },
        "scope": "placed offline fixtures with contact hardware. No intrinsic electrical data or Minecraft trial.",
        "totals": {
            "cells": len(cells),
            "truth_rows": sum(len(c["truth"]) for c in cells),
            "arcs": sum(len(c["timing"]["arcs"]) for c in cells),
            "contacts": sum(len(c["pads"]) for c in cells),
            "proved": sum(c["independent_proof"] == "PROVED" for c in cells),
            "dust": sum(c["bom"].get("redstone_wire", 0) for c in cells),
        },
        "cells": cells,
    }


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MineChip · 标准单元图鉴</title>
<style>
/* The left rail and top bar share one ground. The sheet has two data columns
   with a 32px gutter. Below 740px the projection precedes the same tables. */
@font-face{font-family:MineChip;src:url(data:font/woff2;base64,__FONT__) format("woff2");font-weight:400 800}
:root{--ground:#eef2f1;--ink:#212a2b;--soft:#5b6768;--line:#dce3e1;--on:#007262;--sub:#f4f7f6;--rail:230px;--edge:clamp(20px,3vw,46px)}
*{box-sizing:border-box}body{margin:0;background:var(--ground);color:var(--ink);font:14px/1.5 MineChip,"Microsoft YaHei UI","PingFang SC",sans-serif;font-variant-numeric:tabular-nums}
a,button,select,input,summary{color:inherit;font:inherit;cursor:pointer}
button,select,input{background:transparent;border:1px solid var(--line);border-radius:7px}
button:hover,a:hover,summary:hover{color:var(--on)}a{text-decoration:none}button:focus-visible,a:focus-visible,input:focus-visible,summary:focus-visible{outline:2px solid var(--on);outline-offset:2px}
small{font-size:12px;color:var(--soft)}
header{height:48px;display:flex;align-items:center;gap:12px;padding:0 20px 0 16px;font-size:13px}
header b{width:calc(var(--rail) - 28px);font-size:16px;display:flex;gap:9px;align-items:center;flex-shrink:0}
header span{color:var(--soft)}header .wide{margin-left:auto}header details{position:relative;margin-left:6px}
header summary{font-weight:520;list-style:none}summary::-webkit-details-marker{display:none}
.menu{position:absolute;right:0;top:31px;width:188px;border:1px solid var(--line);border-radius:10px;background:white;padding:5px;box-shadow:0 6px 20px #232d2c14;z-index:4}
.menu a{display:block;padding:9px 12px}.menu a:hover{background:var(--sub);border-radius:6px}
aside{position:fixed;top:48px;bottom:0;left:0;width:var(--rail);padding:14px 14px 8px;display:flex;flex-direction:column;gap:14px}
aside input{width:100%;background:white;padding:8px 11px;border-color:#d5ddda;cursor:text}
#list{overflow:auto;scrollbar-width:thin;scrollbar-color:#ced7d5 transparent}
#list h3{font-weight:500;color:var(--soft);font-size:12px;margin:20px 10px 5px}
#list h3:first-child{margin-top:3px}
#list a{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:7px 11px;border-radius:7px;line-height:22px;font-weight:490}
#list a:hover{background:#e6ecea}
#list [aria-current=true]{background:#dce5e2;font-weight:660}#list small{font-weight:420}
main{margin:0 8px 8px var(--rail);height:calc(100dvh - 56px);background:white;border:1px solid var(--line);border-radius:16px;overflow:auto}
.sheet{margin:auto;max-width:1480px;padding:28px var(--edge) 24px}
.bar,.status,.title,.links,.bits,.metrics,.footer,.tabs,.caption{display:flex;align-items:center;gap:12px}
.bar{justify-content:space-between;margin-bottom:24px}
.title{gap:14px;align-items:baseline;flex-wrap:wrap}h1{font-size:28px;letter-spacing:-.025em;font-weight:640;line-height:1.2;margin:0}
.title strong{font-size:17px;font-weight:550}.title small{font-size:13px}
#formula{font-size:15px;line-height:1.5;margin:8px 0 0;color:var(--soft)}
.links{gap:8px;flex-shrink:0}.links a{border:1px solid var(--line);padding:8px 13px;border-radius:8px;font-size:13px}
.links a:last-child{background:var(--ink);color:white;border-color:var(--ink)}.links a:last-child:hover{background:#3b4947}
.grid{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(370px,1fr);gap:32px}
figure{position:relative;margin:0;border-radius:12px;background:#f4f7f6;height:clamp(365px,58vh,640px);overflow:hidden}
figure img{height:100%;width:100%;padding:47px 22px 39px;object-fit:contain;display:block}
.caption{position:absolute;left:19px;right:19px;top:15px;color:var(--soft);font-size:12px;justify-content:space-between}
figcaption{position:absolute;bottom:14px;left:19px;right:19px;color:var(--soft);display:flex;justify-content:space-between;font-size:12px}
.metrics{justify-content:space-between;margin:18px 0 0;gap:10px}
.metrics span{display:block;font-size:13px;color:var(--soft)}
.metrics b{font-size:24px;font-weight:550;letter-spacing:-.025em}.metrics small{margin-left:4px}
.detail{min-width:0}.status{justify-content:space-between;border-bottom:1px solid var(--line);padding-bottom:15px}
.good{color:var(--on);font-weight:580}.status a{color:var(--soft);font-size:13px}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:17px 20px;margin-top:20px}
.facts div{display:grid;gap:4px}.facts b{font-size:16px;font-weight:530}.facts small{font-size:13px}
.tabs{border-bottom:1px solid var(--line);gap:clamp(12px,1.8vw,26px);margin-top:21px}
.tabs button{border:none;border-radius:0;color:var(--soft);padding:10px 0 12px;margin-bottom:-1px;border-bottom:2px solid transparent;white-space:nowrap}
.tabs button[aria-pressed=true]{color:var(--ink);border-color:var(--on);font-weight:600}
.bits{flex-wrap:wrap;gap:6px;padding:15px 0 9px;font-size:13px}
.bits button{background:white;padding:4px 8px}.bits button[aria-pressed=true]{color:#006756;background:#e4f2ec;border-color:#bcded1}
.bits output{display:inline-block;font-weight:590;padding:3px 4px}
.scroll{position:relative;overflow:auto;max-height:clamp(251px,35.5vh,416px);scrollbar-width:thin;overscroll-behavior:contain}
table{width:100%;border-collapse:separate;border-spacing:0;white-space:nowrap;font-size:13px}
th,td{text-align:right;padding:7px 8px;border-bottom:1px solid #e9eeec}
th{position:sticky;top:0;background:white;color:var(--soft);font-size:12px;font-weight:460}
table:not(.truth) :is(td,th):first-child{text-align:left}
.truth td,.truth th{text-align:center}.truth td{font-size:14px;padding-block:6px}
.truth td.out{font-weight:640}.truth tbody tr{cursor:pointer}.truth tbody tr:hover{background:#f3f7f5}.truth tr.hit{background:#e6f3ed}
.hint{color:var(--soft);font-size:13px;line-height:1.6;margin:13px 0 0}
.footer{justify-content:space-between;flex-wrap:wrap;margin-top:25px;padding-top:16px;border-top:1px solid var(--line);font-size:13px;color:var(--soft)}
.footer div{display:flex;gap:14px;flex-wrap:wrap}.footer a{text-decoration:underline;text-decoration-color:#b2c2be;text-underline-offset:4px}
.mobile{display:none}#count{font-size:12px;margin:0 10px;color:var(--soft)}
@media(max-width:1100px){:root{--rail:196px}.grid{gap:20px}header .wide{font-size:12px}.title small{display:none}.metrics b{font-size:21px}}
@media(max-width:940px){aside,.wide{display:none}header b{width:auto}header details{margin-left:auto}main{margin-left:8px}
.mobile{display:block;width:100%;background:var(--sub);padding:9px;margin-bottom:18px}.sheet{padding-top:17px}}
@media(max-width:740px){header span{display:none}.grid{display:block}.bar{align-items:flex-start;flex-wrap:wrap;margin-bottom:16px}
.sheet{padding:15px 16px 22px}.links a{padding:7px 10px}.metrics b{font-size:21px}figure{height:325px}
.detail{margin-top:27px}.status{padding-bottom:11px}.tabs{gap:16px}.hint{font-size:13px}.title{gap:9px}h1{font-size:24px}
figcaption,.caption{left:12px;right:12px}#formula{font-size:13px}.scroll{max-height:340px}.footer{align-items:flex-start}main{height:auto;min-height:calc(100dvh - 56px)}
.facts{gap:13px}.facts b{font-size:15px} .title strong{font-size:16px}}

__MC_SKIN__
body.mc-book #mobile{color:#fff;background:#384349;box-shadow:var(--sink);text-shadow:none}
body.mc-book header .mc-logo{filter:drop-shadow(2px 2px #111518)}
</style><link rel="icon" type="image/svg+xml" href="__MC_ICON__"></head><body class="mc-book">
<header>
<b>__MC_BRAND__</b>
<span>Weave 3</span><span>/</span>标准单元图鉴
<span class="wide" id="scope"></span>
<details><summary>导出数据 ⌄</summary><div class="menu">
<a href="book.json" download>图鉴 JSON</a><a href="cells.csv" download>单元总表 CSV</a>
<a href="pins.csv" download>接点坐标 CSV</a><a href="truth.csv" download>功能真值 CSV</a>
<a href="arcs.csv" download>时序路径 CSV</a><a href="bom.csv" download>方块清单 CSV</a></div></details>
</header>
<aside><input type="search" id="search" placeholder="搜索单元或功能" aria-label="搜索单元或功能">
<nav id="list" aria-label="夹具列表"></nav><div id="count"></div></aside>
<main><div class="sheet">
<select id="mobile" class="mobile" aria-label="切换单元"></select>
<div class="bar"><div><div class="title"><h1 id="name"></h1><strong id="title"></strong><small id="category"></small></div><p id="formula"></p></div>
<div class="links"><a id="source">查看 RTL</a><a id="viewer">三维版图 ↗</a></div></div>
<div class="grid">
<section><figure><div class="caption"><span>实体方块投影</span><a id="svg" download>下载 SVG ↓</a></div>
<img id="image" alt=""><figcaption><span id="dims"></span><span id="topology"></span></figcaption></figure>
<div class="metrics" id="metrics"></div></section>
<section class="detail"><div class="status"><span class="good" id="proof"></span><a id="miter">独立证明 ↗</a></div>
<div class="facts" id="facts"></div>
<div class="tabs" id="tabs"><button>真值表</button><button>接点</button><button>时序</button><button>物料</button></div>
<div id="panel"></div>
</section></div>
<div class="footer"><span>离线表征包含引脚、布线和支持方块。实际设计需重新提取时延。</span>
<div><a id="cell">单元 JSON</a><a id="floor">平面图</a><a id="smt" download>SMT 查询</a></div></div>
</div></main>
<script type="application/json" id="data">__BOOK__</script>
<script>
const book=JSON.parse(document.getElementById("data").textContent),cells=book.cells,$=id=>document.getElementById(id);
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const num=n=>n.toLocaleString('en-US'),axis=p=>p.join(', '),write=(id,v)=>$(id).textContent=v;
const role={input:'输入',clock:'时钟',output:'输出',run:'运行',state:'Q',d:'D',slave_lock:'从锁',master_lock:'主锁'};
const sense={negative:'负单调',positive:'正单调',mixed:'双向',clock:'时钟',none:'无影响'};
const side={west:'西',south:'南',north:'北',east:'东'};
let active=null,mode=0,chosen=0;
function list(){
 const q=$("search").value.trim().toLowerCase();
 let found=0,str='';
 for (const [k,v] of Object.entries(book.families)){
  const rows=cells.filter(c=>c.family===k&&[c.name,c.title,v].join(' ').toLowerCase().includes(q));
  if(!rows.length)continue;
  found+=rows.length;
  str+='<h3>'+v+'</h3>'+rows.map(c=>`<a href="#${c.name}" aria-current="${c===active}"><span>${c.name}</span><small>${c.timing.delay_rt} RT</small></a>`).join('');
 }
 $('list').innerHTML=str||'<p>没有匹配的单元</p>';
 write('count',found+' / '+cells.length+' 个夹具');
}
function showTable(head,rows){
 return `<div class="scroll"><table><thead><tr>${head.map(s=>'<th>'+esc(s)+'</th>').join('')}</tr></thead><tbody>${rows.map(row=>'<tr>'+row.map(s=>'<td>'+esc(s)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`;
}
function details(){
 const c=active,t=c.timing,p=$('panel');
 document.querySelectorAll('#tabs button').forEach((b,i)=>b.setAttribute('aria-pressed',String(i===mode)));
 if(mode===0){
  const row=c.truth[chosen],keys=[...c.inputs,...c.state],heads=[...c.inputs,...c.state.map(s=>'Q'),...c.outputs,...c.state.map(s=>'Q⁺')];
  const value=(r,k)=>r.inputs[k]??r.state[k];
  let str='<div class="bits">'+keys.map((k,i)=>`<button data-bit="${i}" aria-pressed="${!!value(row,k)}">${c.state.includes(k)?'Q':k} · ${value(row,k)}</button>`).join('')+
      '<span>→</span>'+[...c.outputs.map(k=>k+' = '+row.outputs[k]),...c.state.map(k=>'Q⁺ = '+row.next[k])].map(t=>'<output>'+t+'</output>').join('')+'</div>';
  str+='<div class="scroll"><table class="truth"><thead><tr>'+heads.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>';
  str+=c.truth.map((r,j)=>`<tr data-row="${j}" class="${chosen===j?'hit':''}">`+
    [...keys.map(k=>value(r,k)),...c.outputs.map(k=>r.outputs[k]),...c.state.map(k=>r.next[k])].map((v,i)=>`<td class="${i>=keys.length?'out':''}">${v}</td>`).join('')+'</tr>').join('');
  p.innerHTML=str+'</tbody></table></div><p class="hint">'+(c.clock?'Q 为沿前状态，q 为当前输出灯，Q⁺ 为下一个上升沿后的状态。':'切换输入或选择表格行，查看稳定后的逻辑值。')+
    (c.family==='oscillator'?' RUN 控制振荡器，逻辑表按单个有效时钟沿计算。':c.mapping.io==='rail'?' 铁轨仅用于稳定的外部开关。':'')+'</p>';
  const box=p.querySelector(".scroll"),hit=p.querySelector(".hit");
  if(hit.offsetTop+hit.offsetHeight>box.clientHeight)box.scrollTop=hit.offsetTop-box.clientHeight/2;
 }else if(mode===1){
  p.innerHTML=showTable(['名称','用途','朝向','接点 X, Y, Z','接线柱 X, Y, Z'],c.pads.map(a=>[a.name,role[a.kind],side[a.facing],axis(a.contact),axis(a.socket)]))+
  '<p class="hint">接点是拉杆或灯。接线柱可作为后续互连的接口，坐标采用世界方块坐标。</p>';
 }else if(mode===2){
  const label=(r,n)=>r==='state'?'Q':r==='d'?'D':r.endsWith('_lock')?role[r]:n;
  p.innerHTML=showTable(['起点','终点','路径 RT','到达 RT','关系'],t.arcs.map(a=>[label(a.from_role,a.source),label(a.to_role,a.target),a.path_rt,a.arrival_rt,sense[a.sense]]))+
    '<p class="hint">路径取两端间最长的结构延时。到达时间还包含寄存器发射延迟。1 红石刻（RT）等于 2 游戏刻（GT）。</p>';
 }else{
  p.innerHTML=showTable(['方块 ID','数量'],Object.entries(c.bom).sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0])))+
    '<p class="hint">共 '+num(c.geometry.blocks)+' 个方块。红石粉 '+(c.bom.redstone_wire||0)+' 个。清单包括开关、灯与支撑材料。</p>';
 }
}
const projections=__CELL_ART__;
function render(){
 active=cells.find(c=>c.name===location.hash.slice(1))||cells.find(c=>c.name==='FA')||cells[0];
 const c=active,g=c.geometry,t=c.timing,base=c.name+'/';
 chosen=0;
 write('name',c.name);write('title',c.title);write('category',book.families[c.family]);write('formula',c.equation);
 write('dims',g.size.join(' × ')+'  ·  X Y Z');write('topology',c.mapping.topology==='grid'?'折叠网格':'正交矩阵');
 $('image').src=projections[c.name]||base+'projection.svg';$('image').alt=c.name+' 实际夹具的轴测投影';
 for(const [id,file] of Object.entries({viewer:'index.html',source:'input.sv',svg:'projection.svg',miter:'formal/equivalence.json',cell:'cell.json',floor:'macro.html',smt:'formal/proof.smt2'}))$(id).href=base+file;
 $('metrics').innerHTML=[['方块数',g.blocks,'个'],['投影面积',g.area,'格²'],['包围体积',g.volume,'格³']].map(([s,n,u])=>`<div><span>${s}</span><b>${num(n)}</b><small>${u}</small></div>`).join('');
 write('proof','形式等价通过 · '+c.truth.length+' 组真值');
 const facts=[['最长结构延时',t.delay_rt+' RT'],['保守稳定时间',t.settle_gt+' GT'],['实际接点',c.pads.length+' 个'],['布线级数',g.routing_stages+' 级']];
 if(c.family==='oscillator')facts.push(['根时钟周期',t.clock_tree.source.period_gt+' GT'],['根时钟半周期',t.clock_tree.source.half_rt+' RT']);
 $('facts').innerHTML=facts.map(([k,v])=>`<div><small>${k}</small><b>${v}</b></div>`).join('');
 $('mobile').value=c.name;list();details();
 const row=document.querySelector('#list a[aria-current=true]');if(row)row.scrollIntoView({block:'nearest'});
 document.querySelector('main').scrollTop=0;
}
$('search').oninput=list;
$('search').onkeydown=e=>{if(e.key==='Enter'){const a=$('list').querySelector('a');if(a)a.click()}};
$('mobile').innerHTML=cells.map(c=>`<option value="${c.name}">${c.name} · ${c.title}</option>`).join('');
$('mobile').onchange=e=>location.hash=e.target.value;
document.querySelectorAll('#tabs button').forEach((b,i)=>b.onclick=()=>{mode=i;details()});
$('panel').onclick=e=>{
 const tr=e.target.closest('[data-row]'),bit=e.target.closest('[data-bit]');
 if(!tr&&!bit)return;
 if(tr)chosen=Number(tr.dataset.row);
 if(bit)chosen^=(1<<(active.inputs.length+active.state.length-Number(bit.dataset.bit)-1));
 details();if(bit)$('panel').querySelectorAll('[data-bit]')[Number(bit.dataset.bit)].focus({preventScroll:true});
};
document.addEventListener('click',e=>{if(!e.target.closest('details'))document.querySelector('header details').open=false});
write('scope',book.totals.proved+' 个夹具已证明 · '+book.totals.contacts+' 个接点 · Java 26.4');
window.addEventListener('hashchange',render);render();
</script>
<!-- __LICENSE__ -->
</body></html>
"""


def _page(book, projections=None):
    import base64
    art = {k: 'data:image/svg+xml;base64,' + base64.b64encode(v.encode()).decode()
           for k, v in (projections or {}).items()}
    payload = (
        _json(book)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )
    from .skin import inline
    page = _PAGE
    if any(cell.get("kind") == "fixed_cell" for cell in book["cells"]):
        page = page.replace("c.mapping.topology==='grid'?", "c.kind==='fixed_cell'?'原生固定单元':c.mapping.topology==='grid'?")
    if any(cell.get("proof_engine") in ("redproof", "redproof-native") for cell in book["cells"]):
        # Leave the legacy viewer byte-identical for archived catalogues.
        page = page.replace("SMT 查询", "归结证据").replace(
            "formal/proof.smt2", "formal/redproof.trace"
        )
    return inline(page).replace('__CELL_ART__', json.dumps(art)).replace("__BOOK__",payload)


def _catalog_files(book, projections=None):
    return {"book.json": _json(book), "index.html": _page(book, projections), **_tables(book)}


def _digest_index(out, book):
    files = list(_catalog_files(book))
    for cell in book["cells"]:
        directory = out / cell["name"]
        _check(
            directory.resolve().parent == out.resolve() and not directory.is_symlink(),
            "nonlocal fixture",
        )
        files.extend(
            item.relative_to(out).as_posix()
            for item in directory.rglob("*")
            if item.is_file()
        )
    index = {}
    for name in sorted(files):
        path = out / name
        _check(
            path.resolve().is_relative_to(out.resolve()) and not path.is_symlink(),
            f"nonlocal file {name}",
        )
        index[name] = closure.digest(path)
    return {"format": "rededa/cellbook-manifest-1", "files": index}


def _check_fixture(out, s, tech, *, proof_engine=None):
    fixture = out / s.name
    _check(
        fixture.resolve().parent == out.resolve() and not fixture.is_symlink(),
        "unsafe fixture directory",
    )
    for file in (
        "index.html",
        "macro.html",
        "signoff.json",
        "closure.json",
        "report.json",
        "pin-map.json",
    ):
        _check((fixture / file).is_file(), f"incomplete fixture {s.name}/{file}")
    formal.engine_for(_read(fixture / "formal/equivalence.json"), proof_engine)
    _check(
        closure.preflight(fixture) == _read(fixture / "signoff.json"),
        f"{s.name} frozen signoff changed",
    )
    return _characterize(fixture, s, tech)


def verify(out=DEFAULT, *, proof_engine=None):
    """Re-extract and replay each proof without writing into the library."""
    out = Path(out)
    saved = _read(out / "book.json")
    _check(saved["format"] == FORMAT, "unknown book format")
    tech = saved["process"]
    specs = _selection(tech, [s["name"] for s in saved["cells"]])
    actual = _digest_index(out, saved)
    _check(
        actual == _read(out / "manifest.json"), "missing or changed evidence in library"
    )
    records = []
    projections = {}
    for s in specs:
        cell = _check_fixture(out, s, tech, proof_engine=proof_engine)
        proof_engine = cell.get("proof_engine", "yosys-z3")
        folder = out / s.name
        _check(
            cell == _read(folder / "cell.json"), f"incorrect characterization {s.name}"
        )
        svg = _svg(s, _read(folder / "layout.json"))
        projections[s.name] = svg
        _check(
            (folder / "projection.svg").read_bytes() == svg.encode(),
            f"incorrect projection {s.name}",
        )
        records.append(cell)
    book = _book(tech, records)
    from .skin import matches_saved_view
    for name, content in _catalog_files(book, projections).items():
        if name == "index.html" and tech.get("process", "").startswith("Weave 2 /"):
            # Historical books bind the original banner in their manifest.
            content = content.replace("<span>Weave 3</span>", "<span>Weave 2</span>")
        archived = (out / name).read_bytes()
        _check(
            matches_saved_view(archived, content.encode()) if name == "index.html"
            else archived == content.encode(),
            f"incorrect generated view {name}",
        )
    return book


def build(
    out=DEFAULT, *, cells=None, process=weave.PDK, timeout_ms=60000, resume=False, proof_engine=None
):
    """Serially fabricate the requested fixtures. Never overwrite a frozen library."""
    out = Path(out)
    tech = weave.load_process(Path(process))
    specs = _selection(tech, cells)
    _check(type(timeout_ms) is int and timeout_ms > 0, "invalid proof timeout")
    if (out / "manifest.json").exists():
        book = verify(out, proof_engine=proof_engine)
        _check(
            tech == book["process"]
            and [s.name for s in specs] == [r["name"] for r in book["cells"]],
            "existing library has a different selection or process, choose another --out",
        )
        return book
    if resume:
        for spec in specs:
            fixture = out / spec.name
            if fixture.is_dir():
                _check(fixture.resolve().parent == out.resolve() and not fixture.is_symlink(),
                       "unsafe fixture directory")
                proof_engine = formal.engine_for(_read(fixture / "formal/equivalence.json"), proof_engine)
    if proof_engine is None:
        proof_engine = "redproof-native"
    _check(proof_engine in formal.PROOF_ENGINES, "invalid proof engine")
    out.mkdir(exist_ok=True, parents=True)
    _check(
        not out.is_symlink()
        and not any(
            (out / file).exists()
            for file in (
                "book.json",
                "index.html",
                "cells.csv",
                "arcs.csv",
                "pins.csv",
                "bom.csv",
                "truth.csv",
            )
        ),
        "use a fresh destination for a new catalogue",
    )
    records = []
    projections = {}
    for spec in specs:
        dest = out / spec.name
        if not (resume and dest.is_dir()):
            _fabricate(dest, spec, process, timeout_ms, proof_engine)
        cell = _check_fixture(out, spec, tech, proof_engine=proof_engine)
        projections[spec.name] = _svg(spec, _read(dest / 'layout.json'))
        for name, text in (
            ("cell.json", _json(cell)),
            ("projection.svg", projections[spec.name]),
        ):
            path = dest / name
            _check(
                not path.is_symlink()
                and (not path.exists() or path.read_bytes() == text.encode()),
                f"incompatible fixture view {spec.name}/{name}",
            )
            if not path.exists():
                _put(path, text)
        records.append(cell)
    book = _book(tech, records)
    for name, text in _catalog_files(book, projections).items():
        _put(out / name, text)
    _put(out / "manifest.json", _json(_digest_index(out, book)))
    return verify(out, proof_engine=proof_engine)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=DEFAULT)
    p.add_argument(
        "--cell",
        dest="cells",
        action="append",
        help="restrict to a named fixture, repeat as needed",
    )
    p.add_argument("--pdk", type=Path, default=weave.PDK)
    p.add_argument("--proof-engine", choices=formal.PROOF_ENGINES)
    p.add_argument(
        "--timeout-ms", type=int, default=60000, help="per-fixture SAT budget"
    )
    state = p.add_mutually_exclusive_group()
    state.add_argument(
        "--check",
        action="store_true",
        help="read-only replay of the complete existing book",
    )
    state.add_argument(
        "--resume",
        action="store_true",
        help="resume a partial build from complete, verified fixtures",
    )
    p.add_argument(
        "--json", action="store_true", help="emit a machine-readable summary"
    )
    a = p.parse_args(argv)
    if a.check and a.cells:
        p.error("--check always covers every listed cell")
    try:
        with redirect_stdout(sys.stderr if a.json else sys.stdout):
            result = (
                verify(a.out, proof_engine=a.proof_engine)
                if a.check
                else build(
                    a.out,
                    cells=a.cells,
                    process=a.pdk,
                    timeout_ms=a.timeout_ms,
                    resume=a.resume,
                    proof_engine=a.proof_engine,
                )
            )
    except (ValueError, TypeError, RuntimeError, KeyError, IndexError, OSError) as exc:
        print("FAIL |", exc, file=sys.stderr)
        return 1
    t = result["totals"]
    if a.json:
        print(_json({"status": "LAYOUT_PROVED", **t}), end="")
    else:
        print(
            f"{t['proved']}/{t['cells']} LAYOUT_PROVED | {t['contacts']} contacts | {t['arcs']} paths | "
            f"{t['truth_rows']} truth rows | {a.out / 'index.html'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
