"""Read signed masters and route single wires between fixed combinational terminals."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
import re
from shutil import copyfile

from .. import anvil, constraints, formal, gold, lvs, padcheck
from ..export.transform import DIRECTIONS, rotate_state
from ..verify import device_lab as lab
from ..verify.community import _block
from .fastline import tracks

# Do not copy the original invocation, search paths, command files or world.
MASTER_FILES = (
    "closure.json",
    "signoff.json",
    "process.json",
    "layout.json",
    "physical.json",
    "input.sv",
    "formal/equivalence.json",
    "formal/gold.assets.json",
    "formal/gold.json",
    "formal/gold.recipe.json",
    "formal/gold.sv",
    "formal/redproof.json",
    "formal/redproof.trace",
    "formal/rtl/gold.sv",
    "formal/rtl/manifest.json",
)


def require(ok, why):
    if not ok:
        raise ValueError("logic link: " + why)


def archive(parent, dest):
    root = Path(parent).resolve(strict=True)
    if root.is_file() and root.suffix.lower() == ".zip":
        from ..export.logic_link import verify_zip

        verify_zip(root, dest)
        return
    require(root.is_dir(), "expected a compiled project directory or packed macro ZIP")
    if (root / "package.json").exists():
        from ..export.logic_link import package

        package(root, replay=True)
    copy_master(root, dest)


def master_files(manifest):
    """Whitelist staged source/data identifiers, never paths taken from source text."""
    names = set(MASTER_FILES)
    for unit in manifest["units"]:
        key = unit["id"]
        require(re.fullmatch(r"(?:ref_)?gold(?:_[0-9]+)?\.svh?", key), "unsafe archived unit")
        names.update(("formal/" + key, "formal/rtl/" + key))
    for image in manifest["images"]:
        key = image["file"]
        require(re.fullmatch(r"gold_mem_[0-9a-f]{64}\.(hex|mem|memh|memb)", key), "unsafe image")
        names.add("formal/" + key)
    return (*MASTER_FILES, *sorted(names - set(MASTER_FILES)))


def copy_master(root, dest):
    names = master_files(lab.read(root, "formal/rtl/manifest.json"))
    files = [(lab.local(root, name), dest / name) for name in names]
    require(sum(src.stat().st_size for src, _ in files) <= 512 * 1024**2, "master over 512 MiB")
    for src, dst in files:
        dst.parent.mkdir(parents=True, exist_ok=True)
        copyfile(src, dst)


def identifier(name):
    return isinstance(name, str) and re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,95}", name)


def terminal(name):
    return isinstance(name, str) and re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_]{0,95}(?:\[-?[0-9]+\])?", name
    )


@dataclass
class Master:
    top: str
    source: str
    layout: dict
    physical: lvs.Result
    pdk: dict
    seal: str
    arcs: list
    ports: dict
    parameters: dict
    units: dict

    @property
    def invocation(self):
        overrides = ", ".join(f".{key}({value})" for key, value in self.parameters.items())
        return self.top + (" #(" + overrides + ")" if overrides else "")

    def pad(self, kind, name):
        for pad in self.layout["pads"]:
            if pad["kind"] == kind and pad["name"] == name:
                return pad
        raise ValueError(f"logic link: missing {kind} {self.top}.{name}")


@lru_cache(maxsize=8192)
def validate_voxel(raw):
    """Only permit concrete vanilla states from the native Weave vocabulary."""
    if raw == lvs.TIE:
        return
    name = raw.partition("[")[0]
    allowed = (
        lvs.DIODES
        | lvs.TORCH
        | {lvs.BULB, lvs.WALL, lvs.TRAP, lvs.RAIL, "observer", "lever", lvs.LAMP}
    )
    if name not in allowed:
        _block(raw)
        return
    require(
        re.fullmatch(r"[a-z_]+(?:\[[a-z_]+=[a-z1-4]+(?:,[a-z_]+=[a-z1-4]+)*\])?", raw),
        "unexpected block payload",
    )
    kind, attrs = anvil._parse(raw)
    require(attrs.keys() <= anvil._defaults(kind).keys(), "unsupported block state")


def _signed_boundary(root, layout, sign):
    """Replay a sealed core without creating another 3D routing or extraction index.

    The signoff binds both the exact voxel stream and extracted DAG. Recheck
    every perimeter socket from those voxels, then replay the bound RedProof.
    """
    for row in layout["blocks"]:
        for k in (3, 4, 5):
            row[k] = sys.intern(row[k])
    surface = padcheck._Surface(layout)
    for pad in layout["pads"]:
        surface.inspect(pad)
    for axis in range(3):
        require(
            min(p[axis] for p in surface.blocks) == layout["low"][axis]
            and max(p[axis] for p in surface.blocks) == layout["high"][axis],
            "changed core bounds",
        )
    del surface
    saved = lab.read(root, "physical.json")
    saved["nodes"] = {int(k): v for k, v in saved["nodes"].items()}
    canonical = [saved[name] for name in ("inputs", "outputs", "state", "next", "clock", "nodes")]
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    require(digest == sign["physical_graph_sha256"], "core graph differs from signoff")
    # Only terminal positions enter the parent interconnect. The original
    # complete map remains in the archive for trace and proof replay.
    coords = saved.pop("positions", {})
    for side in ("inputs", "outputs"):
        for name, node in saved[side].items():
            require(
                name in layout[side] and coords.get(str(abs(node))) == layout[side][name],
                f"physical terminal mismatch on {name}",
            )
    del coords
    wait = sign["timing"]["settle_gt"]
    return lvs.Result(
        saved,
        dict(delay_rt=(wait - 4) // 2, settle_gt=wait, timing=sign["timing"], bound_core=True),
        tuple(saved["nodes"]),
        {},
        {},
    )


def read_master(folder, *, boundary_only=False, previous_seal=None):
    """Check the voxels, their extracted graph, the original RTL and resolution trace."""
    from minechip.verify import _archived_sources
    from ..reference_rtl_syntax import _Sources, _Parser

    root = Path(folder)
    manifest = lab.read(root, "formal/rtl/manifest.json")
    names = master_files(manifest)
    require(
        sum(lab.local(root, name).stat().st_size for name in names) <= 512 * 1024**2,
        "master over 512 MiB",
    )
    seal, sign = (lab.read(root, name) for name in MASTER_FILES[:2])
    require(
        seal["format"] == "rededa/closure-1"
        and seal["status"] in ("LAYOUT_PROVED", "CLOSED")
        and seal["signoff_sha256"] == lab.digest(root / "signoff.json")
        and sign["lvs"] == sign["drc"] == sign["timing"]["status"] == "PASS"
        and sign["formal"]["status"] == "PROVED",
        "expected a proved standalone Weave master",
    )
    for name in names[2:]:
        require(
            sign["bindings"][name] == lab.digest(lab.local(root, name)),
            f"master signoff differs for {name}",
        )
    pdk = constraints.validate_process(lab.read(root, "process.json"))
    layout = lab.read(root, "layout.json")
    top = layout["top"]
    require(
        identifier(top)
        and seal["top"] == sign["top"] == top
        and layout["format"] in ("weave/2", "weave/3")
        and not any(layout.get(k) for k in ("logic_link", "chip_network"))
        and layout.get("pads")
        and layout["inputs"]
        and layout["outputs"]
        and all(terminal(k) for k in (*layout["inputs"], *layout["outputs"])),
        "expected a Weave logic master with named perimeter pads",
    )
    require(len(layout["blocks"]) == sign["blocks"] <= 2_000_000, "invalid master size")
    for row in layout["blocks"]:
        require(
            len(row) == 6 and all(type(v) is int and abs(v) <= 100000 for v in row[:3]),
            "invalid master coordinates",
        )
        validate_voxel(row[3])  # Only the audited, inert Weave block-state vocabulary.
    sealed = (
        boundary_only
        or len(layout["blocks"]) > 65536
        or bool(layout.get("memories") or layout.get("instances"))
    )
    if sealed:
        e = None
        phy = _signed_boundary(root, layout, sign)
        outline = {k: layout[k] for k in ("low", "high")}
    else:
        e = lvs.Extractor(layout)
        phy = e.extract()
        padcheck.verify(layout, phy)
        lab.same(lab.read(root, "physical.json"), phy.graph, "master extraction")
        outline = box(e.b)
    lab.same(sign["die"], outline, "master outline")
    lab.same(outline, {"low": layout["low"], "high": layout["high"]}, "master bounds")
    require(
        pdk["min_y"] <= outline["low"][1] <= outline["high"][1] <= pdk["max_y"],
        "master violates process height",
    )
    require(sign["timing"]["settle_gt"] == phy.stats["settle_gt"], "incorrect master timing")
    config = lab.read(root, "formal/gold.recipe.json")
    files = {row["id"]: row["name"] for row in manifest["units"]}
    recipe = {"files": [files[k] for k in manifest["roots"]]}
    proof = lab.read(root, "formal/equivalence.json")
    require(
        proof["top"] == top
        and proof["status"] == "PROVED"
        and proof["proof_engine"] == "redproof-native"
        and proof["physical_graph_sha256"] == sign["physical_graph_sha256"]
        and proof["rtl_sha256"] == sign["formal"]["rtl_sha256"],
        "master must have replayable native RedProof evidence",
    )
    with TemporaryDirectory() as tmp:
        roots = _archived_sources(
            root / "formal",
            recipe,
            proof,
            config["roots"],
            (root / "input.sv").read_bytes(),
            Path(tmp),
        )
        # Incremental assembly can reuse the already checked derivation if the
        # prior board recorded exactly this signoff and every bound file still
        # matches. Standalone verification always replays the entire archive.
        if previous_seal is None:
            formal.replay_redproof(
                root / "formal",
                phy.graph,
                proof,
                roots,
                parameters=config["parameters"],
                defines=config["defines"],
                timeout_ms=360000,
            )
        else:
            require(
                boundary_only and previous_seal == seal["signoff_sha256"],
                "previous proof does not belong to the fixed core",
            )
        # Expand each master's preprocessor state in isolation. The assembly
        # therefore needs no include path and cannot leak source-level macros.
        staged = _Sources((), config["defines"])
        for path in roots:
            staged.read(path)
        tokens = staged.tokens
        parser = _Parser(tokens)
        units = {}
        while parser.token:
            start = parser.i
            unit = parser.module()
            units[unit.name] = " ".join(tok for tok, _ in tokens[start : parser.i])
        require(top in units, "missing top-level master module")
        raw = (root / "input.sv").read_bytes().decode("utf-8-sig")
        source = (
            raw if len(manifest["units"]) == 1 and "`" not in raw else "\n".join(units.values())
        )
    ports = lab.read(root, "formal/gold.json")["modules"][top]["ports"]
    for direction in ("input", "output"):
        names = {
            bit
            for name, record in ports.items()
            if record["direction"] == direction
            for bit, _ in gold._bit_names(name, record)
        }
        require(names == layout[direction + "s"].keys(), "master port numbering mismatch")
    arcs = []
    if e is None:
        # The verified global sign-off bound conservatively covers each
        # unexpanded pin pair, including capture-to-output paths.
        for pin in layout["inputs"]:
            for out in layout["outputs"]:
                arcs.append(
                    dict(source=pin, target=out, delay_rt=phy.stats["delay_rt"], bound=True)
                )
    for p, pin in e.inputs.items() if e else ():
        if pin == e.clock:
            continue
        reached = {p: 0}
        for q in e.order:
            delay = max((reached[h] for h in phy.deps[q] if h in reached), default=None)
            if delay is not None:
                reached[q] = delay + e.delay.get(q, 0)
        arcs.extend(
            dict(source=pin, target=name, delay_rt=reached[q])
            for name, q in e.outputs.items()
            if q in reached
        )
    if e and e.clock:
        phy.stats["timing"] = sign["timing"]
        for name, q in e.outputs.items():
            arcs.append(dict(source=e.clock, target=name, delay_rt=e.arr[q], bound=True))
    return Master(
        top,
        source,
        layout,
        phy,
        pdk,
        seal["signoff_sha256"],
        arcs,
        ports,
        config["parameters"],
        units,
    )


def box(points):
    return dict(low=list(map(min, zip(*points))), high=list(map(max, zip(*points))))


def pin_name(side, port):
    return side + "_" + port.replace("[", "_").replace("-", "neg").replace("]", "")


def reference(spec, src, dst):
    """Use the original module definitions, never a truth table from the layout."""
    args = []
    instances = []
    adapters = []
    for side, master, pin in (("src", src, spec["send"]), ("dst", dst, spec["receive"])):
        bindings = []
        for kind in ("input", "output"):
            for name, record in master.ports.items():
                if record["direction"] != kind:
                    continue
                bits = [bit for bit, _ in gold._bit_names(name, record)]
                # The proof engine records bits least-significant first, including
                # non-zero offsets and ascending declarations. Connect that exact order.
                nodes = ["linked_wire" if bit == pin else pin_name(side, bit) for bit in bits]
                args.extend(f"{kind} wire {node}" for node in nodes if node != "linked_wire")
                wire = nodes[0]
                if len(nodes) > 1:
                    wire = f"mc_bus_{side}_{len(bindings)}"
                    adapters.append(f"    wire [{len(nodes) - 1}:0] {wire};")
                    for index, node in enumerate(nodes):
                        internal = f"{wire}[{index}]"
                        lhs, rhs = (internal, node) if kind == "input" else (node, internal)
                        adapters.append(f"    assign {lhs} = {rhs};")
                bindings.append(f".{name}({wire})")
        instances.append(f"    {master.invocation} u_{side} ({', '.join(bindings)});")
    return "\n".join(
        [
            src.source,
            dst.source if dst.top != src.top else "",
            f"module {spec['top']}({', '.join(args)});",
            "    wire linked_wire;",
            *adapters,
            *instances,
            "endmodule",
            "",
        ]
    )


def build(spec, src, dst):
    """The source never moves. The sink rotates about its pin and translates as a unit."""
    span, mode = spec["span"], spec["io"]
    require(type(span) is int and 7 <= span <= 256, "use a span of 7..256")
    require(mode in ("rail", "pads"), "expected rail or pads")
    require(
        identifier(spec["top"])
        and spec["top"] not in (src.top, dst.top)
        and (src.top != dst.top or src.source == dst.source),
        "ambiguous module name or conflicting definitions",
    )
    lab.same(src.pdk, dst.pdk, "macro process")
    palette = src.pdk["palette"]
    output = src.pad("output", spec["send"])
    entry = dst.pad("input", spec["receive"])
    origin = tuple(output["contact"])
    require(tuple(output["socket"]) == origin, "select an output with a strongly driven lamp")
    face = output["facing"]
    forward = lvs.SIDE[face]
    back = DIRECTIONS[(DIRECTIONS.index(face) + 2) % 4]
    turns = (DIRECTIONS.index(back) - DIRECTIONS.index(entry["facing"])) % 4

    def point(i):
        return lvs.shift(origin, forward, i)

    def move(p):
        x, y, z = (a - b for a, b in zip(p, entry["contact"], strict=True))
        for _ in range(turns):
            x, z = -z, x
        return lvs.shift(point(span), (x, y, z))

    require(move(entry["socket"]) == point(span + 1), "sink does not accept a straight connection")
    blocks = {}
    pins = []
    ports = {"input": {}, "output": {}}
    views = {}

    def put(q, raw, owner="LINK", role="wire"):
        require(q not in blocks, f"terminal or keepout collision at {q}")
        blocks[q] = (raw, owner, role)

    for side, master, chosen, frame, rotation in (
        ("src", src, output, tuple, 0),
        ("dst", dst, entry, move, turns),
    ):
        bounds = box([frame(row[:3]) for row in master.layout["blocks"]])
        index = []
        for pin in master.layout["pads"]:
            where, socket = frame(pin["contact"]), frame(pin["socket"])
            normal = DIRECTIONS[(DIRECTIONS.index(pin["facing"]) + rotation) % 4]
            contact = dict(
                name=pin["name"], kind=pin["kind"], facing=normal, contact=where, socket=socket
            )
            index.append(contact)
            if pin != chosen:
                name = pin_name(side, pin["name"])
                require(
                    name not in ports["input"] and name not in ports["output"],
                    f"flattened pin alias {name}, rename the conflicting port",
                )
                pins.append({**contact, "name": name})
                ports[pin["kind"]][name] = where
        count = 0
        for x, y, z, raw, tag, role in master.layout["blocks"]:
            q = frame((x, y, z))
            if side == "dst" and q == point(span):
                continue  # Retire just this test lever. Its socket and every internal block remain fixed.
            put(q, rotate_state(raw, rotation), side + "." + tag, role)
            count += 1
        views[side] = dict(
            module=master.top,
            signoff_sha256=master.seal,
            blocks=count,
            keepout=bounds,
            rotation=90 * rotation,
            pins=index,
            delay_rt=master.physical.stats["delay_rt"],
            arcs=master.arcs,
        )

    # Only the sink contact and its support window may intersect a keepout box.
    def route(i, raw, *, support=False):
        q = point(i)
        put(q, raw)
        if support:
            put(lvs.shift(q, lvs.DOWN), palette["support_io"], role="support")

    diode = f"repeater[delay=1,facing={back}]"
    route(1, diode, support=True)
    if mode == "pads":
        for i in range(2, span + 1):
            if i % 2 or i == span:
                route(i, diode, support=True)
            else:
                route(i, palette["input"])
    else:
        shape = "east_west" if forward[0] else "north_south"
        i = 1
        for count in tracks(span):
            i += 1
            route(i, palette["input"])
            for _ in range(count):
                i += 1
                route(i, f"powered_rail[shape={shape}]", support=True)
            i += 1
            route(i, f"observer[facing={back}]")
        require(i == span - 2, "rail terminator does not fit")
        route(span - 1, lvs.BULB)
        route(span, f"comparator[mode=compare,facing={back}]", support=True)

    for q, (_, owner, _) in blocks.items():
        if owner == "LINK":
            for side, view in views.items():
                window = view["keepout"]
                inside = all(a <= v <= b for v, a, b in zip(q, window["low"], window["high"]))
                require(
                    not inside
                    or (side == "dst" and q in (point(span), lvs.shift(point(span), lvs.DOWN))),
                    f"route enters {side} keepout at {q}",
                )
    for pin in pins:
        require(
            lvs.shift(pin["contact"], lvs.SIDE[pin["facing"]]) not in blocks,
            f"blocked perimeter pin {pin['name']}",
        )
    bounds = box(blocks)
    require(
        src.pdk["min_y"] <= bounds["low"][1] <= bounds["high"][1] <= src.pdk["max_y"],
        "linked assembly exceeds process build height",
    )
    link = dict(
        io=mode,
        span=span,
        launch=origin,
        driver=point(1),
        reader=point(span),
        socket=point(span + 1),
        send=spec["send"],
        receive=spec["receive"],
    )
    events = []
    if mode == "rail":
        events.append(
            dict(
                kind="rail", source=point(1), destination=point(span + 1), receiver=point(span - 1)
            )
        )
    return dict(
        format="weave/3",
        top=spec["top"],
        brand="MineChip",
        inputs=ports["input"],
        outputs=ports["output"],
        pads=pins,
        logic_link=link,
        masters=views,
        clock=None,
        registers={},
        events=events,
        stages=[],
        cells=[],
        vias=[],
        spawn=[origin[0] - 4, 59, origin[2] - 4],
        yaw=-45,
        pitch=-55,
        **bounds,
        size=[b - a + 1 for a, b in zip(bounds["low"], bounds["high"])],
        blocks=[[*q, *item] for q, item in blocks.items()],
    )
