"""Audit saved layout experiments independently. No place-and-route, no Java."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

from minechip import verify as verify_v2
from rededa import lvs
from rededa.qualify import read

ROOT=Path(__file__).resolve().parents[2]
DATA=Path(__file__).resolve().parent/"data"
EXPERIMENTS=("fib-classic","serv-first","serv-adaptive","regfile-wall")
REFS=("fib_cpu","serv_counter","serv_compact","regfile","micro8","micro8s","behavioral_cpu")


def _hash(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def freeze(source,name):
    """Snapshot a historical point once. Published comparison points live in build/v2."""
    if name not in EXPERIMENTS:raise ValueError(name)
    p=Path(source).resolve()
    if not (p/"report.json").is_file():raise ValueError("missing report")
    DATA.mkdir(parents=True,exist_ok=True)
    out=DATA/(name+".zip")
    with ZipFile(out,"x",ZIP_DEFLATED,compresslevel=6) as z:
        for file in sorted(p.rglob("*")):
            if not file.is_file():continue
            rel=file.relative_to(p)
            if len(rel.parts)==1 and file.suffix==".log":continue
            if name!="regfile-wall" and rel.parts[0] not in {
                "report.json","recipe.json","osc.json","process.json","formal","input.sv",
                "memory-models.v","physical.json","layout.json","candidates.json","route.json","pin-map.json"
            }:continue
            if file.resolve()!=file or file.suffix in (".cp",".jar",".class",".exe",".dll"):
                raise ValueError("non-local artifact")
            z.write(file,rel.as_posix())
    with ZipFile(out) as z:
        if z.testzip():raise ValueError("archive CRC error")
    return _hash(out)


def checked(cond,why):
    if not cond:raise ValueError(why)


def evaluate(out,*,reprove):
    report=read(out/"report.json")
    layout=read(out/"layout.json")
    recipe=read(out/"recipe.json")
    chip=lvs.extract(layout)
    x,y,z=layout["size"]
    a=chip.stats
    for k in ("delay_rt","blocks","materials","clocked_bits"):
        checked(report[k]==a[k],"wrong "+k)
    checked(not a["materials"].get("redstone_wire"),"unexpected dust")
    checked([x,y,z]==[b-a+1 for a,b in zip(layout["low"],layout["high"],strict=True)],"bounds")
    checked((x*z,x*y*z)==(report["area"],report["volume"]),"geometry")
    checked(json.loads(json.dumps(chip.graph))==read(out/"physical.json"),"different extraction")
    if report["game"]["status"]=="PASS":
        result=verify_v2.verify(out,rtl=reprove)
        checked(result["status"]=="PASS","archived world")
        status="CLOSED"
    else:
        with TemporaryDirectory(prefix="comparison-") as temp:
            verify_v2._proof(out,report,layout,recipe,Path(temp),rtl=reprove)
        status="OFFLINE"
    period=layout["oscillator"]["period_gt"]
    checked(period==a["cts"]["source"]["period_gt"],"clock period")
    return dict(top=report["top"],status=status,mapper=report["core"]["mapper"],size=[x,y,z],
                area=x*z,volume=x*y*z,blocks=a["blocks"],registers=a["clocked_bits"],
                delay_rt=a["delay_rt"],period_gt=period,proof_bits=report["formal"]["checked_bits"],
                rtl_sha256=report["formal"]["rtl_sha256"],layout_sha256=_hash(out/"layout.json"),
                graph_sha256=report["formal"]["physical_graph_sha256"])


def _activity(baseline,new):
    """Use exactly matched button states and observed data, one run per board."""
    at=[]
    for path in [baseline,new]:
        def rows(name):
            with (path/name).open(encoding="utf-8-sig",newline="") as f:return list(csv.DictReader(f))
        signal=rows("reloaded.csv")
        states=rows("reloaded_states.csv")
        actions=rows("reloaded_activity.csv")
        at.append([(d["inputs"],d["observed"],q["observed_q"],counts)
                   for d,q,counts in zip(signal,states,actions,strict=True)])
    checked(len(at[0])==194 and [r[:3] for r in at[0]]==[r[:3] for r in at[1]],"raw samples differ")
    return dict(samples=len(at[0]),totals={k:[func(int(row[-1][k]) for row in run) for run in at]
                for k,func in (("changes",sum),("neighbor_calls",sum),("observer_changes",sum),
                               ("max_changes_per_gt",max),("until_last_change_gt",max))})


def audit(*,reprove=False,write=False):
    target=DATA/"results.json"
    archived=None if write else read(target)
    results={};files={}
    with TemporaryDirectory(prefix="rededa-evidence-") as temp:
        for key in EXPERIMENTS:
            source=DATA/(key+".zip")
            files[key]=_hash(source)
            if not write:checked(files[key]==archived["archives"][key],"changed archive "+key)
            dest=Path(temp)/key
            with ZipFile(source) as z:
                for q in z.infolist():
                    f=q.filename
                    checked("\\" not in f and ":" not in f and not set(f.split("/"))&{"..",".",""},"unsafe member")
                z.extractall(dest)
            print("Replaying",key,flush=True)
            results[key]=evaluate(dest,reprove=reprove)
        game=ROOT/"build/v2"
        for key in REFS:
            print("Replaying",key,flush=True)
            results[key]=evaluate(game/key,reprove=reprove)
        for lhs,rhs in (("fib-classic","fib_cpu"),("serv-first","serv-adaptive"),
                        ("serv-adaptive","serv_counter"),("regfile","regfile-wall")):
            checked(results[lhs]["rtl_sha256"]==results[rhs]["rtl_sha256"],"RTL mismatch "+lhs)
        act=_activity(game/"regfile",Path(temp)/"regfile-wall")
    result=dict(archives=files,points=results,observer_to_wall=act)
    if write:
        if target.exists():raise ValueError("preserve the existing measurements")
        target.write_text(json.dumps(result,indent=2)+"\n",encoding="utf8")
    else:checked(result==archived,"measurements differ")
    print("PASS",len(results),"physical graphs |",act["samples"],"matched vectors")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reprove",action="store_true")
    args=parser.parse_args()
    audit(reprove=args.reprove)
