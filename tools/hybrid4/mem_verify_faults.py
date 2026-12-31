"""Actual connector, gate and backfeed errors. No faulty board enters a JVM."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from rededa import redproof
from rededa.pnr import signal_strength as ss
from tools.weave3_micro.meter import digest, require, save

from .extract import _sole
from .mem_extract import Extracted
from .mem_proof import _points, miter
from .mem_verify import integer_check


def swapped_address(board):
    """Transpose two physical address leads at the write connector."""
    altered=deepcopy(board)
    a,b=board.width,board.width+1
    altered.inputs[a],altered.inputs[b]=altered.inputs[b],altered.inputs[a]
    return altered


def leaking_read(board):
    """Compare mode transmits a disabled 15 at the equality threshold."""
    altered=deepcopy(board)
    gate=board.probes["read",board.reads-1,0,0]
    raw=board.blocks[gate]
    require("mode=subtract" in raw,"expected a subtraction mask")
    altered.blocks[gate]=raw.replace("mode=subtract","mode=compare")
    return altered


def backfeed(board):
    """Reverse the isolation comparator between one write tap and its read injection."""
    e=Extracted(board)
    require(e.reads==2,"no shared bus")
    take=e.eq[e.cells[0,0].write][1][0]
    sense=e.probes["read",0,0,0]
    merge=_sole(e.fanout[sense],"ambiguous sense injection")
    barrier=_sole((p for p in e.eq[merge][1] if p!=sense),"missing data direction barrier")
    require(e.eq[barrier][:2]==("compare",(take,)),"not the physical write-to-sense isolator")
    _,face,_=ss._parse(board.blocks[barrier])
    opposite=next(k for k,v in ss._FACING.items() if v==ss._neg(face))
    altered=deepcopy(board)
    altered.blocks[barrier]=f"comparator[mode=compare,facing={opposite}]"
    return altered


def masked_bank(board):
    """Subtract the other arm just before the wire-OR.

    When the data bus is open both arms supply D, so the intact arm hides
    the faulty zero. In a read phase only one arm can supply a nonzero value.
    """
    e=Extracted(board)
    require(e.reads==2,"redundant data bypass requires shared rails")
    target=e.banks[0,0,0][0]
    other=e.banks[0,0,1][0]
    merge=_sole(e.fanout[target],"ambiguous bank end")
    require(merge in e.fanout[other] and e.eq[target][0]=="compare","not opposite bank ends")
    source=other
    while e.eq[source][0]=="compare" and len(e.eq[source][1])==1:
        source,=e.eq[source][1]
    # The nearest contact may face a boundary ADC composter through a
    # conductor. Step back one buffered span to avoid a hidden reference.
    if e.eq[source][0]=="max" and len(e.eq[source][1])==1:
        driver,=e.eq[source][1]
        if e.eq[driver][0]=="compare" and len(e.eq[driver][1])==1:
            source,=e.eq[driver][1]
    require(e.eq[source][0]=="max","no isolated source tap")
    delta=tuple(a-b for a,b in zip(target,source,strict=True))
    n=sum(map(abs,delta))
    along=tuple(v//n for v in delta)
    require(along in ss._FACING.values() and n>=2 and n%2==0,"unusable bank spacing")
    altered=deepcopy(board)

    def put(point,value):
        require(point not in altered.blocks,"mutant would overwrite an occupied site")
        altered.blocks[point]=value

    def span(p,d,count,end=True):
        facing=next(k for k,v in ss._FACING.items() if v==ss._neg(d))
        for i in range(1,count+1):
            p=ss._add(p,d)
            if i%2:
                put(ss._add(p,ss._DOWN),"glass")
                put(p,f"comparator[mode=compare,facing={facing}]")
            elif i<count or end:
                put(p,"cyan_concrete")
        return p

    dx,_,dz=along
    for side in ((-dz,0,dx),(dz,0,-dx)):
        altered=deepcopy(board)
        try:
            corner=span(source,side,2)
            corner=span(corner,along,n)
            require(span(corner,ss._neg(side),2,False)==target,"rerouted mask missed target")
            altered.blocks[target]=board.blocks[target].replace("mode=compare","mode=subtract")
            return altered
        except ValueError:
            continue
    raise ValueError("no vacant side for the injected bank defect")


def _study_miter(e,path,*,omit_one=False,replay=False):
    gold,graph,expected=miter(e)
    if omit_one:
        index=sorted(_points(e),key=repr).index(("bank",0,0,0))
        removed={f"tap{index}_{i}" for i in range(4)}
        keep=set(gold.outputs)-removed
        gold=replace(gold,outputs={key:node for key,node in gold.outputs.items() if key in keep})
        graph["outputs"]={key:node for key,node in graph["outputs"].items() if key in keep}
        expected-=4
    if not replay:
        require(not path.exists(),"refuse to overwrite mutation proof")
        redproof.prove(gold,graph,path,lemmas=True,timeout_ms=240000)
    result=redproof.replay(gold,graph,path,timeout_ms=240000)
    require(result["status"]==("PROVED" if omit_one else "COUNTEREXAMPLE")
            and result["checked_bits"]==expected,"wrong memory mutation disposition")
    return dict(omit_bank_bits=4 if omit_one else 0,outcome=result["status"],checked_bits=expected,
                files={p.name:digest(p) for p in sorted(path.iterdir())})


def study(board,folder,*,replay=False):
    """Check all applicable genuine defects; bind before, after and the proof files."""
    folder=Path(folder)
    if not replay:
        folder.mkdir(parents=True,exist_ok=False)
    cases=[("wrong_row",swapped_address),("leak",leaking_read)]
    if board.reads==2:
        cases.extend([("backfeed",backfeed),("masked_bank",masked_bank)])
    records=[]
    for tag,mutate in cases:
        altered=mutate(board)
        changed=[[ *p,board.blocks.get(p,"air"),s] for p,s in sorted(altered.blocks.items())
                 if board.blocks.get(p)!=s]
        pins=[[i,list(before),list(after)] for i,(before,after) in
              enumerate(zip(board.inputs,altered.inputs,strict=True)) if before!=after]
        require(changed or pins,"inert mutation")
        record=dict(case=tag,edits=changed,pin_edits=pins)
        try:
            e=Extracted(altered)
        except ValueError as exc:
            require(tag=="backfeed","unintended early rejection")
            record.update(stage="LVS",rejection=str(exc))
        else:
            require(tag!="backfeed","illegal write recirculation")
            try:
                integer_check(e)
            except ValueError as exc:
                rejection=str(exc)
            else:
                raise ValueError("fault escaped physical integer check")
            outcomes=[]
            if tag=="masked_bank":
                outcomes.append(_study_miter(e,folder/(tag+"-omitted"),omit_one=True,replay=replay))
            outcomes.append(_study_miter(e,folder/(tag+"-full"),replay=replay))
            record.update(stage="RedProof",contacts_sha256=e.digest,rejection=rejection,proofs=outcomes)
        records.append(record)
    result=dict(format="minechip/hybrid4-memory-faults-1",status="PASS",
                original_sha256=Extracted(board).digest,cases=records)
    if not replay:
        save(folder/"summary.json",result)
    require(redproof._read(folder/"summary.json")==result,"changed memory mutation study")
    return result


def biased_threshold(board):
    """A spare side at the 8-threshold sees 1 instead of 0 for empty data.

    Its pre-restoration magnitude changes from 8 to 7. The following repeater
    is high for both, so no output lamp, stored word or corrected residue moves.
    """
    e=Extracted(board)
    point=_points(e,adc=True)["gap",0,0,8]
    source=e.eq[point][1][1]
    direction=tuple(x-y for x,y in zip(point,source,strict=True))
    require(direction in ss._FACING.values(),"invalid ADC side contact")
    side=ss._add(point,direction)
    ref=ss._add(side,direction)
    facing=next(k for k,v in ss._FACING.items() if v==direction)
    changed=deepcopy(board)
    for q,raw in ((ref,"composter[level=1]"),(side,f"comparator[mode=compare,facing={facing}]"),
                  (ss._add(side,ss._DOWN),"glass")):
        require(q not in board.blocks,"no space for the ADC negative control")
        changed.blocks[q]=raw
    changed.late.append(ref)
    return changed


def adc_study(board,folder,*,replay=False,inject=True,basis=None):
    """Supplement the primary witnesses with all physical ADC threshold magnitudes."""
    folder=Path(folder)
    if basis is not None or (replay and (folder/"converters").is_dir()):
        require(not inject,"converter composition is for nominal evidence only")
        return _partitioned_adc(board,folder,replay,basis)
    if not replay:
        folder.mkdir(parents=True,exist_ok=False)
    nominal=Extracted(board)
    records=[]
    for case in (("nominal","omitted","full") if inject else ("nominal",)):
        e=nominal if case=="nominal" else Extracted(biased_threshold(board))
        gold,graph,bits=miter(e,adc=True)
        if case=="omitted":
            index=sorted(_points(e,adc=True),key=repr).index(("gap",0,0,8))
            removed={f"tap{index}_{i}" for i in range(4)}
            gold=replace(gold,outputs={k:v for k,v in gold.outputs.items() if k not in removed})
            graph["outputs"]={k:v for k,v in graph["outputs"].items() if k not in removed}
            bits-=4
        path=folder/case
        if not replay:
            redproof.prove(gold,graph,path,timeout_ms=240000,lemmas=True)
        checked=redproof.replay(gold,graph,path,timeout_ms=240000)
        expected="COUNTEREXAMPLE" if case=="full" else "PROVED"
        require(checked["status"]==expected and checked["checked_bits"]==bits,
                "ADC threshold fault was misclassified")
        records.append(dict(case=case,result=expected,checked_bits=bits,
                            contacts_sha256=e.digest,
                            hashes={q.name:digest(q) for q in sorted(path.iterdir())}))
    edits=[]
    if inject:
        edits=[[*p,raw] for p,raw in sorted(biased_threshold(board).blocks.items())
               if p not in board.blocks]
    result=dict(format="minechip/hybrid4-memory-adc-1",status="PASS",edits=edits,proofs=records,
                original_sha256=nominal.digest)
    if not replay:
        save(folder/"summary.json",result)
    require(redproof._read(folder/"summary.json")==result,"altered ADC masking witness")
    return result


def _converter_miter(e):
    """Prove all extra ADC goals with arbitrary levels on already-checked bus terminals."""
    from rededa import logic,rtl
    from rededa.synth import cluster_logic
    from .proof import _entry,_blast,_positive,_tap_ports
    buses={(p,j):e._bus(p,j) for p in range(e.reads) for j in range(e.lanes)}
    require(len(set(buses.values()))==len(buses),"aliased ADC boundary")
    normal=_points(e)
    extra={k:v for k,v in _points(e,adc=True).items() if k not in normal}
    require(all(normal["bus",p,j]==q for (p,j),q in buses.items()),"unproved converter input")
    names=[f"digit{p}_{j}_{i}" for p,j in buses for i in range(4)]
    ref,net=rtl.Graph(),rtl.Graph()
    ref.inputs={n:ref.make("IN",n) for n in names}
    pins=_entry(net,"IN",names)
    op=logic.Logic(net,"ripple")
    actual={}
    expected={}
    for (p,j),q in buses.items():
        wires=[f"digit{p}_{j}_{i}" for i in range(4)]
        actual[q]=tuple(pins[n] for n in wires)
        word=tuple(ref.inputs[n] for n in wires)
        for k in (1,2,3):
            expected["gap",p,j,1<<k]=_positive(ref,logic.const(1<<k,4),word[:k+1]+(-1,)*(3-k))
            expected["weight_out",p,j,1<<k]=tuple(word[k] if i==k else -1 for i in range(4))
    needed=set()
    pending=list(extra.values())
    while pending:
        q=pending.pop()
        if q in actual or q in needed:
            continue
        needed.add(q)
        require(q not in e.cuts and e.eq[q][0] not in {"lever","lock","lamp"},
                "converter depends on unproved external input")
        pending.extend(e.eq[q][1])
    for q in e.order:
        if q in needed:
            kind,parents,arg,_=e.eq[q]
            actual[q]=_blast(net,op,kind,[actual[v] for v in parents],arg)
    require(extra.keys()==expected.keys(),"incomplete converter partition")
    ref.outputs=_tap_ports(expected)
    candidate=dict(inputs=pins,nodes=net.nodes,outputs=_tap_ports({k:actual[q] for k,q in extra.items()}))
    return cluster_logic._reference(ref),candidate,4*len(extra),sorted(buses.items())


def _partitioned_adc(board,folder,replay,basis):
    """Compose the unrestricted converter lemma with a separately replayed full array."""
    from shutil import copyfile
    from .lab_io import freeze,hashes
    e=Extracted(board)
    p=folder/"nominal"
    q=folder/"converters"
    if not replay:
        require(not folder.exists(),"refuse to overwrite a converter proof")
        p.mkdir(parents=True,exist_ok=False)
        for k in ("redproof.json","redproof.trace"):
            copyfile(Path(basis)/k,p/k)
    gold,graph,bits=miter(e)
    ref,net,extra,contacts=_converter_miter(e)
    if not replay:
        redproof.prove(ref,net,q,lemmas=True,timeout_ms=60000)
    lemma=redproof.replay(ref,net,q)
    main=redproof.replay(gold,graph,p,timeout_ms=240000)
    require(lemma["status"]==main["status"]=="PROVED" and main["checked_bits"]==bits
            and lemma["checked_bits"]==extra and lemma["data_bits"]==4*len(contacts),
            "partial converter composition")
    record=dict(case="nominal",result="PROVED",checked_bits=bits+extra,contacts_sha256=e.digest,
                array_bits=bits,converter_bits=extra,free_bus_inputs=contacts,
                hashes=hashes(p),converter_hashes=hashes(q))
    return freeze(folder/"summary.json",dict(format="minechip/hybrid4-memory-adc-2",
                  status="PASS",edits=[],proofs=[record],original_sha256=e.digest),replay)
