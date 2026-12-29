"""Join a 64×32 physical instruction mask to a folded register grid.

Place the decoder below the logic, tapping six PC registers one per row.
Reserve the horizontal bit lines before negotiation so that each line can
rise into its own first-stage track without crossing a display lead.
"""

from __future__ import annotations

from .. import program_rom
from ..synth.fabric import Circuit
from ..clocktree import straight
from .layout import TORCH

ADDRESS_DROP = 52


class ProgramCircuit(Circuit):
    """A technology binding added after the general mapper has finished."""

    @property
    def program_pins(self):
        return self.program["data"]

    @property
    def sources(self):
        return [*self.state.values(), *self.inputs.values(), *self.program_pins.values(), *self.ties]

    def as_dict(self):
        program=self.program
        if program.get("socket"):
            # Reusable placement fingerprints must be independent of firmware.
            program={k:v for k,v in program.items() if k!="words"}
        return dict(**super().as_dict(),program_rom=program)


def bind(c, rom):
    """Move the projected data-bus pins inside the circuit boundary."""
    data = rom["data"]
    address = rom["projected_address"]
    words = rom["words"]
    if (data != [f"rom_data[{i}]" for i in range(32)] or not set(data) <= c.inputs.keys()
            or len(set(address)) != len(address) or len(address) != 6
            or not set(address) <= c.state.keys()
            or len(words) != 64 or any(type(w) is not int or not 0 <= w < 2**32 for w in words)):
        raise ValueError("invalid physical program interface")
    c = ProgramCircuit(c.inputs.copy(), c.state, c.clock, c.gates, c.outputs, c.next, c.ties)
    c.program = dict(address=list(address), words=list(words), data={k:c.inputs.pop(k) for k in data})
    if rom.get("socket"):
        c.program["socket"] = True
    return c


def _column(pack):
    sites = [pack.sites[n] for n in pack.plan.c.program["address"]]
    x = sites[0][0]
    az = [z + 4 for _, z in sites]
    if any(i != x for i, _ in sites) or any(b - a < 6 for a,b in zip(az,az[1:])):
        raise ValueError("program address taps require one ordered column at pitch >= 6")
    return x, az


