"""Compare matching program runs on three different physical SERV backends.

Requires the kit or the three complete build/v2 project directories.
Use --reprove to reconstruct and solve the RTL-to-physical graph miters.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

from minechip import verify as verify_v2
from rededa.qualify import read

ROOT = Path(__file__).resolve().parents[2]
BOARDS = ("serv_compact", "serv_hybrid", "serv_wall")
RECORD = Path(__file__).with_suffix(".json")


def need(ok, why):
    if not ok:
        raise ValueError(why)


def table(folder, name):
    with (folder/(name+".csv")).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def signature(folder, name, size, fields):
    raw = table(folder, name)
    need(len(raw)==size and all(r["status"]=="PASS" for r in raw), name)
    return tuple(tuple(r[k] for k in fields) for r in raw)


def design(folder):
    rtl = (folder/"input.sv").read_text(encoding="utf-8-sig")
    # Strip only the two banner lines and the wrapper's module identifier.
    tokens, n = re.subn(
        r"\n//[^\n]*\n//[^\n]*\nmodule "+re.escape(folder.name)+r"\(",
        "\nmodule matched_top(", rtl)
    need(n==1, "unexpected wrapper")
    route = read(folder/"route.json")
    return dict(rtl=tokens, logical=read(folder/"netlist.json"),
                schedule={k:route[k] for k in ("binding","grid","schedule","padding","mapper","front","sites","keys")},
                vectors=read(folder/"vectors.json"),states=read(folder/"states.json"))


def trace(folder):
    rows = {}
    for phase in ("placed","reloaded"):
        rows[phase] = signature(folder,phase,222,("inputs","expected","observed","cell_power_hex"))
        rows[phase+"_states"] = signature(folder,phase+"_states",222,
                                          ("vector","inputs","clock","expected_q","observed_q","q_checked"))
    need(rows["placed"]==rows["reloaded"], "manual lamp replay changed")
    need(rows["placed_states"]==rows["reloaded_states"], "manual Q replay changed")
    rows["auto"] = signature(folder,"run-trace",1239,("edge","segment","run","clock","root","inputs",
                                                       "expected_q","observed_q","expected","observed"))
    writes = []
    led = 0
    for i, row in enumerate(rows["auto"], 1):
        need(int(row[0])==i-1 and len(row[-1])==9 and len(row[-3])==200, "automatic edge order")
        need(row[-1]==row[-2] and row[-3]==row[-4], "lamp/Q mismatch")
        value = int(row[-1][:8][::-1], 2)
        if value!=led:
            writes.append([i, f"{value:02X}"])
        led = value
    need(writes==[[70+167*i,f"{(0xA5+17*i)%256:02X}"] for i in range(8)], "unexpected firmware output")
    return rows, writes


def activity(folder, phase):
    raw = table(folder,phase+"_activity")
    need(len(raw)==222 and [int(r["vector"]) for r in raw]==list(range(222)),phase)
    need(all(r["dust_changes"]==r["dust_neighbor_calls"]=="0" for r in raw), "dust activity")
    out = {k:sum(int(r[k]) for r in raw) for k in
           ("changes","neighbor_calls","observer_changes","bulb_changes","server_cpu_ns")}
    out["max_changes_per_gt"] = max(int(r["max_changes_per_gt"]) for r in raw)
    return out


def measure(folder, reprove):
    res = verify_v2.verify(folder,rtl=reprove)
    need(res["status"]=="PASS","archive")
    seal, report = (read(folder/(n+".json")) for n in ("closure","report"))
    need(seal["status"]=="CLOSED" and report["formal"]["checked_bits"]==209,"RTL endpoints")
    auto=report["game"]["autonomous"]
    need(auto["status"]=="PASS" and auto["edges"]==1239 and auto["lock_pairs"]==495600,"oscillator")
    need(auto["skew_gt"]==auto["max_lock_spread_gt"]==auto["max_pair_skew_gt"]==0,"clock skew")
    need(auto["run_edges"]==619 and auto["resumed_edges"]==620,"pause/resume")
    m, core = report["materials"], report["core"]
    need(not m.get("redstone_wire") and report["cts"]["sinks"]==400,"dust or missing clock")
    layout=read(folder/"layout.json")
    n=sum(e.get("kind")=="wall" and bool(e.get("folded")) for e in layout["events"])
    need(n==core.get("wallgrid",{}).get("converted",0),"wall count")
    if folder.name=="serv_hybrid":
        w=core["wall_timing"]
        need(w["needed"]==n and w["target_rt"]==w["best_rt"]==w["achieved_rt"],"reverse timing")
    result={k:report[k] for k in ("size","area","volume","blocks","delay_rt")}
    result.update(period_gt=auto["period_gt"], observers=m["observer"], wall_returns=n,
                  skew_gt=auto["skew_gt"], archive_sha256=seal["archive_sha256"],
                  placed=activity(folder,"placed"), reloaded=activity(folder,"reloaded"))
    return result


def compare(reprove=False):
    base=ROOT/"build/v2"
    ref, labels, tests = None, [], None
    out={}
    for name in BOARDS:
        folder=base/name
        cur=design(folder)
        observations, writes=trace(folder)
        if ref is None:
            ref, labels, tests=cur,writes,observations
        else:
            for k in ref:
                need(ref[k]==cur[k], name+" design: "+k)
            for k in tests:
                need(tests[k]==observations[k], name+" trace: "+k)
            need(labels==writes, "program order")
        out[name]=measure(folder,reprove)
        print("PASS",name,out[name]["period_gt"],"GT",out[name]["wall_returns"],"walls",flush=True)
    need(out["serv_hybrid"]["period_gt"]==out["serv_wall"]["period_gt"],"period mismatch")
    return dict(format="minechip/serv-comparison-1",
                normalized_source_sha256=hashlib.sha256(ref["rtl"].encode()).hexdigest(),
                schedule_binding=ref["schedule"]["binding"], per_board=dict(
                    register_bits=200,output_bits=9,automatic_edges=1239,manual_samples=444,
                    lock_pairs=495600, pause_after_edge=619, led_changes=labels), results=out)


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--write",action="store_true",help="replace the comparison record after all checks pass")
    cli.add_argument("--reprove",action="store_true",help="independently re-elaborate and solve every board")
    args=cli.parse_args()
    current=compare(args.reprove)
    if args.write:
        RECORD.write_text(json.dumps(current,indent=2)+"\n",encoding="utf8")
    else:
        need(current==read(RECORD),"record differs from the projects")
    print("PASS matched RTL, placements, outputs, state, lock pairs, pause and program")


if __name__=="__main__":
    main()
