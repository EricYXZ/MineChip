"""Meter the same 94 edges on two pasted CPU variants with different ROM ports."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
import shutil
import uuid

from minechip.flash import read,write,require,digest
from rededa import qualify,structure_nbt
from examples.falling.measure import measured


def records(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f,strict=True))


def trial(project, paste, out, alternative=None):
    out.mkdir(parents=True,exist_ok=False)
    proof=read(paste/"paste.json")
    require(proof["status"]=="PASS" and proof["template_sha256"]==digest(paste/"chip.nbt"),
            "incorrect input for pasted circuit")
    root=alternative or project
    manifest=read(root/"exports/implementation.json")
    require(manifest["files"]["nbt"]["sha256"]==proof["template_sha256"],"wrong NBT source")
    image=structure_nbt.read(paste/"chip.nbt",origin=manifest["low"])
    chunks={}
    for point in image["blocks"]:
        chunks.setdefault((point[0]//16,point[2]//16),point)
    coords=list(chunks.values())
    for i in range(3):
        coords.extend(f(image["blocks"],key=lambda q:q[i]) for f in (min,max))
    del image
    original=read(project/"osc.json")
    period=original["period_gt"]
    pins=read(project/"program-rom.json")
    if alternative:
        repl=read(alternative/"composter-port.json")
        spec=read(alternative/"assembly.json")
        period=spec["timing"]["period_gt"]
        pins["data_probes"]=repl["data_probes"]
    taps={k:pins[k] for k in ("format","address_probes","data_probes")}
    write(out/"program-rom.json",taps)
    original.update(period_gt=period,half_rt=period//4,minPeriod=period,maxPeriod=period,
                    pauseTicks=period,sampleDelay=period-8)
    write(out/"osc.json",original)
    lab=read(project/"lab.json")
    write(out/"lab.json",lab)
    with (project/"test.txt").open(encoding="ascii") as f:
        lines=[s for s in f if s.startswith(("wait ","out ","in ","state ","clock "))]
    # Include all occupied chunks and the entire common meter box using
    # passive probes. No source commands are provided to the reload process.
    lines.extend(f"probe {x} {y} {z}\n" for x,y,z in dict.fromkeys(coords))
    (out/"test.txt").write_text("".join(lines),encoding="ascii")
    (out/"place.mcfunction").write_bytes(b"")
    key="rom_power_"+uuid.uuid4().hex[:10]
    take=qualify.run_lab(out,key,reload=paste/"release",osc=True)
    for name in ("run-trace.csv","rom-reads.csv","activity.csv","status.json",
                 "initial.csv","clock-skew.csv","clock-hold.csv"):
        shutil.copyfile(take/name,out/name)
    status=read(out/"status.json")
    require(status["commands_placed"]==0 and status["added_tickets"]==0 and status["reload"]
            and status["chunks"]==len(chunks) and status["qualified_edges"]==94
            and status["min_period_gt"]==status["max_period_gt"]==period
            and status["max_lock_spread_gt"]==status["max_pair_skew_gt"]==0,
            "invalid oscillator run")
    source=records(project/"run-trace.csv")
    actual=records(out/"run-trace.csv")
    reference=records(project/"rom-reads.csv")
    seen=records(out/"rom-reads.csv")
    require(len(source)==len(reference)==len(seen)==len(actual)==94,"wrong number of observations")
    for i,(a,b,x,y) in enumerate(zip(actual,source,seen,reference,strict=True)):
        require(a["status"]==b["status"]=="PASS" and a["edge"]==b["edge"]==x["edge"]==y["edge"]==str(i)
                and a["sample_gt"]==x["sample_gt"] and x["address"]==y["address"] and x["word"]==y["word"]
                and all(a[k]==b[k] for k in ("inputs","observed","observed_q","segment")),
                f"different CPU or display at edge {i}")
    activity=records(out/"activity.csv")
    require(len(activity)==2,"no pause/resume split")
    data=dict(status="PASS",template_sha256=proof["template_sha256"],period_gt=period,
              changes=measured(activity),lab=key,edges=94,commands=0,chunks=len(chunks),
              meter_sha256=digest(take/"classes/eda/Meter.class"),
              activity_sha256=digest(out/"activity.csv"))
    write(out/"result.json",data)
    return data


def run(project,binary,multilevel,analog,out):
    out.mkdir(parents=True,exist_ok=False)
    a=trial(project,binary,out/"torch")
    b=trial(project,multilevel,out/"composter",analog)
    require(a["meter_sha256"]==b["meter_sha256"] and a["chunks"]==b["chunks"],"different meters or loaders")
    delta={k:round(100*(b["changes"][k]/v-1),3) for k,v in a["changes"].items() if v}
    summary=dict(status="PASS",torch=a,composter=b,delta_percent=delta,
                 scope="94 edges each, including one pause and a complete drain. These are counts, not watts.")
    write(out/"comparison.json",summary)
    print(summary)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for item in ("project","binary","multilevel","analog"):
        p.add_argument(item,type=Path)
    p.add_argument("--out",type=Path,required=True)
    run(**vars(p.parse_args()))
