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

from .. import qualify, runtime, showcase
from .camera_plan import clocked_plan as clocked_plan
from minechip import extensions
from ..export import dump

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


def aerial_plan(layout):
    """A compact survey of a static board from above and at the storage deck."""
    low, high = layout["low"], layout["high"]
    width, _, depth = layout["size"]
    if width > 300 or depth > 300:
        raise ValueError("aerial profile supports boards up to 300 by 300 blocks")
    views = [
        dict(name="die-top",pose=showcase._shot(low,high,(0,1,-.01),1.29),fov=86,settleTicks=160),
        dict(name="clock-array",pose=showcase._shot(low,high,(.21,1,-.34),1.39),fov=92),
        dict(name="layer-stack",pose=showcase._shot(low,high,(.22,.46,-1),1.53),fov=97),
    ]
    if rom := layout.get("program_rom"):
        x,y=rom["x"],rom["y"]
        front=rom["data_z"][0]
        az=rom["address_z"][-1]
        # Camera positions fit inside the air gap below the logic. The
        # selected bits are standing torches under the cyan read buses.
        views.extend([
            dict(name="rom-array",pose=showcase._look((x-30,y+32,front-27),
                (x-61,y+6,front+15)),fov=86,settleTicks=125),
            dict(name="rom-decoder",pose=showcase._look((x-13,y+18,az-18),
                (x-22,y+3,az-5)),fov=73),
            dict(name="rom-word-zero",pose=showcase._look((x+5.25,y+7.6,front-1.2),
                (x-4.5,y+5.6,front+5)),fov=74),
            dict(name="rom-torches",pose=showcase._look((x-1.35,y+5.48,front+3.45),
                (x-10,y+5.25,front+4.5)),fov=76),
            dict(name="rom-bus",pose=showcase._look((x-108,y+18,front-6),
                (x-132,y+9,front+17)),fov=77),
        ])
    walls=[e for e in layout.get("events",()) if e.get("folded")]
    if walls:
        center=(low[2]+high[2])/2
        wall=max(walls,key=lambda e:(e["source"][0],-abs(e["source"][2]-center)))
        x,y,z=wall["source"]
        views.append(dict(name="wall-driver",pose=showcase._shot(
            (x-10,y-5,z-7),(x+1,y+2,z+7),(1,.8,-.48),.92),fov=68))
    return dict(views=views,width=1600,height=1000,renderDistance=16,heapMB=1792,
                time=4600,gamma=.6,nightVision=True,renderReadyTicks=5,settleTicks=90,
                timeoutSeconds=1200,maxRenderTicks=2400)


def _check_clocked(cfg, check, spec, *, strict=False):
    """Bind each saved view to the actual server sample, including duplicate angles."""
    origin = None
    for shot, receipt in zip(cfg["views"], check["saved"], strict=True):
        edge = shot["edge"]
        if edge != receipt.get("edge") or (
            edge and receipt.get("lamps") != spec["expected"][edge - 1]["out"]
        ):
            raise ValueError("camera missed the expected board output")
        if not strict:
            continue
        if (
            receipt.get("file", "").replace("\\", "/") != f"screenshots/{shot['name']}.png"
            or receipt.get("width") != cfg["width"]
            or receipt.get("height") != cfg["height"]
        ):
            raise ValueError("wrong framebuffer receipt")
        if edge:
            gt = receipt.get("sample_gt")
            if type(gt) is not int or gt < 0:
                raise ValueError("missing game time")
            baseline = gt - spec["sampleDelay"] - (edge - 1) * spec["period_gt"]
            if origin is None:
                origin = baseline
            if baseline < 0 or baseline != origin:
                raise ValueError("camera left the sampled clock edge")


def shoot(project,*,sample=None,full=False,out=None,clocked=False,aerial=False,preset=None):
    from minechip import verify as verify_v2
    project=Path(project).resolve()
    key=uuid.uuid4().hex[:10]
    dest=Path(out).resolve() if out else project/"photos"/key
    if dest.exists():raise ValueError("use a fresh photo directory")
    status=read(project/"closure.json")
    if status.get("status")!="CLOSED":raise ValueError("a released chip is required")
    if preset and (aerial or full or sample is not None or not (project/"showcase.json").is_file()
                  or not (project/"osc.json").is_file()):
        raise ValueError("a camera preset needs a released panel without --sample, --aerial or --full")
    result=verify_v2.verify(project)
    # verify() has already audited the full layout and ROM. The square camera
    # only needs the signed display pins and trace, not a second 100+ MB parse.
    layout=None if preset else read(project/"layout.json")
    if preset:
        clocked=True
        spec=read(project/"osc.json")
        recipe=extensions.handler("photos",preset)
        if recipe is None:
            raise ValueError("unknown camera preset")
        cfg=recipe(read(project/"showcase.json"),spec)
    elif aerial:
        if clocked or full or sample is not None:
            raise ValueError("aerial views use the stopped board without other photo modes")
        cfg=aerial_plan(layout)
    elif clocked:
        if sample is not None or not layout.get("lamp_panel"):
            raise ValueError("clocked camera needs a clean panel board without --sample")
        spec=read(project/"osc.json")
        cfg=clocked_plan(read(project/"showcase.json"),spec,full=full)
    else:
        cfg=plan(layout,read(project/"showcase.json"),full)
    del layout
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
    if clocked:
        _check_clocked(cfg,check,spec,strict=bool(preset))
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
    p.add_argument("--clocked",action="store_true",help="photograph each changed lamp word from the free-running display board")
    for preset in extensions.names("photos"):
        p.add_argument("--"+preset, action="store_const", const=preset, dest="preset",
                       help="use the installed clock-triggered camera preset")
    p.add_argument("--aerial",action="store_true",help="survey the parked register array, stack and wall driver")
    p.add_argument("--sample",type=int,help="replay through this 1-based manual vector before photography")
    p.add_argument("--full",action="store_true",help="include the clock, IO and macro close-ups")
    p.add_argument("--out",type=Path)
    a=p.parse_args(args)
    shoot(**vars(a))


if __name__=="__main__":main()
