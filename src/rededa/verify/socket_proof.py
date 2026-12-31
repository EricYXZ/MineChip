"""Prove a single frozen CPU for all values on the physical ROM interface.

There are two independent checks. The factory miter includes the installed
ROM and its wiring. In a second miter each of the 32 *actual* last inverter
outputs becomes an unconstrained input. The PC register names and all Q/D
and lamp terminals stay identical. The clock is sized with every possible
mask contact populated, covering propagation through any subset of sites.
"""

from __future__ import annotations

from hashlib import sha256
import json

from .. import formal, lvs, program_cut, rv32_assembler
from ..pnr.program_rom import Shape


def _require(ok, why):
    if not ok:
        raise ValueError("firmware socket: " + why)


def factory(project, binding, *, source=None):
    """Create or check the closed, factory-image instance of the open RTL."""
    folder = project / "firmware"
    filename = source.name if source is not None else rv32_assembler.source_name(folder)
    if source is not None:
        folder.mkdir()
        (folder / filename).write_bytes(source.read_bytes())
    image = rv32_assembler.assemble((folder / filename).read_text(encoding="utf-8-sig"))
    _require(len(image.words) == rv32_assembler.DEPTH, "incomplete physical instruction image")
    if "firmware_profile" in binding["socket"]:
        from minechip.flash import profile
        profile(binding["socket"]["firmware_profile"]).validate(image.words)
    payload = {
        "program.hex": image.hex().encode("ascii"),
        "program.sv": image.verilog().encode("ascii"),
        "program.bin": image.binary(),
        (folder / filename).with_suffix(".lst").name: image.listing().encode("utf-8"),
    }
    for name, value in payload.items():
        path = folder / name
        if source is not None:
            path.write_bytes(value)
        _require(not path.is_symlink() and path.read_bytes() == value, f"wrong {name}")
    cpu = (project / "phase/projected.sv").read_text(encoding="ascii")
    mounted = program_cut._close(cpu, binding["socket"]["projected_address"], folder / "program.sv")
    target = folder / "factory.sv"
    if source is not None:
        target.write_bytes(mounted)
    _require(target.read_bytes() == mounted, "factory circuit differs from its open CPU")
    if source is None:
        _require((project / "input.sv").read_bytes() == mounted, "wrong closed RTL")
    return target, dict(**binding["socket"], socket=True, words=list(image.words),
                        program_sha256=sha256(payload["program.hex"]).hexdigest())


def _cut(result, info, socket):
    """Replace the physical landing devices. No logical-net hints are used."""
    graph = result.graph
    inputs = graph["inputs"].copy()
    nodes = graph["nodes"].copy()
    _require(bool(socket["data"]) and len(socket["data"]) == len(info["rails"]),
             "incomplete data port")
    for name, rail in zip(socket["data"], info["rails"], strict=True):
        node = result.ids[tuple(rail)]
        _require(name not in inputs and nodes[node][0] == "NOT", "invalid or aliased lift endpoint")
        nodes[node] = ["IN", []]
        inputs[name] = node
    _require(len(inputs) == len(graph["inputs"]) + len(socket["data"]), "incomplete data port")
    return dict(graph, inputs=inputs, nodes=nodes)


def prove(project, top, physical, info, socket, timeout_ms):
    proof = formal.prove([project/"phase"/"projected.sv"], top, _cut(physical, info, socket),
                         project/"socket-formal", timeout_ms=timeout_ms, proof_engine="redproof-native")
    _require(proof["status"] == "PROVED", f"open CPU proof failed: {proof.get('reason',proof['status'])}")
    return proof


def verify(project, layout, phase, physical):
    source = project / "phase" / "projected.sv"
    directory = project / "socket-formal"
    proof = json.loads((directory / "equivalence.json").read_bytes())
    info = layout["program_rom"]
    socket = phase["socket"]
    _require(proof["top"] == phase["top"] == layout["top"] and proof["status"] == "PROVED"
             and proof["proof_engine"] == "redproof-native"
             and proof["checked_bits"] == len(layout["registers"]) + len(layout["outputs"])
             and proof["data_bits"] == len(socket["data"]) + len(layout["inputs"]) - 1
             and (directory/"rtl"/"gold.sv").read_bytes() == source.read_bytes(), "open CPU proof binding differs")
    checked = formal.replay_redproof(directory, _cut(physical, info, socket), proof, [source], timeout_ms=600000)
    return dict(status="PROVED", checked_bits=checked["checked_bits"], miter=checked["miter_sha256"],
                free_instruction_bits=len(socket["data"]), cpu_sha256=phase["projected_sha256"])


