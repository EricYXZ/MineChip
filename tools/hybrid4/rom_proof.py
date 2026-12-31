"""Open-content and fixed-image RedProof checks for physical 4-bit ROMs.

Open mode gives every extracted barrel four unrelated, unrestricted bits.
Fixed mode wires the specified contents into both independent decoders.
Neither route substitutes per-address observations for a proof.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from rededa import logic, redproof, rtl
from rededa.synth import cluster_logic
from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from .flash_protocol import program as validate_program
from .mem_proof import _join, _mask, _match
from .proof import _blast, _entry, _ports, _positive
from .rom_extract import Extracted
from .rom_verify import integer_check, observed

_CLOCK="settled_phase"


def _pins(e, words):
    ports=[f"address{i}" for i in range(e.aw)]+["capture"]
    if words is None:
        ports.extend(f"socket{r}_{i}" for r in range(e.depth) for i in range(e.width))
    return ports,[f"sample{i}" for i in range(e.width)]


def _reference(e,words):
    ports,stored=_pins(e,words)
    g=rtl.Graph()
    g.inputs={k:g.make("IN",k) for k in ports}
    g.clock=_CLOCK
    g.state_bits={k:g.make("IN",k) for k in stored}
    g.initial_state=dict.fromkeys(stored,0)
    symbols=list(g.inputs.values())
    address=symbols[:e.aw]
    capture=symbols[e.aw]
    terms={}
    drivers=[]
    for r in range(e.depth):
        active=_match(g,address,r)
        if words is None:
            offset=e.aw+1+r*e.width
            data=tuple(symbols[offset:offset+e.width])
        else:
            data=logic.const(words[r],e.width)
        drivers.append(_mask(g,data,active))
        for j in range(e.lanes):
            part=slice(4*j,4*j+4)
            terms["reader",r,j]=data[part]
            terms["read",r,j]=drivers[-1][part]
            terms["inhibit",r,j]=(-active,)*4
    for (_,j,k),(_,rows) in e.banks.items():
        terms["bank",j,k]=_join(g,[drivers[r][4*j:4*j+4] for r in rows])
    live=_join(g,drivers)
    for j in range(e.lanes):
        digit=live[4*j:4*j+4]
        terms["bus",j]=digit
        for k in range(1,4):
            terms["adc",j,1<<k]=digit[:k]+(-1,)*(4-k)
            terms["adc_weight",j,1<<k]=tuple(digit[k] if k==i else -1 for i in range(4))
            terms["adc_gap",j,1<<k]=_positive(g,logic.const(1<<k,4),digit[:k+1]+(-1,)*(3-k))
    output=logic.Logic(g,"ripple").choose(capture,live,tuple(g.state_bits.values()))
    g.next_bits=dict(zip(stored,output,strict=True))
    g.outputs=_ports(terms,live,[-capture]*e.width,output)
    return cluster_logic._reference(g),terms


def _physical(e,words):
    g=rtl.Graph()
    pins,stored=_pins(e,words)
    inputs=_entry(g,"IN",pins)
    states=_entry(g,"STATE",stored)
    old=dict(zip(e.locks,states.values(),strict=True))
    op=logic.Logic(g,"ripple")
    values={p:(inputs[k],)*4 for p,k in zip(e.inputs,pins[:e.aw+1],strict=True)}
    for p,(r,j) in e.barrels.items():
        values[p]=(tuple(inputs[f"socket{r}_{4*j+i}"] for i in range(4)) if words is None
                   else logic.const(words[r]>>(4*j),4))
    for p in e.order:
        if p not in values:
            kind,src,arg,_=e.eq[p]
            values[p]=_blast(g,op,kind,[values[q] for q in src],arg,old.get(p))
    data=[op.fold("OR",values[eq[1][0]]) for eq in e.locks.values()]
    holds=[op.fold("OR",values[eq[1][1]]) for eq in e.locks.values()]
    lamps=[values[p][0] for p in e.outputs]
    outputs=_ports({k:values[p] for k,p in e.points().items()},data,holds,lamps)
    return dict(inputs=inputs,state=states,nodes=g.nodes,outputs=outputs,
                next=dict(zip(states,(values[p][0] for p in e.locks),strict=True)),
                clock=_CLOCK,initial_state=dict.fromkeys(states,0))


def miter(e,words=None):
    gold,terms=_reference(e,words)
    require(terms.keys()==e.points().keys(),"incomplete open-content proof interface")
    graph=_physical(e,words)
    return gold,graph,4*(len(terms)+e.width)


def imager(board):
    return Extracted(board).image


def image(board,program,drive,held):
    return imager(board)(program,drive,held)


def probes(board):
    return observed(Extracted(board))


def _run(e,folder,records,words,replay):
    gold,graph,required=miter(e,words)
    if not replay:
        folder.mkdir(parents=True,exist_ok=True)
        require(not any(folder.iterdir()),"refuse to replace a ROM certificate")
    records.update({"physical.json":graph,"reference.json":asdict(gold)})
    for key,data in records.items():
        io.freeze(folder/key,data,replay)
    numeric=integer_check(e,words)
    if not replay:
        proof=redproof.prove(gold,graph,folder,timeout_ms=240000,lemmas=True)
        require(proof["status"]=="PROVED",f"ROM proof {proof['status']}: {proof.get('reason','')}")
    verified=redproof.replay(gold,graph,folder,timeout_ms=240000)
    free=e.depth*e.width if words is None else 0
    require(verified["checked_bits"]==required and verified["status"]=="PROVED"
            and verified["data_bits"]==free+e.aw+1 and verified["state_bits"]==e.width,
            "incomplete ROM proof or bound socket in open mode")
    return dict(depth=e.depth,width=e.width,lvs="PASS",encoding="hex",cell_bits=4,
                contacts_sha256=e.digest,read_tracks=e.read_tracks,mask_count=len(e.barrels),
                socket_bits=e.depth*e.width,free_socket_bits=free,socket_sha256=io.sha(e.cells),
                capture_rt=e.capture_rt,capture_skew_rt=0,delay_rt=e.delay,integer=numeric,
                physical_nodes=verified["physical_nodes"],bank_arms=len(e.banks),
                hashes={k:digest(folder/k) for k in (*records,"redproof.json","redproof.trace")},
                **{k:verified[k] for k in ("status","checked_bits","reference_sha256",
                                           "physical_graph_sha256","miter_sha256","evidence_sha256")})


def verify_image(board,program,folder,*,replay=False):
    words=validate_program(program,board.width)
    folder=Path(folder)
    summary=_run(Extracted(board),folder,{"program.json":words},words,replay)
    summary.update(format="minechip/hybrid4-hex-program-1",program_sha256=io.sha(words))
    return io.freeze(folder/"summary.json",summary,replay)


def certify(board,folder,*,words=None,replay=False):
    e=Extracted(board)
    folder=Path(folder)
    require(set(e.locks)<=set(board.late)<=board.blocks.keys()
            and len(set(board.late))==len(board.late),"unprotected ROM output bank")
    records={
        "geometry.json":[[*p,s] for p,s in sorted(board.blocks.items())],
        "pins.json":dict(depth=e.depth,width=e.width,cells=e.cells,
                         inputs=e.inputs,outputs=e.outputs,late=board.late,
                         probes=sorted(e.probes.items(),key=lambda row:repr(row[0]))),
        "contacts.json":[[p,*eq,e.arr[p]] for p,eq in sorted(e.eq.items())],
    }
    result=_run(e,folder,records,None,replay)
    result.update(format="minechip/hybrid4-hex-rom-1",blocks=len(board.blocks))
    if words is not None:
        closed=verify_image(board,words,folder/"closed",replay=replay)
        result["closed"]=dict(checked_bits=closed["checked_bits"],status=closed["status"],
                              program_sha256=closed["program_sha256"],
                              summary_sha256=digest(folder/"closed"/"summary.json"))
    return io.freeze(folder/"summary.json",result,replay)


def load(folder):
    folder=Path(folder)
    meta=io.read(folder/"summary.json")
    for key in ("pins.json","geometry.json"):
        require(digest(folder/key)==meta["hashes"][key],"altered ROM socket or voxel image")
    pins=io.read(folder/"pins.json")
    rows=io.read(folder/"geometry.json")
    cells=tuple(tuple(map(tuple,row)) for row in pins["cells"])
    blocks={tuple(xyz):raw for *xyz,raw in rows}
    require(len(blocks)==len(rows)==meta["blocks"] and io.sha(cells)==meta["socket_sha256"]
            and all(pins[k]==meta[k] for k in ("depth","width")),"inconsistent ROM geometry")
    return SimpleNamespace(width=pins["width"],depth=pins["depth"],cells=cells,blocks=blocks,
                           inputs=list(map(tuple,pins["inputs"])),outputs=list(map(tuple,pins["outputs"])),
                           late=list(map(tuple,pins["late"])),probes={tuple(k):tuple(p) for k,p in pins["probes"]})


load_board=load
