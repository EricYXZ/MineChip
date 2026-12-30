"""Expansion boards for a signed master kept at its original coordinates."""

from __future__ import annotations

from pathlib import Path
from shutil import copyfile

from rededa import delivery, lvs
from rededa.export import dump
from rededa.export.profiles import target
from rededa.pnr import chip_network as network
from rededa.pnr import logic_link as pnr
from rededa.verify import device_lab as lab
from rededa.verify.chip_network import model

FORMAT = "minechip/link-overlay-1"


def _cut(core, pins, receivers):
    """Expose unconstrained Boolean values at actual, individually checked output sockets.

    The input switches stand in for the sealed output cones during proof ONLY.
    Neither switches nor existing lamps are emitted as part of the extension.
    """
    inputs, outputs, ports = {}, {}, {}
    pads, blocks, assignments = [], [], []
    rows = {tuple(core.pad("output", pin)["contact"]) for pin in pins}
    lamps = {tuple(row[:3]): row for row in core.layout["blocks"] if tuple(row[:3]) in rows}
    mapping = {}
    for j, name in enumerate(pins):
        pad = core.pad("output", name)
        q = tuple(pad["contact"])
        d = lvs.SIDE[pad["facing"]]
        p = lvs.shift(q, d, -1)
        face = network._opposite(d)
        pnr.require(
            pad["contact"] == pad["socket"] and lvs.parse(lamps[q][3])[0] == lvs.LAMP,
            "cut requires a directly powered output lamp",
        )
        key = f"bit_{j}"
        output = f"signal_{j}"
        inputs[key] = p
        outputs[output] = q
        mapping[name] = output
        ports[key] = dict(direction="input", bits=[2 + j])
        ports[output] = dict(direction="output", bits=[2 + j])
        pads.append(dict(name=key, contact=p, socket=q, kind="input", facing=face))
        pads.append(dict(pad, name=output))
        blocks.append([*p, f"lever[face=wall,facing={face}]", "fixture", "cut"])
        blocks.append(lamps[q])
        assignments.append(f"assign {output} = {key};")
    # For each sink the mounted lever and its conductive support are the
    # electrical cut. The lamp substitutes for the support strictly in the
    # proof fixture so we can observe the delivered bit before the core uses it.
    input_pads = {name: core.pad("input", name) for name in receivers}
    sites = {tuple(pad["contact"]) for pad in input_pads.values()}
    inspect = sites | {lvs.shift(p, lvs.DOWN) for p in sites}
    originals = (
        {tuple(row[:3]): row for row in core.layout["blocks"] if tuple(row[:3]) in inspect}
        if inspect
        else {}
    )
    removed = []
    allowed = set()
    for j, (name, pad) in enumerate(input_pads.items()):
        p = tuple(pad["contact"])
        q = tuple(pad["socket"])
        pnr.require(
            lvs.shift(p, lvs.DOWN) not in originals, "occupied mounting site beneath " + name
        )
        key = f"receive_{j}"
        output = f"observed_{j}"
        inputs[key] = p
        outputs[output] = q
        mapping[name] = key
        ports[key] = dict(direction="input", bits=[2 + len(pins) + j])
        ports[output] = dict(direction="output", bits=[2 + len(pins) + j])
        pads.append(dict(pad, name=key))
        pads.append(dict(name=output, contact=q, socket=q, kind="output", facing=pad["facing"]))
        blocks.append(originals[p])
        blocks.append([*q, lvs.LAMP, "fixture", "cut"])
        assignments.append(f"assign {output} = {key};")
        removed.append(originals[p])
        allowed.update((p, lvs.shift(p, lvs.DOWN)))
    # The router emits (and may stagger) escapes in the signed pad order.
    # A bus declaration can differ from the physical order on the pin face.
    # Preserve it through the cut, independent of connection or alias order.
    pad_rank = {tuple(pad["contact"]): i for i, pad in enumerate(core.layout["pads"])}
    pads.sort(key=lambda pad: pad_rank.get(tuple(pad["contact"]), len(pad_rank)))
    top = "MineChipSocketCut"
    formals = ", ".join(f"{v['direction']} wire {k}" for k, v in ports.items())
    unit = f"module {top} ({formals});\n" + "\n".join(assignments) + "\nendmodule"
    layout = dict(
        top=top,
        format="weave/3",
        blocks=blocks,
        pads=pads,
        inputs=inputs,
        outputs=outputs,
        low=core.layout["low"],
        high=core.layout["high"],
        clock=None,
        registers={},
    )
    m = pnr.Master(
        top, unit, layout, lvs.extract(layout), core.pdk, core.seal, [], ports, {}, {top: unit}
    )
    return m, mapping, removed, allowed


