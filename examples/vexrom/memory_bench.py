"""Compare complete vanilla 64x32 ROMs, including address decode and binary readout.

Both fixtures use the same six physical levers, word sequence and address
pitch. No state or output is written during the read sweep. Machine words
are reconstructed from block states again after closing Minecraft.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
from math import prod
from pathlib import Path
import shutil
import uuid
import zipfile

import nbtlib

from rededa import anvil, composter_adc, composter_rom, program_rom, qualify
from rededa.emission import layer
from rededa.export import xyz
from .source import words


def fixture(kind, image):
    if kind in ("composter", "gated"):
        return composter_rom.make(image, inverted=kind=="composter")
    if kind!="torch":
        raise ValueError("unknown memory process")
    geometry=dict(x=130,y=70,address_z=list(range(0,36,6)),data_z=list(range(34,98,2)))
    tile=program_rom.make(image,**geometry)
    levers=[]
    for i,(a,b,c) in enumerate(tile["inputs"]):
        pin=[a+1,b,c]
        tile["blocks"].append([*pin,"lever[face=wall,facing=east]",f"A[{i}]","lever"])
        levers.append(pin)
    return dict(**tile,geometry=geometry,levers=levers,analog=[],
                probes=[[a+1,b,c] for a,b,c in tile["outputs"]])


def stats(tile):
    cells=[r for r in tile["blocks"] if r[-1]!="lever"]
    mats=Counter(row[3].split("[",1)[0] for row in cells)
    dims=[max(v[i] for v in cells)-min(v[i] for v in cells)+1 for i in range(3)]
    return dict(size=dims,footprint=dims[0]*dims[2],volume=prod(dims),blocks=len(cells),
                words=64,bits=2048,mask_sites=704 if tile["analog"] else 2048,
                comparator_entities=mats["comparator"],materials=dict(sorted(mats.items())))


def _put(out,name,data):
    (out/name).write_bytes((json.dumps(data,indent=2)+"\n").encode())


def prepare(kind, out, image):
    out.mkdir(parents=True,exist_ok=False)
    tile=fixture(kind,image)
    top="rom64_"+kind
    metrics=stats(tile)
    order=list(range(64))+[0]
    data=dict(top=top,brand="MineChip",world_name=f"MineChip · 64×32 | {kind}",
              spawn=[-5 if tile["analog"] else 136,59,8 if tile["analog"] else 12],
              yaw=-90 if tile["analog"] else 90,pitch=-13,**tile)
    _put(out,"layout.json",data)
    _put(out,"metrics.json",metrics)
    _put(out,"lab.json",dict(fast=True,dynamic=True,forceChunks=True,keepChunks=True,
            maxTicks=1200,settleTicks=2400,minTicks=26,quietTicks=20,failFast=True,
            lowImpact=True,chunksPerTick=4,blocksPerTick=4096,heapMB=1024,timeoutSeconds=1800))
    def priority(row):
        i=layer(row[3])
        if row[3].startswith("composter"):
            i=5
        if row[3]=="redstone_block":
            i=6
        return i,row[1],row[0],row[2]
    placements=[f"setblock {xyz(q[:3])} minecraft:{q[3]}" for q in sorted(tile["blocks"],key=priority)]
    (out/"place.mcfunction").write_bytes(("\n".join(placements)+"\n").encode("ascii"))
    tests=["wait 800"]
    for item,key in [("in","levers"),("out","probes"),("probe","analog")]:
        tests.extend(item+" "+xyz(p) for p in tile[key])
    if tile.get("spare"):
        tests.append("probe "+xyz(tile["spare"]))
    tests.extend("test "+f"{i:06b}"[::-1]+" "+f"{image[i]:032b}"[::-1] for i in order)
    (out/"test.txt").write_bytes(("\n".join(tests)+"\n").encode("ascii"))
    (out/"program.hex").write_bytes("".join(f"{w:08x}\n" for w in image).encode())
    return top,tile,metrics,order


def validate(tile,image,order,trial):
    def csv_read(name):
        with (trial/name).open(encoding="utf-8-sig",newline="") as f:
            return list(csv.DictReader(f))
    samples=csv_read("samples.csv")
    times=csv_read("timing.csv")
    levels=set()
    for i,(row,time,address) in enumerate(zip(samples,times,order,strict=True)):
        value=image[address]
        expected=f"{value:032b}"[::-1]
        if (row["expected"]!=expected or row["observed"]!=expected
                or row["inputs"]!=f"{address:06b}"[::-1] or row["status"]!="PASS"
                or int(time["pending_ticks"]) or time["status"]!="PASS"):
            raise ValueError(f"wrong binary ROM level at sample {i}")
        if tile["analog"]:
            digits=[composter_adc.LEVELS[(value>>(3*n))&7] for n in range(11)]
            levels.update(digits)
            if row["cell_power_hex"]!="".join(map(str,digits))+"0":
                raise ValueError(f"unrestored digit or padding error on row {address}")
    return dict(status="PASS",samples=len(samples),addresses=len(set(order)),
                observed_bits=len(samples)*32,levels=sorted(levels),
                max_read_gt=max(int(t["elapsed_gt"]) for t in times),
                activity=qualify.measure(trial/"activity.csv"))


def run(kind,out,*,pattern=False,offline=False):
    out=Path(out).resolve()
    image=tuple(sum(((j*3+i)&7)<<(3*j) for j in range(11))&0xffffffff for i in range(64)) if pattern else words()
    top,tile,metrics,order=prepare(kind,out,image)
    summary=dict(kind=kind,hardware=metrics,program="level-sweep" if pattern else "well.S",
                 image_sha256=hashlib.sha256((out/"program.hex").read_bytes()).hexdigest())
    if offline:
        return summary
    key=uuid.uuid4().hex[:10]
    first=qualify.run_lab(out,top+"_init_"+key,build_only=True)
    clean=first/"release"
    shutil.copytree(first/"saves"/"chip",clean,ignore=shutil.ignore_patterns("players","session.lock","level.dat_old"))
    meta=nbtlib.load(clean/"level.dat")
    meta["Data"].pop("singleplayer_uuid",None)
    meta["Data"]["DataPacks"]["Enabled"]=nbtlib.List[nbtlib.String]([nbtlib.String("vanilla")])
    meta.save()
    # The cold reload receives no placement instructions. Only levers change.
    trial=qualify.run_lab(out,top+"_sweep_"+key,reload=clean)
    status=qualify.read(trial/"status.json")
    if status["commands_placed"] or not status["reload"] or status["errors"]:
        raise ValueError("expected a successful cold read with no placed commands")
    stats=validate(tile,image,order,trial)
    for name in ("samples.csv","timing.csv","activity.csv","status.json","initial.csv"):
        shutil.copyfile(trial/name,out/name)
    archive=out/(top+".zip")
    with zipfile.ZipFile(archive,"w",zipfile.ZIP_DEFLATED) as z:
        for f in sorted(clean.rglob("*")):
            if f.is_file():
                z.write(f,"MineChip-"+top+"/"+f.relative_to(clean).as_posix())
    def recover(world):
        saved=anvil.read_blocks(world,tile["low"],tile["high"],margin=1)
        if kind=="torch":
            return program_rom.decode(saved,**tile["geometry"])
        return composter_rom.decode(saved,origin=tile["origin"],axes=tile["axes"],inverted=tile["inverted"])
    if recover(archive)!=image or recover(trial/"saves"/"chip")!=image:
        raise ValueError("storage changed between power-on and the last read")
    summary.update(game=stats,commands_during_reads=0,lab=key,archive=archive.name,
                   archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),readback="PASS")
    _put(out,"summary.json",summary)
    return summary


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--kind",choices=("composter","gated","torch"),required=True)
    p.add_argument("--pattern",action="store_true")
    p.add_argument("--offline",action="store_true")
    print(json.dumps(run(**vars(p.parse_args())),indent=2))


if __name__=="__main__":
    main()