def reserve(pack, nx, nz):
    """Pin 32 readout lanes in a free column west of the program matrix."""
    c = pack.plan.c
    x, az = _column(pack)
    # A readout can share a register row because it lands in a gap
    # between tiles. The router still checks the disjoint wire intervals.
    used_rows = {pack.fixed[0,v] for v in c.inputs.values()}
    rows = [i for i in range(az[-1] // 2 + 2,nz) if i not in used_rows]
    blocked = {u // 2 + i for u, _ in pack.sites.values() for i in range(4)}
    blocked.update(pack.left[0,v] for v in c.inputs.values())
    columns = [i for i in range(min(nx - 1, x // 2 - 68), -1, -1) if i not in blocked]
    if len(rows) < 32 or not columns:
        raise ValueError("no room for 32 instruction tracks under this grid")
    for i, v in enumerate(c.program_pins.values()):
        pack.fixed[0,v] = rows[i]
        pack.left[0,v] = columns[0]

def attach(p):
    """Generate a soldered read port. Probes only observe actual repeaters."""
    pack, c = p.pack, p.plan.c
    x, az = _column(pack)
    y = p.base - 3 - ADDRESS_DROP
    tracks = [(2*pack.spans[0,v].launch, 2*pack.coord[0,v]) for v in c.program_pins.values()]
    xt, dz = tracks[0][0], [z for _,z in tracks]
    if any(u != xt for u, _ in tracks) or xt > x - 136:
        raise ValueError("invalid instruction lift column")
    timing_words = [0xffffffff]*64 if c.program.get("socket") else c.program["words"]
    tile = program_rom.make(timing_words, x=x, y=y, address_z=az, data_z=dz)
    for u, h, z, block, tag, role in tile["blocks"]:
        p.tag, p.role = tag, role
        p.put((u, h, z), block)
    info = dict(format="minechip/program-rom-1", x=x, y=y, address_z=az, data_z=dz,
                address_q=c.program["address"], inputs=tile["inputs"], outputs=tile["outputs"],
                address_probes=[], data_probes=[], rails=[], size=tile["size"], mask_bits=64*32)
    def probe(kind, pos, net):
        info[kind + "_probes"].append(pos)
        p.cells.append(dict(stage=0, id=net, pins=(net,), kind="ROM_" + kind.upper(),
                            pos=pos, bypass=True))
    for i, name in enumerate(c.program["address"]):
        z = az[i]
        tap = p.registers[name]["q"]
        if tap != (x+4, y, z-3):
            raise ValueError("misaligned instruction address tap")
        p.tag, p.role = f"PC.addr[{i}]", "input"
        a,b = (x+2,y,z-3), (x+2,y,z)
        p.solid(a,"input")
        p.solid(b,"input")
        for src, dst in ((tap,a),(a,b),(b,tile["inputs"][i])):
            straight(p,src,dst,"input","support_io")
        probe("address",(x+1,y,z),c.state[name])
    for bit, v in enumerate(c.program_pins.values()):
        z = dz[bit]
        p.tag, p.role = f"ROM.lift[{bit}]", "input"
        point = (xt+3,y+6,z)
        p.solid(point,"input")
        straight(p,tile["outputs"][bit],point,"input","support_io")
        # Three diagonal inverters and twenty-three vertical ones retain
        # positive polarity and land on the existing L0 source conductor.
        u,h,_ = point
        for _ in range(3):
            u -= 1
            p.wall_torch((u,h,z),(-1,0))
            h += 1
            p.solid((u,h,z),"input")
        for level in range(h+1,p.base,2):
            p.put((xt,level,z),TORCH)
            if level+1 != p.base:
                p.solid((xt,level+1,z),"input")
        info["rails"].append((xt,p.base-1,z))
        probe("data",(x-129,y+6,z),v)
    if c.program.get("socket"):
        info["socket"] = True
    p.program_rom = info


def translate(info, dx, dz):
    """Track the final chunk-alignment translation, including every probe."""
    info["x"] += dx
    for key in ("address_z","data_z"):
        info[key] = [z+dz for z in info[key]]
    for key in ("inputs","outputs","address_probes","data_probes","rails"):
        info[key] = [(x+dx,y,z+dz) for x,y,z in info[key]]

def _require(ok, message):
    if not ok:
        raise ValueError("instruction ROM: " + message)


def _check_port(info, nets, layout, e, words):
    """Evaluate the actual address fan-in and both ends of all 32 wires.

    Lane n of each truth vector is word address n. Undeclared logic sources
    in the port cone are errors even if another path masks their logic level.
    """
    from .. import lvs

    x, y = info["x"], info["y"]
    az, dz = info["address_z"], info["data_z"]
    address = [(x+1,y,z) for z in az]
    data = [(x-129,y+6,z) for z in dz]
    rails = list(map(tuple, info["rails"]))
    _require(info["format"] == "minechip/program-rom-1"
             and info["size"] == [131,7,dz[-1]-az[0]+1]
             and info["inputs"] == [[x,y,z] for z in az]
             and info["outputs"] == [[x-130,y+6,z] for z in dz]
             and info["address_probes"] == list(map(list,address))
             and info["data_probes"] == list(map(list,data))
             and info["mask_bits"] == 2048, "incorrect readout pins")
    _require(len(rails) == 32 and all(r == (rails[0][0],y+54,z) for r,z in zip(rails,dz))
             and rails[0][0] <= x-136, "incorrect first-layer landings")
    expected = {p:("ROM_ADDRESS",nets["state"][name]) for p,name in zip(address, info["address_q"],strict=True)}
    expected.update({p:("ROM_DATA",net) for p,net in zip(data,nets["program_rom"]["data"].values(),strict=True)})
    cells = [cell for cell in layout["cells"] if cell.get("kind","").startswith("ROM_")]
    _require(len(cells) == 38 and {tuple(c["pos"]):(c["kind"],c["id"]) for c in cells} == expected,
             "missing or reordered physical taps")
    _require(all(e.kind(p) == "repeater" and p not in e.locks for p in expected)
             and all(e.kind(p) == "redstone_torch" for p in rails), "invalid physical probe device")
    mask = (1 << 64) - 1
    pc = [sum(1 << n for n in range(64) if n >> i & 1) for i in range(6)]
    levels = {e.reg[name]["q"]:v for name,v in zip(info["address_q"], pc, strict=True)}
    def level(p):
        if p in levels:
            return levels[p]
        kind = e.kind(p)
        fan = e.inputs_by_device[p]
        _require(kind == lvs.TIE or (fan and (kind == "repeater" or kind in lvs.TORCH)),
                 f"non-PC source at {p}")
        value = 0
        for driver in fan:
            value |= level(driver)
        levels[p] = mask ^ value if kind in lvs.TORCH else value
        return levels[p]
    for i,p in enumerate(address):
        _require(level(p) == pc[i], f"address line {i} detached from PC")
    for bit,(p,r) in enumerate(zip(data,rails,strict=True)):
        want = sum(1 << n for n,word in enumerate(words) if word >> bit & 1)
        _require(level(p) == want == level(r), f"mismatch on data line {bit}")
        # A wrong connection between identical bits would pass a value-only
        # check. Trace each unbranched riser to the specified raw repeater.
        point = r
        while point != p:
            fan = e.inputs_by_device[point]
            _require(len(fan) == 1, f"disconnected readout line {bit}")
            point = fan[0]
    return max(e.arr[p] for p in rails)


def audit(project, layout, phase, extractor, physical=None):
    """Cross-check the assembled image, mask and electrical port during signoff."""
    import json
    from ..synth.rv32_assembler import assemble, source_name

    path = project / "program-rom.json"
    info = layout.get("program_rom")
    spec = (phase or {}).get("rom")
    socket = (phase or {}).get("socket")
    extra = {}
    if socket:
        from .. import socket_proof
        _require(info and info.get("socket") is True and not spec, "missing firmware socket")
        _,spec = socket_proof.factory(project,phase)
        extra["socket"] = socket_proof.verify(project, layout, phase, physical)
    elif info:
        _require("socket" not in info, "unproved firmware socket")
    _require(bool(spec) == bool(info) == path.is_file(), "missing or unexpected macro")
    if not info:
        return None
    _require(json.loads(path.read_bytes()) == info and info["address_q"] == spec["projected_address"],
             "port placement differs from the certified interface")
    nets = json.loads((project/"netlist.json").read_bytes())
    mapped = nets["program_rom"]
    image_ok = (mapped.get("socket") is True and "words" not in mapped) if socket else (
        mapped.get("words") == spec["words"] and "socket" not in mapped)
    _require(mapped["address"] == info["address_q"] and image_ok
             and list(mapped["data"]) == spec["data"] and not (nets["inputs"].keys() & mapped["data"].keys()),
             "physical instruction bus is not internal")
    words = program_rom.decode(extractor.b, **{k:info[k] for k in ("x","y","address_z","data_z")})
    _require(list(words) == spec["words"], "physical mask differs from machine code")
    assembly = project/("firmware" if socket else "phase")/source_name(layout.get("top"))
    if assembly.is_file():
        image = assemble(assembly.read_text(encoding="utf-8-sig"))
        _require(image.words == words and (assembly.with_suffix(".lst")).read_bytes() == image.listing().encode(),
                 "assembly or listing differs from the saved mask")
    latency = _check_port(info,nets,layout,extractor,words)
    consumers = {v for cell in nets["cells"].values() for v in cell["pins"]}
    live = [i for i,v in enumerate(mapped["data"].values()) if v in consumers]
    _require(bool(live), "unconsumed instruction bus")
    return dict(status="PASS", depth=64, width=32, mask_torches=sum(w.bit_count() for w in words),
                size=info["size"], program_sha256=spec["program_sha256"], read_bits=2048,
                address_pins=6, data_pins=32, used_data_bits=live, latest_rail_rt=latency,
                assembly="PASS" if assembly.is_file() else "NOT_PROVIDED", **extra)
