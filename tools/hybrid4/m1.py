"""M1 acceptance runner. Select proofs before the first JVM, retain every measurement."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require
from tools.weave3_micro.model import Fixture

from . import binary, lab, lab_io as io, proof, proof_strobe, workload as wl
from .alu import Alu


def _load(folder, key, width, *, reprove=False):
    path = folder/"proofs"/key
    module = binary if key=="A" else proof
    board = binary.load(path) if key=="A" else proof.load_board(path)
    evidence = io.read(path/"summary.json")
    require(evidence["status"]=="PROVED" and evidence["lvs"]=="PASS"
            and board.width==evidence["width"]==width and len(board.blocks)==evidence["blocks"],
            "wrong or incomplete M1 certificate")
    for name,checksum in evidence["hashes"].items():
        require(digest(path/name)==checksum, f"changed {key} proof material")
    if reprove:
        require(module.certify(board,path,replay=True)==evidence, "proof replay drift")
    details={k:evidence[k] for k in ("width","status","lvs","checked_bits","delay_rt",
                                     "capture_rt","physical_graph_sha256")}
    details["certificate_sha256"] = digest(path/"summary.json")
    fixture=Fixture(board.blocks,board.inputs,board.outputs,wl.vectors(width),
                    2*max(evidence["delay_rt"],evidence["capture_rt"])+96,
                    details,group=wl.GROUP,late=board.late)
    fixture.check(wl.WARMUP+wl.SCORED+1)
    pins,expected = module.probes(board)
    return fixture,board,module,pins,expected


def _selection(folder, width, variant, replay=False, reprove=False):
    pair = {k:_load(folder,k,width,reprove=reprove) for k in "AB"}
    src = pair["B"][1]
    fresh = Alu(width,variant=variant).build()
    require(all(getattr(fresh,k)==getattr(src,k) for k in
                ("blocks","inputs","outputs","probes","late")), "candidate did not regenerate")
    a,b = [pair[k][0] for k in "AB"]
    require(a.vectors==b.vectors and len(pair["A"][3])==len(pair["B"][3])==2*(width+4),
            "mixed data workload or instrumentation")
    require(len(b.blocks)<len(a.blocks) and b.details["delay_rt"]<a.details["delay_rt"]
            and b.details["capture_rt"]<=a.details["capture_rt"],"failed pre-Java geometry/timing gate")
    ticket = folder/"selection.json"
    date = io.read(ticket)["selected_utc"] if replay else datetime.now(timezone.utc).isoformat()
    spec = dict(format="minechip/m1-selection-1",base=io.BASE,width=width,variant=variant,
                selected_utc=date,boards={k:io.identity(v[0]) for k,v in pair.items()},
                vectors_sha256=io.sha(a.vectors),cold_sha256=io.sha(wl.cold_stages(width)),
                warmup=wl.WARMUP,scored=wl.SCORED,span_cases_per_limb=wl.coverage(width,wl.schedule(width)),
                orders=["ABBA","BAAB"],initial_plus_cold=4,max_jitter="1/10",
                equal_probes=len(pair["A"][3]), no_retry_of_valid_groups=True,
                criteria=["all_pairs_faster","fewer_calls","fewer_blocks","faster_end_to_end",
                          "capture_no_slower","zero_glitches","gain_above_observed_jitter"])
    io.freeze(ticket,spec,replay)
    return pair


def seal(folder, width, a, b, variant):
    folder.mkdir(parents=True,exist_ok=False)
    for key,path in (("A",a),("B",b)):
        shutil.copytree(path,folder/"proofs"/key)
    boards=_selection(folder,width,variant,reprove=True)
    for key,(board,_,_,pins,_) in boards.items():
        print(key,board.geometry,board.details,len(pins),"probes",flush=True)


def _cold(dest, row, replay=False):
    board,source,module,_,_=row
    imager=module.imager(source)
    result=lab.cold(dest,board,lambda _,d,r: imager(d,r),wl.cold_stages(source.width),replay=replay)
    return result


def verify_cold(folder, pair, replay=False, *, cold_runner=_cold):
    spec=io.read(folder/"selection.json")
    releases={}
    latest=datetime.fromisoformat(spec["selected_utc"])
    valid=[]
    for k in "AB":
        attempts=[]
        for dest in sorted(folder.glob("cold-"+k+"-*")):
            require(dest.is_dir(), "unexpected cold attempt")
            if (dest/"failed.json").is_file():
                failure = io.read(dest/"failed.json")
                failed_stage = dest/f"stage{failure['stage']}"
                require(io.hashes(failed_stage)==failure["hashes"] and
                        io.read(dest/"header.json")["board"]==spec["boards"][k],
                        "altered failed cold attempt")
                attempts.append(dict(attempt=dest.name,status="FAILED",receipt=digest(dest/"failed.json")))
                continue
            require((dest/"result.json").is_file(), "interrupted cold chain needs its own failure receipt")
            record=cold_runner(dest,pair[k],True) if replay else io.read(dest/"result.json")
            h=io.read(dest/"header.json")
            require(h["board"]==spec["boards"][k] and h["vectors_sha256"]==spec["cold_sha256"]
                    and record["header_sha256"]==digest(dest/"header.json"),"unbound reload chain")
            attempts.append(dict(attempt=dest.name,status=record["status"],receipt=digest(dest/"result.json")))
            valid.append((record["rounds"][0]["start_utc"],record["rounds"][-1]["end_utc"]))
            if record["status"]=="CLOSED":
                require(k not in releases and record["loads"]==3 and len(record["rounds"])==4,
                        "reselected or shortened release")
                releases[k]=dict(name=dest.name,result=record)
        require(k in releases and attempts[-1]["status"]=="CLOSED","missing complete cold chain")
        releases[k]["attempts"]=attempts
    for start,stop in sorted(valid):
        require(latest < datetime.fromisoformat(start)<datetime.fromisoformat(stop),
                "overlapping or unregistered release")
        latest=datetime.fromisoformat(stop)
    return releases,latest


def execute(folder, action, *, key=None, attempt=1):
    spec=io.read(folder/"selection.json")
    replay=action=="replay"
    pair=_selection(folder,spec["width"],spec["variant"],replay=True,reprove=replay)
    spine=folder/"proofs"/"strobe"
    strobe=proof_strobe.certify(pair["B"][1],spine,replay=True)
    require(strobe["status"]=="PROVED","unproven capture protocol")
    if action=="cold":
        require(key in "AB" and attempt>0,"cold A or B required")
        result=_cold(folder/f"cold-{key}-{attempt:03d}",pair[key])
        require(result["status"]=="CLOSED","cold chain excluded")
        return
    releases,after=verify_cold(folder,pair,replay)
    wall=proof_strobe.audit_cold(pair["B"][1],folder/releases["B"]["name"])
    require(strobe["graph_sha256"]==wall["graph_sha256"],"clock proof for another assembly")
    a,b = pair.values()
    trial=lab.run(folder/"timing",(a[0],b[0]),wl.WARMUP,probes=(a[3],b[3]),
                  expected=(a[4],b[4]),replay=replay)
    require(after < datetime.fromisoformat(trial["first_utc"]), "timing before cold signoff")
    worst=max(row["worst_jitter"] for row in trial["metrics"].values())
    gates=dict(**trial["gates"],gain_above_observed_jitter=trial["hz_gain"]>worst)
    summary=dict(base=io.BASE,selection=digest(folder/"selection.json"),width=spec["width"],
                 spine_proof=digest(spine/"summary.json"),strobe=wall,
                 releases=releases,timing=digest(folder/"timing/result.json"),
                 metrics=trial["metrics"],gates=gates,hz_gain=trial["hz_gain"],
                 calls_gain=trial["calls_gain"],pairs=trial["adjacent_hz_gains"],
                 classification="PASS" if all(gates.values()) else "REDESIGN")
    io.freeze(folder/"result.json",summary,replay)
    print("M1",spec["width"],summary["classification"],gates,flush=True)
    return summary


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("seal","cold","time","replay"))
    p.add_argument("folder",type=Path)
    p.add_argument("--board",choices=("A","B"))
    p.add_argument("--width",type=int,choices=(8,32))
    p.add_argument("--a",type=Path)
    p.add_argument("--b",type=Path)
    p.add_argument("--attempt",type=int,default=1)
    p.add_argument("--variant",type=int,default=3)
    args=p.parse_args()
    if args.action=="seal":
        if not (args.a and args.b and args.width):
            p.error("both certificates and a width are required")
        seal(args.folder,args.width,args.a,args.b,args.variant)
    elif args.action=="cold" and not args.board:
        p.error("specify the board to reload")
    else:
        execute(args.folder,args.action,key=args.board,attempt=args.attempt)


if __name__=="__main__":
    main()