def _difference(before, after):
    def collect(rows):
        return {tuple(row[:3]): row[3] for row in rows}

    a = collect(before)
    b = collect(after)
    return dict(
        remove=[[*p, a[p]] for p in sorted(a) if a[p] != b.get(p)],
        install=[[*p, b[p]] for p in sorted(b) if b[p] != a.get(p)],
        retained=sum(v == a.get(p) for p, v in b.items()),
    )


def _fixed(parent, name):
    receipt = lab.read(parent, "closure.json")
    old = lab.read(parent, "report.json")
    pnr.require(
        receipt["format"] == FORMAT
        and receipt["status"] == "BOUNDARY_PROVED"
        and all(
            receipt["files"][f] == lab.digest(lab.local(parent, f))
            for f in ("report.json", "layout.json")
        ),
        "invalid previous expansion board",
    )
    fixed = old["fixed"]
    pnr.require(
        fixed["instance"] == name
        and fixed["signoff_sha256"] == receipt["files"][f"masters/{name}/signoff.json"],
        "overlay reuse requires the same signed core",
    )
    return lab.read(parent, "layout.json"), fixed["signoff_sha256"]


def _assemble(out, spec, replay):
    pnr.require(
        spec["format"] == FORMAT and pnr.identifier(spec["top"]), "invalid extension design"
    )
    names = spec["instances"]
    pnr.require(
        isinstance(names, list)
        and len(names) == len(set(names)) >= 2
        and all(pnr.identifier(k) for k in names),
        "invalid instance list",
    )
    dirs = {k: out / "masters" / k for k in names}
    pnr.require(
        all(p.resolve(strict=True) == p for p in dirs.values()), "redirected master directory"
    )
    root = names[0]
    previous, seal = (
        _fixed(out / "proofs" / "parent", root) if spec["reuse"] else ({"blocks": []}, None)
    )
    masters = {
        k: pnr.read_master(
            p, boundary_only=k == root, previous_seal=seal if not replay and k == root else None
        )
        for k, p in dirs.items()
    }
    core = masters[root]
    pnr.require(
        all(not m.layout.get("clock") for k, m in masters.items() if k != root),
        "extension peripherals must be combinational",
    )
    edges, _ = network.expand(masters, spec["connections"])
    receivers = [pin for _, (inst, pin) in edges if inst == root]
    pins = list(dict.fromkeys(pin for (inst, pin), _ in edges if inst == root))
    pnr.require(seal is None or seal == core.seal, "changed fixed core")
    proxy, mapping, removed, allowed = _cut(core, pins, receivers)
    masters[root] = proxy
    links = [
        f"{a}.{mapping[b] if a == root else b}:{c}.{mapping[d] if c == root else d}"
        for (a, b), (c, d) in edges
    ]
    request = {**spec, "connections": links}
    fixture = network.place(request, masters)
    pnr.require(fixture["masters"][root]["offset"] == (0, 0, 0), "changed core placement")
    board, phy, _, forecast = model(fixture, request, masters)
    cutoff = {tuple(row[:3]) for row in proxy.layout["blocks"]}
    names_by_tag = {
        f"LINK.{root}.{alias}": f"LINK.{root}.{name}" for name, alias in mapping.items()
    }
    patch = [
        [*row[:4], names_by_tag.get(row[4], row[4]), row[5]]
        for row in fixture["blocks"]
        if tuple(row[:3]) not in cutoff or tuple(row[:3]) in allowed
    ]
    die = {axis: core.layout[axis] for axis in ("low", "high")}
    for x, y, z, *_ in patch:
        pnr.require(
            (x, y, z) in allowed
            or not all(a <= q <= b for a, q, b in zip(die["low"], (x, y, z), die["high"])),
            f"overlay enters sealed core at {(x, y, z)}",
        )
    bounds = pnr.box([row[:3] for row in patch])
    size = [b - a + 1 for a, b in zip(bounds["low"], bounds["high"])]
    offset = [b - a for a, b in zip(die["low"], bounds["low"])]
    layout = dict(
        format=FORMAT,
        top=spec["top"],
        brand="MineChip",
        **bounds,
        size=size,
        blocks=patch,
        inputs={k: v for k, v in fixture["inputs"].items() if tuple(v) not in cutoff},
        outputs={k: v for k, v in fixture["outputs"].items() if tuple(v) not in cutoff},
        pads=[p for p in fixture["pads"] if tuple(p["contact"]) not in cutoff],
    )
    if removed:
        layout["replaced"] = removed
    rtl = network.reference(spec["top"], masters, network.expand(masters, links)[0])
    proof = lab.proof(out, rtl, board.top, phy.graph, replay=replay)
    cuts = [
        dict(
            core_pin=name,
            fixture=mapping[name],
            contact=core.pad("output", name)["contact"],
            input=pnr.pin_name(root, f"bit_{j}"),
        )
        for j, name in enumerate(pins)
    ]
    cuts.extend(
        dict(
            core_pin=name,
            fixture=mapping[name],
            contact=core.pad("input", name)["contact"],
            output=pnr.pin_name(root, f"observed_{j}"),
        )
        for j, name in enumerate(receivers)
    )
    fixed = dict(
        instance=root,
        module=core.top,
        offset=[0, 0, 0],
        keepout=die,
        signoff_sha256=core.seal,
        blocks=len(core.layout["blocks"]),
        registers=len(core.layout.get("registers", {})),
        clock=core.layout.get("clock"),
        settle_gt=core.physical.stats["settle_gt"],
    )
    before = {tuple(row[:3]): row for row in previous.get("replaced", [])}
    after = {tuple(row[:3]): row for row in removed}
    delta = _difference(
        previous["blocks"] + [after[p] for p in sorted(after.keys() - before.keys())],
        patch + [before[p] for p in sorted(before.keys() - after.keys())],
    )
    assembly = dict(
        base=f"masters/{root}/layout.json",
        extension="layout.json",
        offset_from_base_min=offset,
        contacts=cuts,
        connections=edges,
        instances={k: v for k, v in fixture["masters"].items() if k != root},
        blocks=fixed["blocks"] + len(patch) - len(removed),
    )
    report = dict(
        format=FORMAT,
        top=board.top,
        scope="input-and-output-sockets" if removed else "socket-to-peripheral",
        fixed=fixed,
        blocks=len(patch),
        size=size,
        offset_from_base_min=offset,
        formal=proof,
        predicted=forecast,
        delay_rt=phy.stats["delay_rt"],
        settle_gt=phy.stats["settle_gt"],
        conservative_sample_gt=fixed["settle_gt"]
        + phy.stats["settle_gt"] * (2 if pins and receivers else 1),
        incremental=dict(
            reused_core_blocks=fixed["blocks"] - len(removed),
            retained=delta["retained"],
            remove=len(delta["remove"]),
            install=len(delta["install"]),
        ),
        game=dict(status="NOT_RUN"),
    )
    for name, data in (
        ("layout.json", layout),
        ("process.json", core.pdk),
        ("physical.json", phy.graph),
        ("proofs/fixture.json", fixture),
        ("proofs/assembly.json", assembly),
        ("proofs/delta.json", delta),
        ("proofs/vectors.json", board.cases),
        ("report.json", report),
    ):
        if replay:
            lab.same(lab.read(out, name), data, name)
        else:
            (out / name).parent.mkdir(exist_ok=True, parents=True)
            dump(out / name, data)
    if replay:
        delivery.audit(out)
    else:
        delivery.export(out, target_version=target(spec["version"]).java)
    receipt = dict(
        format=FORMAT,
        status="BOUNDARY_PROVED",
        scope=report["scope"],
        top=board.top,
        lvs="PASS",
        logic=proof["status"],
        files=lab.manifest(out, report),
    )
    if replay:
        lab.same(lab.read(out, "closure.json"), receipt, "boundary proof receipt")
    else:
        dump(out / "closure.json", receipt)
    return report


def compile_overlay(
    instances, connections, out, *, top="expansion", span=8, version="26.4", reuse=None
):
    out = Path(out).resolve()
    lab.fresh(out)
    pnr.require(
        len(instances) >= 2 and all(pnr.identifier(k) for k in instances), "name each hard macro"
    )
    for name, src in instances.items():
        pnr.archive(src, out / "masters" / name)
    if reuse:
        parent = Path(reuse).resolve(strict=True)
        stage = out / "proofs" / "parent"
        stage.mkdir(parents=True)
        for name in ("closure.json", "report.json", "layout.json"):
            copyfile(lab.local(parent, name), stage / name)
    spec = dict(
        format=FORMAT,
        top=top,
        version=target(version).java,
        span=span,
        instances=list(instances),
        connections=connections,
        reuse=bool(reuse),
    )
    dump(out / "design.json", spec)
    report = _assemble(out, spec, False)
    print(
        f"{top} | {report['incremental']['reused_core_blocks']} fixed + {report['blocks']} new blocks | "
        f"{report['delay_rt']} RT | BOUNDARY_PROVED | {out}",
        flush=True,
    )
    return report


def verify(out):
    out = Path(out).resolve()
    return _assemble(out, lab.read(out, "design.json"), True)
