"""Default fabrication outputs, in order: Litematica, vanilla structure, optional world.

The wiring, addressing and program mask come from the same coordinate table.
The hardware exports include every non-air circuit block and pad. World-only
tour platforms and signs stay separate. All positions in the interchange
formats are relative to the minimum corner, including for negative layouts.
"""

from __future__ import annotations

import argparse
import csv
from contextlib import nullcontext
from functools import lru_cache
import hashlib
import io
import json
import math
from pathlib import Path
import re
import tempfile
import zipfile

import nbtlib as nbt

from .. import anvil
from ..export import construction
from ..export.profiles import DEFAULT, PROFILES, add_target_option, target as select_target
from ..export.transform import ANGLES, replacements, rotate_ports, transform

FORMAT = "minechip/implementation-1"
COMPONENTS = ("litematic", "nbt", "parts", "datapack")
VERSION = DEFAULT.data_version


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def _json(data):
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _sha(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


@lru_cache(maxsize=16384)
def _state(value):
    name,props=anvil._parse(value)
    if name=="composter" and "level" not in props:
        props={"level":"0",**props}
    return anvil._state(name,props)


def _physical(layout):
    table={}
    for row in layout.pop("blocks"):
        x,y,z,block=row[:4]
        point=(x,y,z)
        _need(all(type(a) is int for a in point) and point not in table, f"invalid voxel at {point}")
        state=_state(block)
        _need(not state.startswith(("air","command_block","chain_command_block","repeating_command_block")),
              f"unexpected non-circuit material at {point}")
        table[point]=state
    _need(table,"empty circuit")
    low=tuple(min(q[i] for q in table) for i in range(3))
    high=tuple(max(q[i] for q in table) for i in range(3))
    return table,low,high


def _entity(signal):
    return nbt.Compound(id=nbt.String("minecraft:comparator"), OutputSignal=nbt.Int(signal))


def _park(layout,blocks):
    """Set data rails, torches and clock locks to their reset-free resting state.

    Master latches are transparent, slave latches retain Q. Never initialize
    a device from a firmware trace or an expected output vector.
    """
    from .. import lvs
    e=lvs.Extractor(layout,blocks)
    e.extract()
    from ..verify.levels import settled, passive_levels
    initial=layout.get("idle_state",{})
    _need(not any(initial.values()) or layout.get("initial_state"),
          "nonzero parking requires a verified register preset")
    values=settled(e,{},initial)
    passive_levels(e,values)
    hybrid=e.hybrid_rom.levels(values) if e.hybrid_rom else {}
    @lru_cache(maxsize=8192)
    def update(raw, high, locked):
        kind,attrs=anvil._parse(raw)
        field="lit" if kind in lvs.TORCH or kind=="redstone_lamp" else "powered"
        flags={field:"true" if high else "false"}
        if kind=="repeater":
            flags["locked"]="true" if locked else "false"
        return anvil._state(kind,{**attrs,**flags})
    for q,value in values.items():
        kind=e.kind(q)
        if kind in lvs.TORCH or kind in ("lever","redstone_lamp","repeater","comparator",lvs.RAIL):
            blocks[q]=update(blocks[q],bool(value),q in e.locks and bool(values[e.locks[q]]))
        elif kind in (lvs.BULB,lvs.TRAP):
            flag="true" if value else "false"
            attrs=anvil._parse(blocks[q])[1]
            flags=dict(lit=flag,powered="false") if kind==lvs.BULB else dict(open=flag,powered=flag)
            blocks[q]=anvil._state(kind,{**attrs,**flags})
    contacts=anvil._wall_contacts(layout)
    for q,value in values.items():
        if e.kind(q)==lvs.WALL:
            attrs=anvil._parse(blocks[q])[1].copy()
            attrs["up"]="true" if value else "false"
            if q in contacts:
                attrs[contacts[q]]="low" if value else "none"
            blocks[q]=anvil._state(lvs.WALL,attrs)
    # A wall segment reaches the full height only on arms also present
    # on the wall just above it. This matters at every folded-axis turn.
    for q,kind in e.kinds.items():
        if kind != lvs.WALL:
            continue
        above=lvs.shift(q,lvs.UP)
        if e.kind(above)==kind:
            attrs=anvil._parse(blocks[q])[1].copy()
            higher=anvil._parse(blocks[above])[1]
            for side in ("east","west","north","south"):
                if attrs.get(side) in ("low","tall"):
                    attrs[side]="tall" if higher.get(side) in ("low","tall") else "low"
            blocks[q]=anvil._state(kind,attrs)
    return {q:hybrid.get(q,15*value) for q,value in values.items() if e.kind(q)=="comparator"}


def _snapshot(layout, world=None, words=None):
    """Use a fabricated image if requested. Only select registered circuit sites."""
    blocks,low,high=_physical(layout)
    rom=layout.get("program_rom")
    if words is not None:
        from ..verify.socket_proof import mask_positions
        _need(rom and rom.get("socket"), "only a reusable instruction socket may receive another image")
        from ..pnr.program_rom import Shape
        words = Shape.pins(rom).validate(words)
        if "hex" in rom:
            from ..pnr import hex_program
            # Validate the original socket before honoring any editable positions.
            hex_program.decode(blocks,rom)
            for q,raw in hex_program.edits(rom,words):
                if raw=="air":
                    blocks.pop(q,None)
                else:
                    blocks[q]=_state(raw)
        else:
            for row,bit,q in mask_positions(rom):
                if words[row]>>bit&1:
                    blocks[q]=_state("redstone_torch")
                else:
                    blocks.pop(q,None)
    if world is not None:
        saved=anvil._scan(world,low,high,0)
        for q,old in blocks.items():
            cell=saved.blocks.get(q,"air")
            a,pa=anvil._parse(old)
            b,pb=anvil._parse(_state(cell))
            _need(a==b and all(pa.get(k)==pb.get(k) for k in ("facing","delay","mode","face","half","level")),
                  f"saved circuit differs at {q}: {old} vs {cell}")
            blocks[q]=_state(cell)
        signals=saved.comparators
        del saved
    elif layout.get("format")=="minechip/event-layout-1":
        from ..verify.events import Extracted
        blocks,signals=Extracted(layout,blocks).parked()
        layout["calculated_idle"]=True
    elif layout.get("format")=="minechip/hex-layout-1":
        from ..verify.hex import Extracted
        blocks,signals=Extracted(layout,blocks).parked()
        layout["calculated_idle"]=True
    elif layout.get("format")=="minechip/composter-board-1":
        from .. import composter_socket
        info=layout["analog_rom"]
        signals={tuple(r[:3]):r[3] for r in info["comparator_signals"]}
        _need(all(type(v) is int and 0<=v<=15 and blocks[p].startswith("comparator[")
                  for p,v in signals.items()), "invalid comparator signal")
        _need(len(signals)==sum(b.startswith("comparator[") for b in blocks.values()),
              "missing analog comparator state")
        recovered=composter_socket.recover(blocks,info)
        _need(hashlib.sha256("".join(f"{w:08x}\n" for w in recovered).encode()).hexdigest()
              ==info["program_sha256"],"incorrect composter program")
        layout["calculated_idle"]=True
    elif (layout.get("format") in ("weave/2", "weave/3") and not layout.get("sram") and not layout.get("memories")
            and not layout.get("instances") and not layout.get("macro") and "registers" in layout):
        signals=_park(layout,blocks)
        layout["calculated_idle"]=True
    else:
        signals={}
    entities={q:_entity(signals.get(q,0)) for q,v in blocks.items() if v.startswith("comparator[")}
    if layout.get("format")=="minechip/hex-layout-1":
        entities.update({q:nbt.Compound(id=nbt.String("minecraft:barrel"),Items=nbt.List[nbt.Compound]())
                         for q,v in blocks.items() if v.startswith("barrel[")})
    if rom:
        from .. import program_rom
        if "hex" in rom:
            from ..pnr import hex_program
            found=hex_program.decode(blocks,rom)
        else:
            found=program_rom.decode(blocks,**{key:rom[key] for key in ("x","y","address_z","data_z")})
        if words is not None:
            _need(tuple(words)==found,"wrong mask in the projection")
        layout["program_sha256"]=hashlib.sha256(program_rom.Shape.pins(rom).hex(found)).hexdigest()
    return blocks,entities,low,high


def check_parked(layout,world):
    """Require every parked device state and comparator signal to match the save."""
    parked,signals,*_=_snapshot(dict(layout))
    saved,actual,*_=_snapshot(dict(layout),world=world)
    for q,state in parked.items():
        _need(saved.get(q)==state and signals.get(q)==actual.get(q),
              f"parked layout differs from the power-on save at {q}")


def _check(result,block_map,entities,size,profile=DEFAULT):
    _need(result["data_version"] == profile.data_version, "wrong exported DataVersion")
    if "version" in result:
        _need(result["version"] == profile.schematic_version, "wrong Litematica target format")
    _need(tuple(result["size"])==tuple(size),"wrong exported dimensions")
    decoded=result["blocks"]
    _need(len(decoded)==len(block_map),"wrong exported block count")
    for q,expected in block_map.items():
        if q not in decoded or _state(decoded[q])!=expected:
            raise ValueError(f"hardware round trip at {q}: {expected!r} vs {decoded.get(q)!r}")
    found=result["block_entities"]
    _need(found.keys()==entities.keys(),"wrong block entity positions")
    for pos,expected in entities.items():
        payload=dict(found[pos])
        for key,value in zip("xyz",pos,strict=True):
            if key in payload:
                _need(int(payload.pop(key))==value,"relocated block entity")
        _need(payload==expected,f"wrong block entity data at {pos}")


def _dim(lo,hi):
    return [b-a+1 for a,b in zip(lo,hi,strict=True)]


def _file(record):
    return dict(name=record.name,bytes=record.stat().st_size,sha256=_sha(record))


def _add(z,name,data):
    info=zipfile.ZipInfo(name,(1980,1,1,0,0,0))
    z.writestr(info,data,compress_type=zipfile.ZIP_DEFLATED,compresslevel=6)


def _parts(path, pack, top, low, high, blocks, entities, profile, *, step=48):
    """Small, individually reloadable structure files for vanilla structure blocks."""
    from .. import structure_nbt as structure
    _need(1<=step<=48,"invalid vanilla structure grid")
    groups={}
    for pos in blocks:
        delta=tuple((v-a)//step*step for a,v in zip(low,pos,strict=True))
        groups.setdefault(delta,[]).append(pos)
    basename=top.lower()
    rows=[]
    with (tempfile.TemporaryDirectory(dir=path.parent) as temp,
          zipfile.ZipFile(path,"x") as z, zipfile.ZipFile(pack, "x") as data):
        for index,delta in enumerate(sorted(groups,key=lambda p:(p[1],p[2],p[0]))):
            lo=tuple(a+b for a,b in zip(low,delta,strict=True))
            hi=tuple(min(a+step-1,b) for a,b in zip(lo,high,strict=True))
            selected={p:blocks[p] for p in groups[delta]}
            tile_entities={p:entities[p] for p in selected if p in entities}
            name=f"{basename}/p{index:04d}"
            file=Path(temp)/f"p{index:04d}.nbt"
            structure.write(file,name=name,low=lo,high=hi,blocks=selected,
                            block_entities=tile_entities,data_version=profile.data_version)
            _check(structure.read(file,origin=lo),selected,tile_entities,_dim(lo,hi),profile)
            rows.append([f"minechip:{name}",*delta,*_dim(lo,hi),len(selected),_sha(file)])
            payload=file.read_bytes()
            member=f"minechip/{profile.structures}/{name}.nbt"
            _add(z,"generated/"+member,payload)
            _add(data,"generated/"+member,payload)
            _add(data,"data/"+member,payload)
            file.unlink()
        stream=io.StringIO(newline="")
        writer=csv.writer(stream)
        writer.writerow(("name","dx","dy","dz","size_x","size_y","size_z","blocks","sha256"))
        writer.writerows(rows)
        for archive in (z, data):
            _add(archive,"placements.csv",stream.getvalue().encode("ascii"))
        for key, payload in construction.pack_entries(top, profile, rows).items():
            _add(data, key, payload)
        _add(z,"README.txt",(
            f"Minecraft Java {profile.java}\n"
            "Copy generated/ into the target world's directory while the world is closed.\n"
            "Use an empty volume. Each placement offset in placements.csv is relative to the same low corner.\n"
            "Each tile is at most 48 x 48 x 48. Position the structure block near its own tile.\n"
            "Leave RUN and CLK off. Independent pastes can trigger redstone during construction.\n"
            "Use the separately qualified save to reproduce the verified power-on state.\n"
        ).encode())
    _need(sum(row[-2] for row in rows)==len(blocks),"incomplete structure split")
    return dict(parts=dict(**_file(path),count=len(rows),max_axis=step),
                datapack=dict(**_file(pack),count=len(rows),command="/function "+construction.function_name(top)))


def _local(coords,low):
    return [v-a for v,a in zip(coords,low,strict=True)]


def _manifest(layout, path, blocks, entities, low, high, files, state, profile, angle, colors, at, *, legacy=False):
    coords={}
    for table in ("inputs","outputs"):
        pins=layout.get(table,{})
        if not isinstance(pins,dict):
            prefix="a" if table=="inputs" else "d"
            if table=="inputs" and layout.get("levers"):
                pins=layout["levers"]
            pins={f"{prefix}[{i}]":v for i,v in enumerate(pins)}
        coords[table]={k:_local(v,low) for k,v in pins.items()}
    if layout.get("oscillator"):
        coords["run"]=_local(layout["oscillator"]["run"],low)
    if layout.get("program_rom"):
        rom=layout["program_rom"]
        coords["program_rom"]=dict(
            address_probes=[_local(q,low) for q in rom["address_probes"]],
            data_probes=[_local(q,low) for q in rom["data_probes"]],
            word_0_x=rom["x"]-low[0]-2,word_step_x=-2,mask_y=rom["y"]-low[1]+5,
            bit_z=[z-low[2] for z in rom["data_z"]],program_sha256=layout["program_sha256"])
        if "hex" in rom:
            from ..pnr import hex_program
            from ..pnr.program_rom import Shape
            shape=Shape.pins(rom)
            first=shape.width//4*4
            roles={tuple(cell[k]):k for channel in rom["hex"]["channels"]
                   for cell in channel["rows"] for k in ("hi","lo")}
            entry=coords["program_rom"]
            entry.update(format="minechip/hex-mask-1",width=shape.width,depth=shape.depth,
                         first_binary_bit=first,reference_order=["hi","lo"],
                         bit_z=entry["bit_z"][first:],
                         contacts=[dict(row=r,bit=b,role=roles[q] if b<first else "binary",
                                        position=_local(q,low))
                                   for r,b,q in hex_program.contacts(rom)])
    if layout.get("analog_rom"):
        rom=layout["analog_rom"]
        coords["composter_rom"]=dict(program_sha256=rom["program_sha256"],
            address_probes=[_local(q,low) for q in rom["address_probes"]],
            data_probes=[_local(q,low) for q in rom["data_probes"]],
            cells=[[_local(q,low) for q in row] for row in rom["cells"]])
    rotate_ports(coords, layout)
    record=dict(format=FORMAT,status="PASS",top=layout["top"],data_version=profile.data_version,
                source_layout_sha256=_sha(path),state=state,low=list(low),high=list(high),
                size=_dim(low,high),blocks=len(blocks),block_entities=len(entities),
                origin="minimum-xyz",ports=coords,files=files)


    if legacy:
        return record
    if "initial_state" in layout:
        record["power_on"]=dict(registers=layout["idle_state"],outputs=layout["idle_outputs"])
    process_file=path.with_name("process.json")
    process=json.loads(process_file.read_bytes()).get("process") if process_file.is_file() else None
    record.update(target=profile.describe(), process=process or layout.get("format","unspecified"),
                  rotation=angle, replacements=colors, materials=construction.materials(blocks),
                  construction=construction.loading(low if at is None else at, record["size"]))
    if "datapack" in files:
        controls=[coords.get("run"),coords["inputs"].get(layout.get("clock"))]
        for pin in controls:
            if pin is not None:
                point=tuple(a+b for a,b in zip(low,pin,strict=True))
                kind,attrs=anvil._parse(blocks.get(point,"air"))
                _need(kind=="lever" and attrs.get("powered","false")=="false",
                      "assembly requires RUN and CLK levers off")
    if "_transform_lvs" in layout:
        record["transform_lvs"]=layout["_transform_lvs"]
    guide=construction.guide(record)
    record["guide"]=dict(name="construction.txt",bytes=len(guide),sha256=hashlib.sha256(guide).hexdigest())
    return record


def export(project, *, dest=None, world=None, words=None, target_version=DEFAULT.java,
           rotate=0, replace=(), at=None):
    """Export a chip without requiring Minecraft or a second RTL compilation."""
    from .. import litematic, structure_nbt

    project=Path(project).resolve()
    path=project/"layout.json"
    layout=json.loads(path.read_bytes())
    top=layout["top"]
    _need(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",top),"invalid top name")
    folder=Path(dest) if dest is not None else project/"exports"
    _need(not folder.is_symlink(),"redirected export directory")
    folder.mkdir(parents=True,exist_ok=True)
    profile=select_target(target_version)
    colors=replacements(replace)
    blocks,entities,low,high=_snapshot(layout,world,words)
    blocks,entities,high=transform(layout,blocks,entities,low,high,rotate,colors)
    state="parked-world" if world is not None else ("parked-layout" if layout.get("calculated_idle") else "construction")
    size=_dim(low,high)
    common=dict(name=top,low=low,high=high,blocks=blocks,block_entities=entities,data_version=profile.data_version)
    with tempfile.TemporaryDirectory(prefix=".export-",dir=folder) as tmp:
        root=Path(tmp)
        projection=root/(top+".litematic")
        structure=root/(top.lower()+".nbt")
        litematic.write(projection,description="MineChip RTL to redstone · Java "+profile.java,**common)
        _check(litematic.read(projection,origin=low),blocks,entities,size,profile)
        structure_nbt.write(structure,**common)
        _check(structure_nbt.read(structure,origin=low),blocks,entities,size,profile)
        files={"litematic":_file(projection),"nbt":_file(structure)}
        if max(size)>48:
            files.update(_parts(root/(top.lower()+"-structures.zip"),root/(top.lower()+"-datapack.zip"),
                                top,low,high,blocks,entities,profile))
        record=_manifest(layout,path,blocks,entities,low,high,files,state,profile,rotate,colors,at)
        guide=root/"construction.txt"
        guide.write_bytes(construction.guide(record))
        manifest=root/"implementation.json"
        manifest.write_bytes(_json(record))
        staged=[*(root/f["name"] for f in files.values()),guide,manifest]
        from minechip.paths import WEB, desktop_mode
        if not desktop_mode() and (WEB/"layers.html").is_file():
            from ..export import layers
            sheet=root/"layers.html"
            layers.render(sheet,record,blocks,entities)
            staged.insert(-1,sheet)
        for item in staged:
            target=folder/item.name
            _need(not target.is_symlink() and (not target.exists() or target.is_file()),"redirected output")
        for item in staged:
            item.replace(folder/item.name)
    return record


def paths(project,report):
    return [str(Path(project)/"exports"/item["name"]) for item in report["files"].values()]


def _audit_parts(file, low, high, blocks, entities, top, count, profile, pack=None):
    """Reassemble from the actual ZIP table without extracting any issuer paths."""
    from .. import structure_nbt

    groups={}
    for q in blocks:
        delta=tuple((v-a)//48*48 for a,v in zip(low,q,strict=True))
        groups.setdefault(delta,[]).append(q)
    with (zipfile.ZipFile(file) as archive, tempfile.TemporaryDirectory() as temp,
          zipfile.ZipFile(pack) if pack else nullcontext() as data):
        members=archive.namelist()
        rows=[]
        checked=set()
        def match(key, contents):
            if data is None:
                return
            _need(key in data.NameToInfo and data.getinfo(key).file_size == len(contents)
                  and data.read(key) == contents, f"changed datapack member: {key}")
            checked.add(key)
        _need(len(set(members))==len(members)==len(groups)+2,"duplicate or missing structure parts")
        _need(archive.getinfo("placements.csv").file_size<32*1024**2,"excessive placement list")
        placements=archive.read("placements.csv")
        reader=csv.reader(io.StringIO(placements.decode("ascii")),strict=True)
        _need(next(reader,None)==["name","dx","dy","dz","size_x","size_y","size_z","blocks","sha256"],
              "wrong placements header")
        _need(len(groups)==count and "README.txt" in members,"incomplete parts bundle")
        for index,delta in enumerate(sorted(groups,key=lambda q:(q[1],q[2],q[0]))):
            lo=tuple(v+d for v,d in zip(low,delta,strict=True))
            hi=tuple(min(v+47,end) for v,end in zip(lo,high,strict=True))
            name=f"{top.lower()}/p{index:04d}"
            member=f"minechip/{profile.structures}/{name}.nbt"
            _need("generated/"+member in members,"missing structure part")
            item=archive.getinfo("generated/"+member)
            _need(item.file_size<64*1024**2,"excessive structure part")
            raw=archive.read(item)
            row=[f"minechip:{name}",*delta,*_dim(lo,hi),len(groups[delta]),hashlib.sha256(raw).hexdigest()]
            _need(next(reader,None)==list(map(str,row)),"change to structure placement or slice")
            target=Path(temp)/"part.nbt"
            target.write_bytes(raw)
            positions={q:blocks[q] for q in groups[delta]}
            _check(structure_nbt.read(target,origin=lo),positions,
                   {q:entities[q] for q in positions if q in entities},_dim(lo,hi),profile)
            rows.append(row)
            match("generated/"+member, raw)
            match("data/"+member, raw)
        _need(next(reader,None) is None,"unexpected structure placements")
        if data is not None:
            match("placements.csv", placements)
            for key,contents in construction.pack_entries(top,profile,rows).items():
                match(key,contents)
            _need(len(data.infolist())==len(checked),"unexpected or duplicate datapack members")


def audit(project,folder=None,*,world=None,words=None,target_version=None,rotate=None,replace=None,at=None):
    """Recheck an exported implementation against the selected physical source."""
    from .. import litematic, structure_nbt
    project=Path(project).resolve()
    folder=Path(folder) if folder else project/"exports"
    path=project/"layout.json"
    layout=json.loads(path.read_bytes())
    record=json.loads((folder/"implementation.json").read_bytes())
    _need(isinstance(record,dict) and isinstance(record.get("target",{}),dict)
          and isinstance(record.get("construction",{}),dict) and isinstance(record.get("files"),dict),
          "incorrect implementation manifest")
    legacy="target" not in record
    profile=select_target(DEFAULT.java if legacy else record["target"].get("java"))
    angle=record.get("rotation",0)
    colors=replacements(record.get("replacements",{}))
    placement=record.get("construction",{}).get("origin")
    _need(target_version is None or target_version==profile.java, "wrong target version")
    _need(rotate is None or angle==rotate, "wrong rotation")
    _need(replace is None or colors==replacements(replace), "wrong material replacements")
    _need(at is None or list(at)==placement, "wrong placement")
    if record["state"]=="parked-world" and world is None:
        receipt=json.loads((project/"closure.json").read_bytes())
        world=project/(layout["top"]+".zip")
        _need(receipt["status"]=="CLOSED" and _sha(world)==receipt["archive_sha256"],"changed parked world")
    blocks,entities,low,high=_snapshot(layout,world,words)
    blocks,entities,high=transform(layout,blocks,entities,low,high,angle,colors)
    size=_dim(low,high)
    top=layout["top"]
    _need(re.fullmatch("[A-Za-z_][A-Za-z0-9_]*",top),"invalid top")
    files={}
    for key,name,tool in (("litematic",top+".litematic",litematic),("nbt",top.lower()+".nbt",structure_nbt)):
        file=folder/name
        _need(not file.is_symlink() and _file(file)==record["files"][key],"changed "+key+" artifact")
        _check(tool.read(file,origin=low),blocks,entities,size,profile)
        files[key]=_file(file)
    if max(size)>48:
        file=folder/(top.lower()+"-structures.zip")
        fields=record["files"]["parts"]
        _need(not file.is_symlink() and fields==dict(**_file(file),count=fields["count"],max_axis=48),
              "changed parts bundle")
        files["parts"]=fields
        pack=None
        if not legacy:
            pack=folder/(top.lower()+"-datapack.zip")
            _need(not pack.is_symlink(),"redirected datapack")
            files["datapack"]=dict(**_file(pack),count=fields["count"],command="/function "+construction.function_name(top))
        _audit_parts(file,low,high,blocks,entities,top,fields["count"],profile,pack)
    status="parked-world" if world is not None else ("parked-layout" if layout.get("calculated_idle") else "construction")
    expected=_manifest(layout,path,blocks,entities,low,high,files,status,profile,angle,colors,placement,legacy=legacy)
    if not legacy:
        guide=folder/"construction.txt"
        _need(not guide.is_symlink() and _file(guide)==expected["guide"], "changed construction guide")
    _need(json.dumps(record,sort_keys=True)==json.dumps(expected,sort_keys=True),"incorrect implementation manifest")
    return record


def main(argv=None):
    p=argparse.ArgumentParser(prog="minechip export",description=__doc__)
    p.add_argument("project",type=Path,nargs="?")
    p.add_argument("--list-targets",action="store_true",help="list Java editions and block capabilities")
    add_target_option(p,default=None)
    p.add_argument("--at",type=int,nargs=3,metavar=("X","Y","Z"),help="placement of the minimum corner for loading instructions")
    p.add_argument("--rotate",type=int,choices=ANGLES,help="clockwise degrees as seen from above")
    p.add_argument("--replace",action="append",metavar="OLD=NEW",help="substitute a color within one electrical class")
    p.add_argument("--burn",type=Path,help="export another image on the same hardware")
    p.add_argument("--out",type=Path,help="default: PROJECT/exports or BURN/exports")
    p.add_argument("--verify",action="store_true",help="read all existing formats and reassemble the parts")
    p.add_argument("--settled",action="store_true",help="record quiescent block states from a verified world")
    args=p.parse_args(argv)
    if args.list_targets:
        print(json.dumps([p.describe() for p in PROFILES.values()],indent=2))
        return 0
    if not args.project:
        p.error("provide a project or --list-targets")
    project=args.project.resolve()
    world=None
    words=None
    dest=args.out or (args.burn or project)/"exports"
    if args.burn:
        from minechip import flash
        flash.verify_burn(project,args.burn)
        words = flash.archived_image(project, args.burn).words
        _need(not args.settled,"newly burned masks must first settle in Minecraft")
    elif args.settled:
        closure=json.loads((project/"closure.json").read_bytes())
        world=project/(closure["top"]+".zip")
        _need(closure["status"]=="CLOSED" and _sha(world)==closure["archive_sha256"],
              "a verified world is required")
    if args.verify:
        record=audit(project,dest,world=world,words=words,target_version=args.target_version,
                     rotate=args.rotate,replace=args.replace,at=args.at)
    else:
        record=export(project,dest=dest,world=world,words=words,target_version=args.target_version or DEFAULT.java,
                      rotate=args.rotate or 0,replace=args.replace or (),at=args.at)
    for item in record["files"].values():
        print(dest/item["name"])
    if "guide" in record:
        print(dest/record["guide"]["name"])
    if not args.verify and (dest/"layers.html").is_file():
        print(dest/"layers.html")
    print(f"PASS | {record['blocks']} blocks | {math.prod(record['size'])} voxel envelope")
    return 0
