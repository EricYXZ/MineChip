"""Read-only physical correspondence check for assembled memory hard macros.

The body, external drivers and local storage are checked in Minecraft XYZ.
Instance labels and routing metadata describe the contract, never the source
of physical connectivity. The caller separately performs whole-chip LVS.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from .. import anvil, formal, lvs, macrogen, padcheck, redproof


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs), "duplicate JSON keys in macro evidence")
    return result


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)


def _match(data, label, **fields):
    for key, expected in fields.items():
        found = data.get(key)
        _check(
            type(found) is type(expected) and found == expected,
            f"{label} {key} mismatch",
        )


def _box(spec):
    a, b = anvil._pos(spec["low"]), anvil._pos(spec["high"])
    _check(all(i <= j for i, j in zip(a, b, strict=True)), f"inverted bounds {a}..{b}")
    return a, b


def _inside(p, box):
    return all(a <= v <= b for a, v, b in zip(box[0], p, box[1], strict=True))


def _source(out, name, catalog):
    """Verify every retained file, then rebuild its local physical proof target."""
    _check(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", name), "invalid master name")
    folder = (out / "masters" / name).resolve()
    _check(
        folder.is_relative_to(out) and folder.parent == (out / "masters").resolve(),
        f"{name}: unsafe master path",
    )
    manifest = folder / "manifest.json"
    _check(
        manifest.resolve().parent == folder and not manifest.is_symlink(),
        "unsafe manifest path",
    )
    root = _read(manifest)
    digest = macrogen.digest(manifest)
    _match(root, name, format="rededa/library-1", module=name, proof="PROVED")
    if catalog is not None:
        _match(
            catalog[name],
            "catalog " + name,
            module=name,
            path="masters/" + name,
            manifest_sha256=digest,
            kind=root["kind"],
            size=root["size"],
            depth=root["depth"],
            width=root["width"],
        )
    required = {
        "abstract.json",
        "layout.json",
        name + ".sv",
        "physical.json",
        "fixture.json",
        "formal/equivalence.json",
        "formal/gold.json",
    }
    if root["kind"] == "rom":
        required.add("image.hex")
    files = root["files"]
    _check(required <= files.keys(), f"{name}: incomplete master manifest")
    for rel, sha in files.items():
        _check(
            "\\" not in rel
            and ":" not in rel
            and all(k not in ("", ".", "..") for k in rel.split("/")),
            f"{name}: unsafe manifest entry {rel!r}",
        )
        path = (folder / rel).resolve()
        _check(
            path.is_relative_to(folder)
            and path.is_file()
            and macrogen.digest(path) == sha,
            f"{name}: changed or missing view {rel}",
        )
    # The master loader also checks its HDL behavioral model, fixture LVS,
    # pad bindings, regenerated physical graph and its freshly derived abstract.
    master = macrogen.load(folder)
    _match(
        root,
        name,
        pins=len(master.inputs) + len(master.outputs),
        size=list(master.size),
        blocks=len(master.blocks),
        **master.spec.descriptor,
    )
    graph = formal._read_graph(_read(folder / "physical.json"))
    bundle = [
        graph.inputs,
        graph.outputs,
        graph.state,
        graph.next_state,
        graph.clock,
        graph.nodes,
    ]
    target = hashlib.sha256(
        json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    rtl = (folder / (name + ".sv")).read_bytes()
    proof = _read(folder / "formal/equivalence.json")
    native = formal.engine_for(proof) != "yosys-z3"
    if native:
        _check(redproof.MASTER_VIEWS <= files.keys(), f"{name}: incomplete RedProof master")
        _match(proof, name + " trace", evidence_sha256=files["formal/redproof.trace"])
    else:
        _check("formal/proof.smt2" in files, f"{name}: incomplete master manifest")
        _match(proof, name + " miter", miter_sha256=files["formal/proof.smt2"])
    _match(
        proof,
        name + " proof",
        status="PROVED",
        top=name,
        physical_graph_sha256=target,
        reference_json_sha256=files["formal/gold.json"],
        rtl_sha256=hashlib.sha256(len(rtl).to_bytes(8, "big") + rtl).hexdigest(),
        checked_bits=len(master.outputs) + len(master.registers),
    )
    archive = "formal/rtl/manifest.json"
    if "source_manifest_sha256" in proof or archive in files:
        # Generated masters use a self-contained behavioral model. A package
        # may not silently redirect the proof to another library's model.
        _match(proof, name + " archive", source_manifest_sha256=files[archive])
        sources = _read(folder / archive)
        digest_rtl = hashlib.sha256(rtl).hexdigest()
        _match(
            sources,
            name + " source",
            format="rededa/rtl-1",
            roots=["gold.sv"],
            rtl_sha256=proof["rtl_sha256"],
            images=[],
            units=[
                {
                    "name": name + ".sv",
                    "id": "gold.sv",
                    "bytes": len(rtl),
                    "sha256": digest_rtl,
                    "images": [],
                    "includes": [],
                }
            ],
        )
        _check(
            files["formal/rtl/gold.sv"] == files["formal/gold.sv"] == digest_rtl,
            f"{name}: proof source differs from master model",
        )
    if native:
        formal.replay_redproof(folder / "formal", graph, proof, [folder / (name + ".sv")])
    return master, digest


@lru_cache(maxsize=8192)
def _static(text):
    name, attrs = anvil._parse(text)
    defaults = anvil._defaults(name)
    full = {**defaults, **attrs}
    # Only runtime fields belonging to that actual primitive may differ.
    for k in {"powered", "lit", "locked", "power", "open"} & defaults.keys():
        v = full.pop(k)
        if k == "power":
            _check(v.isdigit() and 0 <= int(v) <= 15, "invalid wire power")
        else:
            _check(v in ("true", "false"), f"invalid dynamic field on {name}")
    return name, tuple(sorted(full.items()))


def _transform(bounds, master, orientation):
    _check(orientation in {"R0", "MY"}, f"illegal orientation {orientation!r}")
    lo, hi = bounds
    _check(
        tuple(b - a + 1 for a, b in zip(lo, hi, strict=True)) == tuple(master.size),
        f"instance size differs from {master.spec.name}",
    )
    ox, oy, oz = master.low

    def point(position):
        x, y, z = anvil._pos(position)
        return (
            (hi[0] - (x - ox) if orientation == "MY" else lo[0] + x - ox),
            lo[1] + y - oy,
            lo[2] + z - oz,
        )

    return point


def _driver(surface, socket, face, boxes, where):
    delta = lvs.SIDE[face]
    lead = lvs.shift(socket, delta)
    sources = surface.strong(socket)
    _check(
        sources == {lead} and not any(_inside(lead, b) for b in boxes),
        f"{where} expected exactly one exterior driver at {lead}, got {sorted(sources)}",
    )
    kind, attrs = surface.at(lead)
    _check(
        kind == "repeater" and attrs.get("facing", "north") == face,
        f"{where} invalid entry repeater at {lead}",
    )
    under = surface.at(lvs.shift(lead, lvs.DOWN))[0]
    _check(
        lvs.conductor(under) or lvs.glass(under),
        f"{where} unsupported driver at {lead}",
    )
    back = surface.at(lvs.shift(lead, delta))[0]
    _check(
        lvs.conductor(back) or back in lvs.DIODES or back in lvs.TORCH,
        f"{where} floating driver at {lead}",
    )
    return list(lead)


def _pins(inst, master, point, surface, boxes, routes):
    label = inst["name"]
    declared = {p["name"]: p for p in inst["pins"]}
    _check(
        len(declared) == len(inst["pins"])
        and declared.keys() == master.inputs.keys() | master.outputs.keys(),
        f"{label}: duplicate or missing pin",
    )
    for key, ports in (("input_nets", master.inputs), ("output_nets", master.outputs)):
        nets = inst[key]
        _check(
            nets.keys() == ports.keys()
            and all(isinstance(v, str) and v for v in nets.values()),
            f"{label}: incomplete {key}",
        )
    drivers = {}
    for original in macrogen.pins_of(master):
        name = original["name"]
        item = declared[name]
        where = f"{label}.{name}"
        face = original["face"]
        if inst["orient"] == "MY":
            face = {"east": "west", "west": "east"}.get(face, face)
        _match(
            item, where, face=face, direction=original["direction"], use=original["use"]
        )
        socket = point(original["socket"])
        _check(
            anvil._pos(item["position"]) == point(original["position"])
            and anvil._pos(item["socket"]) == socket,
            f"{where} displaced pin or socket",
        )
        _check(lvs.conductor(surface.at(socket)[0]), f"{where} nonconductive socket")
        if original["direction"] == "input":
            drivers[name] = _driver(surface, socket, face, boxes, where)
        if routes is not None:
            net = inst[original["direction"] + "_nets"][name]
            _check(
                socket in routes.get(net, ()),
                f"{where}: declared route does not reach this socket",
            )
    return drivers


def _peripherals(layout, states, surface, boxes, core):
    """Own every non-array Q explicitly, through the complete return column."""
    samples=layout.get("captures",{})
    _check(not layout.get("registers",{}).keys() & samples.keys(),"conflicting sample name")
    regs = {**layout.get("registers", {}),**samples}
    extra = regs.keys() - states
    count = layout.get("memories", {}).get("peripheral_bits", 0)
    events = layout.get("events", [])
    _check(
        type(count) is int and len(extra) == count+len(samples) == len(events)
        and layout.get("memories",{}).get("capture_bits",0)==len(samples),
        "unexpected or unbound peripheral register",
    )
    if not extra:
        return 0
    columns = {e["state"]: e for e in events}
    _check(
        columns.keys() == extra and all(e["kind"] in ("column","wall") for e in events),
        "peripheral return names or count mismatch",
    )
    start = layout["stages"][0]["y"] - 4
    used = set()
    for name in sorted(extra):
        reg = regs[name]
        _check(
            set(reg) == {"q", "slave", "d", "lock"}, f"{name} unknown peripheral record"
        )
        q = anvil._pos(reg["q"])
        x, t, z = q
        # z is the actual storage repeater coordinate, one step south of D.
        _check(
            q not in used
            and anvil._pos(reg["slave"]) == q
            and anvil._pos(reg["d"]) == (x, t, z - 1)
            and anvil._pos(reg["lock"]) == (x + 1, t, z),
            f"{name} peripheral register geometry mismatch",
        )
        used.add(q)
        event = columns[name]
        wall = event["kind"]=="wall"
        _check(
            t >= start + 2
            and anvil._pos(event["source"]) == (x, t, z + (1 if wall else 2))
            and anvil._pos(event["receiver"]) == (x, start, z + 2)
            and anvil._pos(event["destination"]) == (x, start, z - 1),
            f"{name} peripheral column coordinates mismatch",
        )

        def require(p, expected=None, name=name):
            _check(
                _inside(p, core) and not any(_inside(p, b) for b in boxes),
                f"{name} peripheral device outside core or inside hard macro at {p}",
            )
            state = surface.blocks.get(p, "air")
            if expected is None:
                valid = lvs.conductor(surface.at(p)[0]) and surface.at(p)[0] != lvs.TIE
            else:
                valid = _static(state) == _static(expected)
            _check(valid, f"{name} wrong peripheral device at {p}: {state}")

        require(q, "repeater[facing=north,delay=1]")
        require((x + 1, t, z), "repeater[facing=east,delay=1]")
        require((x, t, z - 1))
        if wall:
            require((x,t,z+1),"iron_trapdoor[half=bottom,facing=north]")
            require((x,start+1,z+2),"observer[facing=up]")
            for h in range(start+2,t+1):
                for side in (-1,1):
                    require((x+side,h,z+2),"polished_deepslate")
                at=(x,h,z+2)
                n,props=surface.at(at)
                _check(n==lvs.WALL and _inside(at,core) and not any(_inside(at,b) for b in boxes)
                       and all(props.get(k) in ("low","tall") for k in ("west","east")),
                       f"{name} invalid wall receiver at {at}")
        else:
            require((x, t, z + 1))
            require((x, t, z + 2), "iron_trapdoor[half=bottom,facing=south]")
            for h in range(start + 1, t):
                require((x, h, z + 2), "observer[facing=up]")
        require((x, start, z + 2), lvs.BULB)
        require((x, start, z + 1), "comparator[mode=compare,facing=south]")
        require((x, start, z), "repeater[facing=south,delay=1]")
        require((x, start, z - 1))
        for h in range(1, 5):
            require((x, start + h, z - 1), "redstone_torch" if h % 2 else None)
    return count


def _verify(out, layout, blocks):
    if layout is None:
        layout = _read(out / "layout.json")
    source = layout["blocks"] if blocks is None else blocks
    if isinstance(source, Mapping):
        actual = {anvil._pos(q): state for q, state in source.items()}
    else:
        actual = lvs.layout_blocks({"blocks": source})
    surface = padcheck._Surface({"blocks": actual})
    occupied = sorted(
        q for q, b in actual.items() if b.removeprefix("minecraft:") not in anvil._AIR
    )
    instances = layout["instances"]
    _check(
        instances
        and len({i["name"] for i in instances}) == len(instances)
        and all(isinstance(i["name"], str) and i["name"].strip() for i in instances),
        "missing or duplicate macro instance",
    )
    names = {i["master"] for i in instances}
    core = _box(layout["core"])
    die = _box(layout.get("die") or layout)
    _check(all(_inside(p, die) for p in core), "core outside die")
    boxes = [_box(item) for item in instances]
    for inst, box in zip(instances, boxes, strict=True):
        _check(
            all(_inside(p, core) for p in box), f"{inst['name']}: macro outside core"
        )
    for i, j in itertools.combinations(range(len(boxes)), 2):
        a, b = boxes[i], boxes[j]
        _check(
            any(a[1][d] < b[0][d] or b[1][d] < a[0][d] for d in range(3)),
            f"overlapping macros {instances[i]['name']} and {instances[j]['name']}",
        )
    if layout.get("keepouts"):
        _check(
            Counter(_box(k) for k in layout["keepouts"]) == Counter(boxes),
            "instance boxes differ from declared keepouts",
        )
    catalog = None
    if (out / "library.json").is_file():
        index = _read(out / "library.json")
        _match(index, "library", format="rededa/catalog-1")
        catalog = {m["module"]: m for m in index["masters"]}
        _check(
            len(catalog) == len(index["masters"]) and names == catalog.keys(),
            "unbound or duplicate master in library",
        )
    routes = None
    raw = layout.get("nets")
    if raw:
        data = (
            raw.items()
            if isinstance(raw, Mapping)
            else ((item["name"], item["paths"]) for item in raw)
        )
        routes = {
            name: {anvil._pos(p) for path in paths for p in (path[0], path[-1])}
            for name, paths in data
        }
    masters = {name: _source(out, name, catalog) for name in sorted(names)}
    registers = layout.get("registers", {})
    states = set()
    detail = []
    for item, box in zip(instances, boxes, strict=True):
        prefix, orientation = item["name"], item["orient"]
        master, _ = masters[item["master"]]
        spec = master.spec
        _match(item, prefix, kind=spec.kind, depth=spec.depth, width=spec.width)
        point = _transform(box, master, orientation)
        # Check every occupied master voxel and every nominally empty voxel.
        # The sorted X range avoids expanding a mostly empty bounding volume.
        positions = set()
        for loc, block in master.blocks.items():
            p = point(loc)
            expected = (
                macrogen.rotate(block, mirror=True) if orientation == "MY" else block
            )
            physical = actual.get(p, "air")
            _check(
                _static(expected) == _static(physical),
                f"{prefix} at {p} expected {expected}, got {physical}",
            )
            positions.add(p)
        start = bisect_left(occupied, (box[0][0],))
        stop = bisect_right(occupied, (box[1][0] + 1,))
        for j in range(start, stop):
            p = occupied[j]
            if p not in positions and _inside(p, box):
                raise ValueError(
                    f"{prefix} unexpected internal block {actual[p]} at {p}"
                )
        drivers = _pins(item, master, point, surface, boxes, routes)
        inferred = item.get("inferred",False)
        _check(type(inferred) is bool and (not inferred or spec.kind in ("rom","sram","sram_1r1w","sram_2r1w")),
               "invalid inferred memory marker")
        if inferred:
            expected_state = {local:prefix+local.removeprefix("mem") for local in master.registers}
            _match(item,prefix,state_map=expected_state)
        for local, register in master.registers.items():
            name = expected_state[local] if inferred else prefix+"."+local
            _check(
                name in registers and name not in states,
                f"missing or duplicate register {name}",
            )
            actual_reg = registers[name]
            for k, pos in register.items():
                _check(
                    anvil._pos(actual_reg[k]) == point(pos),
                    f"{name} {k} binding mismatch",
                )
            states.add(name)
        detail.append(
            {
                "name": prefix,
                "master": spec.name,
                "orient": orientation,
                "blocks": len(positions),
                "inputs": len(master.inputs),
                "outputs": len(master.outputs),
                "state_bits": len(master.registers),
                "drivers": drivers,
            }
        )
    peripheral = _peripherals(layout, states, surface, boxes, core)
    if layout.get("memories"):
        _match(
            layout["memories"],
            "memory bank count",
            bits=len(registers),
            banks=sum(i["kind"] in ("sram","sram_1r1w","sram_2r1w") for i in instances),
            clock=layout["clock"],
        )
    ni, no = (sum(i[k] for i in detail) for k in ("inputs", "outputs"))
    return {
        "status": "PASS",
        "instances": len(instances),
        "masters": len(masters),
        "blocks_checked": sum(i["blocks"] for i in detail),
        "pins": ni + no,
        "inputs": ni,
        "outputs": no,
        "state_bits": len(registers),
        **(
            {"peripheral_bits": peripheral, "storage_bits": len(states)}
            if peripheral
            else {}
        ),
        "mirrored": sum(i["orient"] == "MY" for i in instances),
        "master_sha256": {k: v[1] for k, v in masters.items()},
        "detail": detail,
    }


def verify(out: Path, layout=None, blocks=None) -> dict:
    """Audit a project, optionally using actual block states read from its save."""
    try:
        return _verify(Path(out).resolve(), layout, blocks)
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        AttributeError,
        TypeError,
        OverflowError,
    ) as exc:
        raise ValueError(f"macro correspondence: {exc}") from exc