def mask_positions(info):
    """Only on/off torch sites. Strength programming uses two references per digit."""
    shape=Shape.pins(info)
    first=4*(shape.width//4) if info.get("hex") else 0
    for row in range(shape.depth):
        for bit,z in enumerate(info["data_z"]):
            if bit>=first:
                yield row,bit,(info["x"] - 2*(row+1),info["y"]+5,z)


def paint(chip):
    """From the fully populated timing template remove contacts for zero bits."""
    words = chip.plan.c.program["words"]
    if chip.program_rom.get("hex"):
        from ..pnr import hex_program
        hex_program.paint(chip.blocks,chip.program_rom,words)
    for row, bit, point in mask_positions(chip.program_rom):
        _require(chip.blocks[point] == "redstone_torch", "unpopulated timing template")
        if not (words[row] >> bit & 1):
            for mapping in (chip.blocks, chip.tags, chip.classes):
                del mapping[point]
            x,y,z=point
            chip.blocks[x,y+1,z]="cyan_concrete" if bit%8 else "light_blue_concrete"


def bounds(stats, info):
    tree = stats["cts"]
    holds = [p["hold_rt"] for p in stats["clock_paths"].values() if p["hold_rt"] is not None]
    # An exclusively external data/enable cone has no launch-to-capture
    # feedback path. Publish that fact, never manufacture a hold margin.
    shape=Shape.pins(info)
    voltage={}
    if info.get("hex"):
        voltage=dict(editable_contacts=shape.depth*(2*(shape.width//4)+shape.width%4),
                     strength_channels=shape.width//4)
    return dict(contacts=shape.contacts, delay_rt=stats["delay_rt"], min_half_rt=tree["min_half_rt"],
                feedback_rt=tree["feedback_rt"], hold_rt=min(holds, default=None),
                skew_rt=tree["skew_rt"],**voltage, **({"hold_paths": 0} if not holds else {}))


def hold_safe(envelope):
    value = envelope.get("hold_rt")
    return ((type(value) is int and value > 0)
            or ("hold_rt" in envelope and value is None and envelope.get("hold_paths") == 0))


def _isolate_mask(info, extractor):
    """Prove that no possible torch contact can bypass a free data pin.

    On the populated template all contacts are present simultaneously.
    A constant factory column would otherwise conceal a second fanout
    that becomes observable only after a later edit.
    """
    devices = extractor.inputs_by_device
    rails = {tuple(p) for p in info["rails"]}
    allowed = set()
    for point, probe in zip(info["rails"], info["data_probes"], strict=True):
        p, stop = tuple(point), tuple(probe)
        while p != stop:
            _require(p not in allowed and len(devices[p]) == 1, "shared or broken lift")
            allowed.add(p)
            p = devices[p][0]
    active = {p for _, _, p in mask_positions(info)}
    shape = Shape.pins(info)
    total=shape.contacts
    if info.get("hex"):
        mixed=extractor.hybrid_rom
        _require(mixed is not None and not mixed.partial and all(
                 tuple(info["data_probes"][i])==p for p,i in mixed.output_bits.items()),
                 "program output bypasses a physical ADC")
        active.update(mixed.contacts)
        allowed.update(mixed.devices)
        total=shape.depth*(2*(shape.width//4)+shape.width%4)
    _require(len(rails) == shape.width and len(active) == total, "incomplete mask template")
    x, y = info["x"], info["y"]
    low, high = info["data_z"][0], info["data_z"][-1]
    reached = set()
    for p in extractor.order:
        if p in active or not any(q in active for q in devices[p]):
            continue
        if p in rails:
            reached.add(p)
            continue
        a, b, z = p
        _require(p in allowed or (x - shape.span <= a <= x and b == y + 6 and low <= z <= high),
                 f"program contact has a path outside the socket at {p}")
        active.add(p)
    _require(reached == rails, "some landing devices cannot be programmed")


def all_masks(layout, report):
    """Re-extract the union of every possible data arc, before normal signoff."""
    blocks = lvs.layout_blocks(layout)
    if layout["program_rom"].get("hex"):
        from . import hybrid_rom
        mixed=hybrid_rom.inspect(layout,blocks)
        # The physical reference cone always exists. The all-ones image has
        # both reference levels at zero and every legacy tail torch present.
        for point in mixed.contacts:
            blocks[point]="composter[level=0]"
    for _,_,point in mask_positions(layout["program_rom"]):
        _require(blocks.get(point) in (None, "redstone_torch"), "invalid mask site")
        blocks[point] = "redstone_torch"
    extractor = lvs.Extractor(layout,blocks)
    envelope = bounds(extractor.extract().stats, layout["program_rom"])
    if layout["program_rom"].get("direct"):
        _isolate_mask(layout["program_rom"], extractor)
    _require(report["core"].get("socket_timing") == envelope
             and layout["oscillator"]["half_rt"] >= envelope["min_half_rt"]
             and report["period_gt"] >= 2 * envelope["delay_rt"] + 16
             and envelope["skew_rt"] == 0 and hold_safe(envelope), "clock not safe for all ROM images")
    return envelope
