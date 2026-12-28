"""Capture an actual 26.4 framebuffer from an isolated, verified save.

The player save is never read. Optional replay stops after an exact sample of
the certified manual trace, without setting any internal storage element.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path

from . import qualify, runtime, showcase
from .export import dump

ROOT = qualify.ROOT
read = qualify.read


def plan(layout, scene, full):
    cameras = scene["views"]
    config = dict(views=[], width=1920 if full else 1600, height=1200 if full else 1000,
                  nightVision=True, time=3250, renderDistance=22 if layout["size"][0]*layout["size"][2]>8500 else 12,
                  settleTicks=50, maxRenderTicks=1500, timeoutSeconds=1000)
    def shot(key, pose=None, **args):
        pose = pose or cameras.get(key)
        if pose:
            config["views"].append(dict(name=key, pose=pose, **args))
    shot("overview",settleTicks=110)
    if full:
        shot("iso")
        shot("north",showcase._shot(layout["low"],layout["high"],(-.73,.55,-1),.95))
        if layout.get("operator_panel"):
            shot("die",showcase._shot(layout["low"],layout["high"],(.68,.35,-1),1.08))
            shot("tiers",showcase._shot(layout["core"]["low"],layout["core"]["high"],(-.9,.13,-1),1.02))
            shot("entrance")
        for s in ("top","clock","pins","pins_bank","outputs_bank","console"):
            shot(s)
        pads=layout.get("pads",[])
        if pads:
            a,b=showcase._bounds(q["contact"] for q in pads)
            shot("pilot",showcase._shot(a,b,(-.24,.19,-1),.74))
            if {q["facing"] for q in pads}=={"north"}:
                shot("panel",showcase._shot(a,b,(0,.01,-1),.68))
                if layout.get("brand")=="MineChip" and layout.get("console_version")==3:
                    shot("cabinet",showcase._shot(
                        [a[0]-2,a[1]-2,a[2]-3],[b[0]+2,b[1]+10,b[2]],(0,.01,-1),.9))
        if layout.get("oscillator") and {q["facing"] for q in pads}=={"north"}:
            x,y,z=layout["oscillator"]["root"]
            shot("control",showcase._look((x+.75,y+1.32,z-10),(x+.75,y+.5,z-5)))
        folded = [event for event in layout.get("events", [])
                  if event.get("folded") and event.get("kind") == "wall"]
        if folded:
            # Pick a real shaft at the exposed X face with neighbours on both
            # sides. Orient the views from outside the chip towards the PCB.
            middle = (layout["low"][2] + layout["high"][2]) / 2
            edge = max(folded, key=lambda e: (e["source"][0], -abs(e["source"][2]-middle)))
            x,h,z = edge["source"]
            low = edge["receiver"][1]
            shot("wall_rows", showcase._shot(
                (x-2, low+3, z-26), (x+1, h, z+26), (1,.18,-.58), 1.12))
            shot("hinge", showcase._shot(
                (x-4, h-9, z-6), (x+1, h+1, z+8), (1,.55,-.42), 1.03))
            shot("return_cell", showcase._shot(
                (x-4, low-2, z-4), (x+1, low+4, z+6), (1,.12,.66), 1.02))
        if layout.get("instances"):
            m=layout["instances"][0]
            shot("tile",showcase._shot(m["low"],m["high"],(.85,.85,-.9),.84))
            for i,m in enumerate(layout["instances"]):
                if m.get("kind")=="sram_2r1w":
                    shot("read_ports_"+str(i),showcase._shot(m["low"],m["high"],(.93,.45,-1),1.12))
    else:
        shot("pins")
    return config


def prefix(text, sample):
    header=[]
    tests=[]
    for row in text.splitlines():
        if row.startswith("test "):
            tests.append(row)
        elif row.strip():
            if tests:
                raise ValueError("a declaration occurs after the first vector")
            header.append(row)
    if not 1<=sample<=len(tests):raise ValueError(f"choose sample 1..{len(tests)}")
    return "\n".join(header+tests[:sample])+"\n",tests[sample-1].split()


def replay(project, world, trial, sample, key):
    trial.mkdir()
    shutil.copyfile(project/"place.mcfunction",trial/"place.mcfunction")
    dump(trial/"lab.json",dict(read(project/"lab.json"),requireZero=False))
    program,expected=prefix((project/"test.txt").read_text(encoding="utf8"),sample)
    (trial/"test.txt").write_text(program,encoding="utf8")
    run=qualify.run_lab(trial,"replay_"+key,reload=world)
    def record(name):
        with (run/name).open(encoding="utf-8-sig",newline="") as f:
            rows=list(csv.DictReader(f))
        return rows[-1],len(rows)
    row,n=record("samples.csv")
    if n!=sample or row["status"]!="PASS" or row["observed"]!=expected[2]:
        raise ValueError("the replay did not reach the requested output")
    if len(expected)>3:
        q,steps=record("states.csv")
        if steps!=sample or q["observed_q"]!=expected[3]:
            raise ValueError("the replay has unexpected internal state")
    return run/"saves/chip", dict(sample=sample,tick=int(row["tick"]),inputs=row["inputs"],
                                  observed=row["observed"],observed_q=expected[3] if len(expected)>3 else "")


def shoot(project,*,sample=None,full=False,out=None):
    from minechip import verify as verify_v2
    project=Path(project).resolve()
    key=uuid.uuid4().hex[:10]
    dest=Path(out).resolve() if out else project/"photos"/key
    if dest.exists():raise ValueError("use a fresh photo directory")
    status=read(project/"closure.json")
    if status.get("status")!="CLOSED":raise ValueError("a released chip is required")
    result=verify_v2.verify(project)
    layout=read(project/"layout.json")
    cfg=plan(layout,read(project/"showcase.json"),full)
    archive=(project/(status["top"]+".zip")).read_bytes()
    if hashlib.sha256(archive).hexdigest()!=result["archive"]["sha256"]:
        raise ValueError("save changed after verification")
    with tempfile.TemporaryDirectory(prefix="rededa-photo-") as tmp:
        temp=Path(tmp)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            z.extractall(temp/"clean")
        world=next((temp/"clean").iterdir())
        replayed=None
        if sample is not None:
            world,replayed=replay(project,world,temp/"drive",sample,key)
        dump(temp/"views.json",cfg)
        take="photo_"+key
        subprocess.run([*runtime.lab_command(),"-Take",take,
                        "-Build",str(project),"-Reload",str(world),"-Shots",str(temp/"views.json"),"-WaitForExit"],
                       cwd=ROOT,check=True)
    recorded=ROOT/"build/lab"/take
    check=read(recorded/"shot-status.json")
    if check["status"]!="PASS":raise ValueError("incomplete capture")
    dest.mkdir(parents=True)
    dump(dest/"photo-views.json",cfg)
    images={}
    for item in cfg["views"]:
        name=item["name"]+".png"
        data=(recorded/"screenshots"/name).read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):raise ValueError("unexpected image type")
        images[name]=hashlib.sha256(data).hexdigest()
        (dest/name).write_bytes(data)
    dump(dest/"photo-capture.json",dict(take=take,status=check,archive_sha256=result["archive"]["sha256"],
                                        replay=replayed,images=images))
    print("PASS",dest, len(images),"images",replayed and replayed["observed"],flush=True)
    return dest


def main(args=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("project",type=Path)
    p.add_argument("--sample",type=int,help="replay through this 1-based manual vector before photography")
    p.add_argument("--full",action="store_true",help="include the clock, IO and macro close-ups")
    p.add_argument("--out",type=Path)
    a=p.parse_args(args)
    shoot(**vars(a))


if __name__=="__main__":main()
