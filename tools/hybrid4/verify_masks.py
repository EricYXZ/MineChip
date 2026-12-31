"""Offline negative controls for mixed-signal endpoint coverage.

For the last carry, inject a second inhibit from the real generate rail.
The existing generate term masks that defect in the physical carry merge.
A proof restricted to storage and lamps therefore succeeds on this mutant.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from rededa import redproof
from rededa.pnr import signal_strength as ss
from tools.weave3_micro.meter import digest, require, save
from .extract import Extracted
from .proof import bitblast, reference
from .verify_alu import integer_check


def inhibit(board):
    """Reach the free side of the propagator using an isolated repeater branch."""
    e = Extracted(board)
    last = e.width//4-1
    stage = e.probes[last,"propagate"]
    outgoing = e.probes[last,"cout"]
    arm, = (q for q in e.eq[outgoing][1] if q != stage)
    while True:
        op, pins, _, _ = e.eq[arm]
        require(op in ("max","repeater") and len(pins)==1,"no unary generate route")
        if op=="max" and e.eq[pins[0]][0]=="torch":
            break
        arm, = pins
    _, existing = e.eq[stage][1]
    across = tuple(a-b for a,b in zip(stage, existing, strict=True))
    require(across in ss._FACING.values(), "ambiguous side source")
    xyz = tuple(a-b for a,b in zip(stage,arm,strict=True))
    length = sum(abs(k) for k in xyz)
    along = tuple(k//length for k in xyz)
    require(length >= 2 and not length%2 and along in ss._FACING.values()
            and not any(x*y for x,y in zip(along,across,strict=True)),
            "unroutable injected inhibition")
    copy = deepcopy(board)
    def put(p,raw):
        require(p not in copy.blocks, f"mutation collision at {p}")
        copy.blocks[p] = raw

    def route(p,d,n,last=True):
        back = next(k for k,v in ss._FACING.items() if v==ss._neg(d))
        for i in range(1,n+1):
            p = ss._add(p,d)
            if i%2:
                put(ss._add(p,ss._DOWN),"glass")
                put(p,f"repeater[delay=1,facing={back}]")
            elif i!=n or last:
                put(p,"cyan_concrete")
        return p

    start = route(arm,across,2)
    bend = route(start,along,length)
    require(route(bend,ss._neg(across),2,False)==stage, "unbound mutation")
    return copy


def corrupt(board, label):
    require(label in ("raw","complement","propagate"),"unknown mutation")
    if label == "propagate":
        return inhibit(board)
    changed = deepcopy(board)
    p = board.probes[0,label]
    raw = board.blocks[p]
    require("mode=subtract" in raw, "mask requires subtraction")
    changed.blocks[p] = raw.replace("mode=subtract","mode=compare")
    return changed


def _prove(e, path, full, replay):
    gold = reference(e.width, precombined="a_xor_b" in e.probes)
    graph = bitblast(e)
    if not full:
        public = {f"lamp{i}":gold.outputs[f"lamp{i}"] for i in range(len(e.outputs))}
        gold = replace(gold,outputs=public)
        graph["outputs"] = {k:graph["outputs"][k] for k in public}
    if not replay:
        require(not path.exists(), "refuse to overwrite a mutation result")
        redproof.prove(gold,graph,path,lemmas=True,timeout_ms=120000)
    record = redproof.replay(gold,graph,path,timeout_ms=120000)
    return dict(scope="full" if full else "external", outcome=record["status"],
                checked_bits=record["checked_bits"],
                hashes={p.name:digest(p) for p in sorted(path.iterdir())})


def study(board, folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True,exist_ok=False)
    original=Extracted(board)
    cases=[]
    for label in ("raw","complement","propagate"):
        candidate=corrupt(board,label)
        e=Extracted(candidate)
        try:
            integer_check(e)
        except ValueError as exc:
            diagnostic=str(exc)
        else:
            raise ValueError("integer oracle did not detect corrupted mask")
        runs=[]
        if label=="propagate":
            external=_prove(e,folder/(label+"-external"),False,replay)
            require(external["outcome"]=="PROVED","injected carry defect is not masked")
            runs.append(external)
        full=_prove(e,folder/(label+"-full"),True,replay)
        require(full["outcome"]=="COUNTEREXAMPLE","internal endpoint escaped proof")
        runs.append(full)
        changes=[[ *p,board.blocks.get(p,"air"),s] for p,s in sorted(candidate.blocks.items())
                 if board.blocks.get(p)!=s]
        cases.append(dict(label=label,edits=changes,mutant_sha256=e.digest,
                          integer_failure=diagnostic,proofs=runs))
    result=dict(format="minechip/hybrid4-isolation-1",contacts_sha256=original.digest,
                status="PASS",mutations=cases)
    if not replay:
        save(folder/"summary.json",result)
    require(redproof._read(folder/"summary.json")==result,"changed isolation study")
    return result
