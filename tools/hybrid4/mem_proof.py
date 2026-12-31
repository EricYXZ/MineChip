"""Open-state four-bit memory proof against an independent addressed-word model."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace

from rededa import logic, redproof, rtl
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import digest, require, save

from .mem_extract import Extracted
from .mem_verify import integer_check, observed
from .proof import _blast, _entry, _ports, _positive

_CLOCK="settled_phase"


def _names(e):
    inputs=([f"din{i}" for i in range(e.width)]
            + [f"addr{p}_{i}" for p in range(e.reads+1) for i in range(e.aw)]
            + ["we","clk","capture"])
    q=[f"q{r}_{i}" for r in range(e.depth) for i in range(e.width)]
    held=[f"saved{i}" for i in range(len(e.outputs))]
    return inputs,q,held


def _mask(g, value, enable):
    return tuple(g.make("AND",v,enable) for v in value)


def _join(g, ports):
    return tuple(g.make("OR",*items) for items in zip(*ports,strict=True))


def _match(g, address, row):
    return g.make("AND",*(bit if row>>i&1 else -bit for i,bit in enumerate(address)))


def _reference(e,*,adc=False):
    """Define exact behavior on every control combination, including WE & capture."""
    inputs,q,held=_names(e)
    g=rtl.Graph()
    g.clock=_CLOCK
    g.inputs={k:g.make("IN",k) for k in inputs}
    g.state_bits={k:g.make("IN",k) for k in [*q,*held]}
    g.initial_state=dict.fromkeys(g.state_bits,0)
    op=logic.Logic(g,"ripple")
    pins=tuple(g.inputs.values())
    data=pins[:e.width]
    we,clock,capture=pins[-3:]
    addresses=[pins[i:i+e.aw] for i in range(e.width,len(pins)-3,e.aw)]
    old=tuple(g.state_bits[k] for k in q)
    previous=tuple(g.state_bits[k] for k in held)
    terms={}
    next_words=[]
    buses=[[] for _ in range(e.reads)]
    for bit,value in enumerate(data):
        terms["weight","d",bit]=tuple(-value if i==bit%4 else -1 for i in range(4))
    for r in range(e.depth):
        active=g.make("AND",we,clock,_match(g,addresses[0],r))
        prior=old[e.width*r:e.width*(r+1)]
        after=op.choose(active,data,prior)
        next_words.extend(after)
        rd=[]
        for port,address in enumerate(addresses[1:]):
            match=_match(g,address,r)
            if port in e.read_inhibited:
                match=g.make("AND",-we,match)
            rd.append(match)
            buses[port].append(_mask(g,after,match))
        for j in range(e.lanes):
            part=slice(j*4,j*4+4)
            terms["q",r,j]=after[part]
            terms["write",r,j]=_mask(g,data[part],active)
            terms["feedback",r,j]=_mask(g,prior[part],-active)
            for port,match in enumerate(rd):
                terms["read",port,r,j]=_mask(g,after[part],match)
            # Restore all actual gate side terminals as independent goals.
            terms["inhibit_write",r,j]=(-active,)*4
            terms["inhibit_feedback",r,j]=(active,)*4
            for port,match in enumerate(rd):
                terms["inhibit_read",port,r,j]=(-match,)*4
    if e.reads==2:
        buses[0].append(_mask(g,data,we))
    for (port,j,bank),(_,rows) in e.banks.items():
        part=slice(4*j,4*j+4)
        drivers=[buses[port][r][part] for r in rows]
        if not port and e.reads==2:
            drivers.append(_mask(g,data[part],we))
        terms["bank",port,j,bank]=_join(g,drivers)
    raw=[]
    for port,signals in enumerate(buses):
        result=_join(g,signals)
        raw.extend(result)
        for j in range(e.lanes):
            part=slice(j*4,j*4+4)
            word=result[part]
            terms["data",j]=data[part]
            if e.reads==2:
                terms["inlet",j]=_mask(g,data[part],we)
                terms["inhibit_inlet",j]=(-we,)*4
            terms["bus",port,j]=word
            for k in range(1,4):
                terms["adc",port,j,1<<k]=word[:k]+(-1,)*(4-k)
                if adc:
                    level=word[:k+1]+(-1,)*(3-k)
                    terms["gap",port,j,1<<k]=_positive(g,logic.const(1<<k,4),level)
                    terms["weight_out",port,j,1<<k]=tuple(
                        word[k] if i==k else -1 for i in range(4))
    lights=op.choose(capture,raw,previous)
    g.next_bits=dict(zip([*q,*held],[*next_words,*lights],strict=True))
    g.outputs=_ports(terms,raw,[-capture]*len(raw),lights)
    return cluster_logic._reference(g),terms


def _adc_points(e,p):
    """Follow the real correction path back to the magnitude before restoration."""
    side=e.eq[p][1][1]
    q=side
    while e.eq[q][0] in ("compare","max") and len(e.eq[q][1])==1:
        q,=e.eq[q][1]
    require(e.eq[q][0]=="subtract" and len(e.eq[q][1])==2,"missing ADC weight selector")
    bit=e.eq[q][1][1]
    require(e.eq[bit][0]=="repeater" and len(e.eq[bit][1])==1,"missing ADC restoring diode")
    threshold,=e.eq[bit][1]
    require(e.eq[threshold][0]=="subtract","missing ADC threshold")
    return threshold,side


def _points(e,*,adc=False):
    points=dict(e.probes)
    points.update({("bank",*key):p for key,(p,_) in e.banks.items()})
    if adc:
        for port in range(e.reads):
            for j in range(e.lanes):
                for weight in (2,4,8):
                    a,b=_adc_points(e,e.probes["adc",port,j,weight])
                    points["gap",port,j,weight]=a
                    points["weight_out",port,j,weight]=b
    for (r,j),cell in e.cells.items():
        points["inhibit_write",r,j]=e.eq[cell.write][1][1]
        points["inhibit_feedback",r,j]=e.eq[cell.feedback][1][1]
        for port in range(e.reads):
            mask=e.probes["read",port,r,j]
            points["inhibit_read",port,r,j]=e.eq[mask][1][1]
    if e.reads==2:
        for j in range(e.lanes):
            gate=e.probes["inlet",j]
            require(e.eq[gate][0] in ("compare","subtract") and len(e.eq[gate][1])==2,
                    "missing input-bus isolation mask")
            points["inhibit_inlet",j]=e.eq[gate][1][1]
    return points


def bitblast(e,*,adc=False):
    """Only the retained input of each independently detected SCC is cut."""
    g=rtl.Graph()
    inputs,q,held=_names(e)
    gates=logic.Logic(g,"ripple")
    pins=_entry(g,"IN",inputs)
    state=_entry(g,"STATE",[*q,*held])
    before=tuple(state[k] for k in q)
    saved=dict(zip(e.locks,(state[k] for k in held),strict=True))
    values={p:(v,)*4 for p,v in zip(e.inputs,pins.values(),strict=True)}
    for p in e.order:
        if p in values:
            continue
        op,_,arg,_=e.eq[p]
        rows=[values[src] for src in e.deps[p]]
        if p in e.cuts:
            r,j=e.cuts[p]
            offset=r*e.width+4*j
            rows.insert(0,before[offset:offset+4])
        values[p]=_blast(g,gates,op,rows,arg,saved.get(p))
    raw=[gates.fold("OR",values[eq[1][0]]) for eq in e.locks.values()]
    locks=[gates.fold("OR",values[eq[1][1]]) for eq in e.locks.values()]
    lights=[values[p][0] for p in e.outputs]
    after=[v for key in sorted(e.cells) for v in values[e.cells[key].retained]]
    after.extend(values[p][0] for p in e.locks)
    ports=_ports({k:values[p] for k,p in _points(e,adc=adc).items()},raw,locks,lights)
    return dict(inputs=pins,outputs=ports,nodes=g.nodes,clock=_CLOCK,state=state,
                next=dict(zip(state,after,strict=True)),initial_state=dict.fromkeys(state,0))


def miter(e,*,adc=False):
    gold,expected=_reference(e,adc=adc)
    require(expected.keys()==_points(e,adc=adc).keys(),"unexpected memory terminal identity")
    bits=e.depth*e.width+4*len(e.outputs)+4*len(expected)
    return gold,bitblast(e,adc=adc),bits


def image(board,drive,held,memory):
    return Extracted(board).image(drive,held,memory)


def imager(board):
    return Extracted(board).image


def probes(board):
    return observed(Extracted(board))


def _records(board,e,gold,physical):
    require(len(set(board.late))==len(board.late)
            and set(e.locks)<=set(board.late)<=board.blocks.keys(),
            "capture registers must be armed only after control stabilization")
    return {
        "geometry.json":[[*p,s] for p,s in sorted(board.blocks.items())],
        "pins.json":dict(width=e.width,depth=e.depth,reads=e.reads,inputs=e.inputs,
                         outputs=e.outputs,late=board.late,
                         probes=sorted(e.probes.items(),key=lambda item:repr(item[0]))),
        "contacts.json":[[p,*eq,e.arr[p]] for p,eq in sorted(e.eq.items())],
        "cuts.json":[dict(row=r,lane=j,junction=v.junction,write=v.write,feedback=v.feedback,
                          bus_predecessors=sorted(e.before[r,j]),retained=v.retained,
                          loop=sorted(v.loop)) for (r,j),v in sorted(e.cells.items())],
        "physical.json":physical,"reference.json":asdict(gold),
    }


def certify(board,folder,*,replay=False):
    folder=Path(folder)
    if not replay:
        folder.mkdir(parents=True,exist_ok=True)
        require(not any(folder.iterdir()),"refuse to replace an existing memory certificate")
    e=Extracted(board)
    gold,physical,bits=miter(e)
    records=_records(board,e,gold,physical)
    for filename,payload in records.items():
        if not replay:
            save(folder/filename,payload)
        require(redproof._read(folder/filename)==json.loads(json.dumps(payload)),
                f"changed memory certificate {filename}")
    numeric=integer_check(e)
    if not replay:
        report=redproof.prove(gold,physical,folder,timeout_ms=240_000,lemmas=True)
        require(report["status"]=="PROVED",
                f"memory proof {report['status']}: {report.get('reason','')}")
    check=redproof.replay(gold,physical,folder,timeout_ms=240_000)
    require(check["status"]=="PROVED" and check["checked_bits"]==bits,
            "missing memory endpoint or incomplete proof")
    result=dict(format="minechip/hybrid4-memory-2",width=e.width,depth=e.depth,reads=e.reads,
                blocks=len(board.blocks),status="PROVED",lvs="PASS",checked_bits=bits,
                internal_bits=4*len(_points(e)),state_bits=e.depth*e.width+len(e.locks),
                capture_rt=e.capture_rt,delay_rt=e.delay,storage_loops=len(e.cells),
                min_handoff_rt=min(e.handoff),shared_predecessors=e.shared_taps,
                bank_arms=len(e.banks),data_tracks=2*e.lanes,contacts_sha256=e.digest,integer=numeric,
                **{k:check[k] for k in ("physical_graph_sha256","miter_sha256",
                                         "reference_sha256","evidence_sha256")})
    result["hashes"]={k:digest(folder/k) for k in (*records,"redproof.json","redproof.trace")}
    if len(e.read_inhibited)>1:
        result["we_inhibits_reads"]=sorted(e.read_inhibited)
    if not replay:
        save(folder/"summary.json",result)
    require(redproof._read(folder/"summary.json")==result,"changed memory certificate summary")
    return result


def load_board(folder):
    """Read archived voxels and terminals without importing the memory placer."""
    folder=Path(folder)
    p=redproof._read(folder/"pins.json")
    rows=redproof._read(folder/"geometry.json")
    blocks={tuple(xyz):raw for *xyz,raw in rows}
    require(len(rows)==len(blocks),"duplicate memory coordinate")
    return SimpleNamespace(blocks=blocks,width=p["width"],depth=p["depth"],reads=p["reads"],
                           inputs=list(map(tuple,p["inputs"])),outputs=list(map(tuple,p["outputs"])),
                           late=list(map(tuple,p["late"])),
                           probes={tuple(k) if isinstance(k,list) else k:tuple(q) for k,q in p["probes"]})
