"""Default fabrication outputs, in order: Litematica, vanilla structure, optional world.

The wiring, addressing and program mask come from the same coordinate table.
The hardware exports include every non-air circuit block and pad. World-only
tour platforms and signs stay separate. All positions in the interchange
formats are relative to the minimum corner, including for negative layouts.
"""

from __future__ import annotations

import argparse
import csv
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

from . import anvil

FORMAT = "minechip/implementation-1"
COMPONENTS = ("litematic", "nbt", "parts")
VERSION = 5136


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
    from . import lvs
    e=lvs.Extractor(layout,blocks)
    e.extract()
    values=dict(getattr(e,"idle_ring",{}))
    values.update(dict.fromkeys(e.inputs,0))
    for name,r in e.reg.items():
        q=layout.get("idle_state",{}).get(name,0)
        _need(q==0,"only zero-start register banks can be auto-parked")
        values[r["q"]]=values[r["slave"]]=q
    for p in e.order:
        if p not in values:
            incoming=any(values[t] for t in e.inputs_by_device[p])
            values[p]=int(incoming) ^ int(e.kind(p) in lvs.TORCH)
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
        if kind in lvs.TORCH or kind in ("lever","redstone_lamp","repeater","comparator"):
            blocks[q]=update(blocks[q],bool(value),q in e.locks and bool(values[e.locks[q]]))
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
    return {q:15*value for q,value in values.items() if e.kind(q)=="comparator"}


def _snapshot(layout, world=None, words=None):
    """Use a fabricated image if requested. Only select registered circuit sites."""
    blocks,low,high=_physical(layout)
    rom=layout.get("program_rom")
    if words is not None:
        from .socket_proof import mask_positions
        _need(rom and rom.get("socket"), "only a reusable instruction socket may receive another image")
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
    elif layout.get("format")=="minechip/composter-board-1":
        from . import composter_socket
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
    elif (layout.get("format")=="weave/2" and not layout.get("sram") and not layout.get("memories")
            and not layout.get("instances") and not layout.get("macro") and "registers" in layout):
        signals=_park(layout,blocks)
        layout["calculated_idle"]=True
    else:
        signals={}
    entities={q:_entity(signals.get(q,0)) for q,v in blocks.items() if v.startswith("comparator[")}
    if rom:
        from . import program_rom
        found=program_rom.decode(blocks,**{key:rom[key] for key in ("x","y","address_z","data_z")})
        if words is not None:
            _need(tuple(words)==found,"wrong mask in the projection")
        layout["program_sha256"]=hashlib.sha256("".join(f"{w:08x}\n" for w in found).encode()).hexdigest()
    return blocks,entities,low,high


def _check(result,block_map,entities,size):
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


def _parts(path, top, low, high, blocks, entities, *, step=48):
    """Small, individually reloadable structure files for vanilla structure blocks."""
    from . import structure_nbt as structure
    _need(1<=step<=48,"invalid vanilla structure grid")
    groups={}
    for pos in blocks:
        delta=tuple((v-a)//step*step for a,v in zip(low,pos,strict=True))
        groups.setdefault(delta,[]).append(pos)
    basename=top.lower()
    rows=[]
    with tempfile.TemporaryDirectory(dir=path.parent) as temp, zipfile.ZipFile(path,"x") as z:
        for index,delta in enumerate(sorted(groups,key=lambda p:(p[1],p[2],p[0]))):
            lo=tuple(a+b for a,b in zip(low,delta,strict=True))
            hi=tuple(min(a+step-1,b) for a,b in zip(lo,high,strict=True))
            selected={p:blocks[p] for p in groups[delta]}
            tile_entities={p:entities[p] for p in selected if p in entities}
            name=f"{basename}/p{index:04d}"
            file=Path(temp)/f"p{index:04d}.nbt"
            structure.write(file,name=name,low=lo,high=hi,blocks=selected,
                            block_entities=tile_entities,data_version=VERSION)
            _check(structure.read(file,origin=lo),selected,tile_entities,_dim(lo,hi))
            rows.append([f"minechip:{name}",*delta,*_dim(lo,hi),len(selected),_sha(file)])
            _add(z,f"generated/minechip/structure/{name}.nbt",file.read_bytes())
            file.unlink()
        stream=io.StringIO(newline="")
        writer=csv.writer(stream)
        writer.writerow(("name","dx","dy","dz","size_x","size_y","size_z","blocks","sha256"))
        writer.writerows(rows)
        _add(z,"placements.csv",stream.getvalue().encode("ascii"))
        _add(z,"README.txt",(
            "Minecraft Java 26.4\n"
            "Copy generated/ into the target world's directory while the world is closed.\n"
            "Use an empty volume. Each placement offset in placements.csv is relative to the same low corner.\n"
            "Each tile is at most 48 x 48 x 48. Position the structure block near its own tile.\n"
            "Leave RUN and CLK off. Independent pastes can trigger redstone during construction.\n"
            "Use the separately qualified save to reproduce the verified power-on state.\n"
        ).encode())
    _need(sum(row[-2] for row in rows)==len(blocks),"incomplete structure split")
    return dict(**_file(path),count=len(rows),max_axis=step)


def _local(coords,low):
    return [v-a for v,a in zip(coords,low,strict=True)]


def _manifest(layout, path, blocks, entities, low, high, files, state):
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
    if layout.get("analog_rom"):
        rom=layout["analog_rom"]
        coords["composter_rom"]=dict(program_sha256=rom["program_sha256"],
            address_probes=[_local(q,low) for q in rom["address_probes"]],
            data_probes=[_local(q,low) for q in rom["data_probes"]],
            cells=[[_local(q,low) for q in row] for row in rom["cells"]])
    return dict(format=FORMAT,status="PASS",top=layout["top"],data_version=VERSION,
                source_layout_sha256=_sha(path),state=state,low=list(low),high=list(high),
                size=_dim(low,high),blocks=len(blocks),block_entities=len(entities),
                origin="minimum-xyz",ports=coords,files=files)


def export(project, *, dest=None, world=None, words=None):
    """Export a chip without requiring Minecraft or a second RTL compilation."""
    from . import litematic, structure_nbt

    project=Path(project).resolve()
    path=project/"layout.json"
    layout=json.loads(path.read_bytes())
    top=layout["top"]
    _need(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",top),"invalid top name")
    folder=Path(dest) if dest is not None else project/"exports"
    _need(not folder.is_symlink(),"redirected export directory")
    folder.mkdir(parents=True,exist_ok=True)
    blocks,entities,low,high=_snapshot(layout,world,words)
    state="parked-world" if world is not None else ("parked-layout" if layout.get("calculated_idle") else "construction")
    size=_dim(low,high)
    common=dict(name=top,low=low,high=high,blocks=blocks,block_entities=entities,data_version=VERSION)
    with tempfile.TemporaryDirectory(prefix=".export-",dir=folder) as tmp:
        root=Path(tmp)
        projection=root/(top+".litematic")
        structure=root/(top.lower()+".nbt")
        litematic.write(projection,description="MineChip RTL to redstone · Java 26.4",**common)
        _check(litematic.read(projection,origin=low),blocks,entities,size)
        structure_nbt.write(structure,**common)
        _check(structure_nbt.read(structure,origin=low),blocks,entities,size)
        files={"litematic":_file(projection),"nbt":_file(structure)}
        if max(size)>48:
            files["parts"]=_parts(root/(top.lower()+"-structures.zip"),top,low,high,blocks,entities)
        record=_manifest(layout,path,blocks,entities,low,high,files,state)
        manifest=root/"implementation.json"
        manifest.write_bytes(_json(record))
        for item in [*(root/f["name"] for f in files.values()),manifest]:
            target=folder/item.name
            _need(not target.is_symlink(),"redirected output")
            item.replace(target)
    return record


def paths(project,report):
    return [str(Path(project)/"exports"/item["name"]) for item in report["files"].values()]


def _audit_parts(file, low, high, blocks, entities, top, count):
    """Reassemble from the actual ZIP table without extracting any issuer paths."""
    from . import structure_nbt

    groups={}
    for q in blocks:
        delta=tuple((v-a)//48*48 for a,v in zip(low,q,strict=True))
        groups.setdefault(delta,[]).append(q)
    with zipfile.ZipFile(file) as archive, tempfile.TemporaryDirectory() as temp:
        members=archive.namelist()
        _need(len(set(members))==len(members)==len(groups)+2,"duplicate or missing structure parts")
        _need(archive.getinfo("placements.csv").file_size<32*1024**2,"excessive placement list")
        reader=csv.reader(io.StringIO(archive.read("placements.csv").decode("ascii")),strict=True)
        _need(next(reader,None)==["name","dx","dy","dz","size_x","size_y","size_z","blocks","sha256"],
              "wrong placements header")
        _need(len(groups)==count and "README.txt" in members,"incomplete parts bundle")
        for index,delta in enumerate(sorted(groups,key=lambda q:(q[1],q[2],q[0]))):
            lo=tuple(v+d for v,d in zip(low,delta,strict=True))
            hi=tuple(min(v+47,end) for v,end in zip(lo,high,strict=True))
            name=f"{top.lower()}/p{index:04d}"
            item=archive.getinfo(f"generated/minechip/structure/{name}.nbt")
            _need(item.file_size<64*1024**2,"excessive structure part")
            raw=archive.read(item)
            row=[f"minechip:{name}",*delta,*_dim(lo,hi),len(groups[delta]),hashlib.sha256(raw).hexdigest()]
            _need(next(reader,None)==list(map(str,row)),"change to structure placement or slice")
            target=Path(temp)/"part.nbt"
            target.write_bytes(raw)
            positions={q:blocks[q] for q in groups[delta]}
            _check(structure_nbt.read(target,origin=lo),positions,
                   {q:entities[q] for q in positions if q in entities},_dim(lo,hi))
        _need(next(reader,None) is None,"unexpected structure placements")


def audit(project,folder=None,*,world=None,words=None):
    """Recheck an exported implementation against the selected physical source."""
    from . import litematic, structure_nbt
    project=Path(project).resolve()
    folder=Path(folder) if folder else project/"exports"
    path=project/"layout.json"
    layout=json.loads(path.read_bytes())
    record=json.loads((folder/"implementation.json").read_bytes())
    if record["state"]=="parked-world" and world is None:
        receipt=json.loads((project/"closure.json").read_bytes())
        world=project/(layout["top"]+".zip")
        _need(receipt["status"]=="CLOSED" and _sha(world)==receipt["archive_sha256"],"changed parked world")
    blocks,entities,low,high=_snapshot(layout,world,words)
    size=_dim(low,high)
    top=layout["top"]
    _need(re.fullmatch("[A-Za-z_][A-Za-z0-9_]*",top),"invalid top")
    files={}
    for key,name,tool in (("litematic",top+".litematic",litematic),("nbt",top.lower()+".nbt",structure_nbt)):
        file=folder/name
        _need(not file.is_symlink() and _file(file)==record["files"][key],"changed "+key+" artifact")
        _check(tool.read(file,origin=low),blocks,entities,size)
        files[key]=_file(file)
    if max(size)>48:
        file=folder/(top.lower()+"-structures.zip")
        fields=record["files"]["parts"]
        _need(not file.is_symlink() and fields==dict(**_file(file),count=fields["count"],max_axis=48),
              "changed parts bundle")
        _audit_parts(file,low,high,blocks,entities,top,fields["count"])
        files["parts"]=fields
    status="parked-world" if world is not None else ("parked-layout" if layout.get("calculated_idle") else "construction")
    expected=_manifest(layout,path,blocks,entities,low,high,files,status)
    _need(record==expected,"incorrect implementation manifest")
    return record


def main(argv=None):
    p=argparse.ArgumentParser(prog="minechip export",description=__doc__)
    p.add_argument("project",type=Path)
    p.add_argument("--burn",type=Path,help="export another image on the same hardware")
    p.add_argument("--out",type=Path,help="default: PROJECT/exports or BURN/exports")
    p.add_argument("--verify",action="store_true",help="read all existing formats and reassemble the parts")
    p.add_argument("--settled",action="store_true",help="record quiescent block states from a verified world")
    args=p.parse_args(argv)
    project=args.project.resolve()
    world=None
    words=None
    dest=args.out or (args.burn or project)/"exports"
    if args.burn:
        from minechip import flash
        burn=flash.verify_burn(project,args.burn)
        words=flash.load_image(args.burn/"firmware"/flash.source_name(burn["top"]),top=burn["top"])[0].words
        _need(not args.settled,"newly burned masks must first settle in Minecraft")
    elif args.settled:
        closure=json.loads((project/"closure.json").read_bytes())
        world=project/(closure["top"]+".zip")
        _need(closure["status"]=="CLOSED" and _sha(world)==closure["archive_sha256"],
              "a verified world is required")
    record=audit(project,dest,world=world,words=words) if args.verify else export(project,dest=dest,world=world,words=words)
    for item in record["files"].values():
        print(dest/item["name"])
    print(f"PASS | {record['blocks']} blocks | {math.prod(record['size'])} voxel envelope")
    return 0
