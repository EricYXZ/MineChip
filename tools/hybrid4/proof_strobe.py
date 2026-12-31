"""Conditional proof of the downward capture spine and its Java contract.

The old command, every stored bulb phase, the new command and two pulse
indicators per tap are independent RedProof variables. A post transition
requires exactly one observer rising edge per receiver. Repeated commands
require silence. Java must separately establish these environment conditions,
including return to idle, a quiet initial state and the absence of extra edges.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from rededa import logic, redproof, rtl
from rededa.synth import cluster_logic
from tools.weave3_micro import meter
from tools.weave3_micro.meter import digest, require
from . import wallclock
from .proof import _entry

CLOCK = "settled_phase"


def _interface(n):
    inputs = ["command"] + [f"{k}{i}" for i in range(n) for k in ("pulse","extra")]
    state = ["previous"] + [f"bulb{i}" for i in range(n)]
    return inputs,state


def _reference(n):
    g=rtl.Graph()
    pins,stored=_interface(n)
    g.inputs={key:g.make("IN",key) for key in pins}
    g.state_bits={key:g.make("IN",key) for key in stored}
    g.clock=CLOCK
    g.initial_state=dict.fromkeys(stored,0)
    op=logic.Logic(g,"ripple")
    new=g.inputs["command"]
    previous=g.state_bits["previous"]
    transition=g.make("XOR",previous,new)
    g.next_bits={"previous":new}
    # The implication must hold for either possible coherent old phase.
    # Keep the rejection flags and all raw state outputs unguarded as well.
    out={f"induction{i}":1 for i in range(n)}
    accepted=[]
    for i in range(n):
        pulse,extra=(g.inputs[f"{k}{i}"] for k in ("pulse","extra"))
        old=g.state_bits[f"bulb{i}"]
        coherent=-g.make("XOR",old,previous)
        valid=g.make("AND",coherent,-g.make("XOR",pulse,transition),-extra)
        accepted.append(valid)
        # All pulse assignments are defined, even those outside the contract.
        changed=op.mux(pulse,-extra,extra)
        after=op.mux(changed,-old,old)
        g.next_bits[f"bulb{i}"]=after
        out.update({f"required{i}":transition,f"accepted{i}":valid,f"lit{i}":after})
        out.update({f"reader{i}_{k}":after for k in range(4)})
    out["accepted"]=g.make("AND",*accepted)
    g.outputs=out
    return cluster_logic._reference(g)


def _physical(n, fault=None):
    """On each input pulse the real copper receiver toggles exactly once."""
    require(n>0 and fault in (None,"lost","double","reader","ignore_extra"),"invalid strobe")
    g=rtl.Graph()
    pins,stored=_interface(n)
    inputs=_entry(g,"IN",pins)
    state=_entry(g,"STATE",stored)
    current,old=inputs["command"],state["previous"]
    def transition(a,b):
        return g.make("OR",g.make("AND",a,-b),g.make("AND",-a,b))
    post=transition(old,current)
    next_state={"previous":current}
    out={}
    agreements=[]
    correct=[]
    for i in range(n):
        first,extra=(inputs[f"{k}{i}"] for k in ("pulse","extra"))
        prior=state[f"bulb{i}"]
        # Qualification sees the actual events, independent of whether the
        # receiver loses one, toggles twice or misreports the resulting level.
        bad=g.make("OR",transition(prior,old),transition(post,first),
                   -1 if not i and fault=="ignore_extra" else extra)
        agreements.append(-bad)
        if not i and fault=="lost":
            first=-1
        updated=transition(prior,first)
        if not i and fault=="double":
            updated=transition(updated,first)
        lit=transition(updated,extra)
        reader=-lit if not i and fault=="reader" else lit
        correct.append(g.make("AND",-transition(lit,current),-transition(reader,current)))
        next_state[f"bulb{i}"]=lit
        out.update({f"required{i}":post,f"accepted{i}":-bad,f"lit{i}":lit})
        out.update({f"reader{i}_{k}":reader for k in range(4)})
    allowed=g.make("AND",*agreements)
    out["accepted"]=allowed
    out.update({f"induction{i}":g.make("OR",-allowed,v) for i,v in enumerate(correct)})
    return dict(inputs=inputs,state=state,outputs=out,nodes=g.nodes,clock=CLOCK,
                next=next_state,initial_state=dict.fromkeys(stored,0))


def _spines(board):
    """Each physical shaft must have its own command and distinct receivers."""
    bridge=(len(board.outputs)==2*getattr(board,"width",0)+1
            and len(board.inputs)==len(board.outputs)+2)
    allowed=(board.inputs[-3:] if bridge else
             board.inputs[-3::2] if getattr(board,"reads",1)==2 else board.inputs[-1:])
    _,links,spines=wallclock.recover_many(board.blocks,allowed)
    require((bridge or board.inputs[-1] in spines) and spines.keys()==set(links.values())
            and spines.keys()<=set(allowed),"unbound or foreign wall command")
    require(sum(len(s.readers) for s in spines.values())==len(links)
            and len(set(board.inputs))==len(board.inputs),"ambiguous wall terminal")
    result={}
    digest_board=redproof._digest(sorted(board.blocks.items()))
    for control,spine in spines.items():
        readers=sorted(q for q,v in links.items() if v==control)
        require(readers==sorted(spine.readers) and readers,"misbound wall readers")
        index=board.inputs.index(control)
        result[index]=_layout(board,control,spine,readers,digest_board)
    return dict(sorted(result.items()))


def _layout(board,control,spine,readers,digest_board):
    taps=[]
    for x,y,z in readers:
        bulb=(x,y,z+1)
        require(bulb in board.late,"bulb installed before stabilization")
        taps.append([[x,y,z+i] for i in (3,2,1,0)])
    return dict(control=list(control),head=list(spine.head),taps=taps,
                assembly_sha256=digest_board,
                words=["post","observer","bulb","reader"])


def _column(geometry,folder,replay):
    """Certify the phase criterion, and replay all four deliberately faulty receivers."""
    taps=len(geometry["taps"])
    reference=_reference(taps)
    if not replay:
        folder.mkdir(parents=True,exist_ok=True)
        require(not any(folder.iterdir()),"refusing to replace a strobe witness")
    from .lab_io import freeze
    freeze(folder/"spine.json",geometry,replay)
    freeze(folder/"reference.json",asdict(reference),replay)
    outcomes={}
    for mutation in (None,"lost","double","reader","ignore_extra"):
        key=mutation or "nominal"
        destination=folder/key
        physical=_physical(taps,mutation)
        if not replay:
            destination.mkdir()
        freeze(destination/"physical.json",physical,replay)
        if not replay:
            redproof.prove(reference,physical,destination)
        rep=redproof.replay(reference,physical,destination)
        expect="COUNTEREXAMPLE" if mutation else "PROVED"
        require(rep["status"]==expect and rep["checked_bits"]==9*taps+2,
                "partial endpoint proof or undetected strobe fault")
        if mutation in ("lost","double","reader"):
            witness=rep["counterexample"]
            bits=witness["inputs"]
            previous=witness["state"]["previous"]
            require(all(v==previous for v in witness["state"].values())
                    and all(bits[f"pulse{i}"]==(previous^bits["command"])
                            and not bits[f"extra{i}"] for i in range(taps)),
                    "counterexample did not exercise a legal input transition")
        outcomes[key]=dict(status=expect,checked_bits=rep["checked_bits"],
                            hashes={p.name:digest(p) for p in sorted(destination.iterdir())})
    result=dict(format="minechip/hybrid4-strobe-1",status="PROVED",taps=taps,
                checked_bits=9*taps+2,graph_sha256=geometry["assembly_sha256"],
                environment=["one stable command per phase", "coherent old bulb and post states",
                             "one rising observer pulse iff command changed", "no extra pulses",
                             "idle observer and unpowered bulb at sample"],
                scope="Conditional state induction. A passing Java wall trace is also required.",
                cases=outcomes,spine_sha256=digest(folder/"spine.json"),
                reference_sha256=digest(folder/"reference.json"))
    return freeze(folder/"summary.json",result,replay)


def _select(board,layouts,pin):
    index=board.inputs.index(board.inputs[pin])
    require(index in layouts,"selected terminal does not control a wall")
    return index


def certify(board,folder,*,pin=None,replay=False):
    """Independent inductions have disjoint commands, phase variables and tap identities."""
    from . import lab_io as io
    folder=Path(folder)
    layouts=_spines(board)
    if pin is not None or len(layouts)==1:
        return _column(layouts[_select(board,layouts,next(iter(layouts)) if pin is None else pin)],folder,replay)
    if not replay:
        folder.mkdir(parents=True,exist_ok=True)
        require(not any(folder.iterdir()),"refusing to replace a multi-wall witness")
    records=[]
    for index,layout in layouts.items():
        path=folder/f"pin-{index}"
        proof=_column(layout,path,replay)
        records.append(dict(pin=index,control=layout["control"],head=layout["head"],
                            taps=proof["taps"],checked_bits=proof["checked_bits"],
                            spine_sha256=proof["spine_sha256"],
                            summary_sha256=digest(path/"summary.json")))
    result=dict(format="minechip/hybrid4-strobe-set-1",status="PROVED",columns=records,
                checked_bits=sum(r["checked_bits"] for r in records),
                taps=sum(r["taps"] for r in records),
                pins_sha256=io.sha([board.inputs,board.outputs]),
                graph_sha256=next(iter(layouts.values()))["assembly_sha256"],
                scope="Independent phase inductions. Java must witness both pulse sequences.")
    return io.freeze(folder/"summary.json",result,replay)


def audit_cold(board, folder, *, pin=None, port=None):
    """Audit every shaft before returning a requested column or the complete set."""
    from .lab_io import sha
    layouts=_spines(board)
    reports={i:_audit_column(board,folder,layout,layouts,port) for i,layout in layouts.items()}
    if pin is not None or len(reports)==1:
        return reports[_select(board,layouts,next(iter(layouts)) if pin is None else pin)]
    columns=[dict(pin=i,control=layouts[i]["control"],head=layouts[i]["head"],**r)
             for i,r in reports.items()]
    return dict(status="PASS",columns=columns,taps=sum(r["taps"] for r in columns),
                result_sha256=digest(Path(folder)/"result.json"),
                pins_sha256=sha([board.inputs,board.outputs]),graph_sha256=columns[0]["graph_sha256"])


def _audit_column(board,folder,layout,layouts,port):
    """Bind a checked cold_wall trace to the exact RedProof pulse interface.

    Run after cold.cold(..., replay=True). That audit recovers the wall trace
    from every Java material event. Here we verify tap identities, all phase
    transitions, live reader amplitudes and the actual Anvil parking boundary.
    """
    from . import cold, lab_io as io
    from rededa.export import anvil
    folder=Path(folder)
    header=io.read(folder/"header.json")
    data=io.read(folder/"result.json")
    if port is not None:
        require(port.bits==4 and io.sha(port.identity())==io.sha(header["board"])
                and io.sha(board.cells)==io.sha(port.cells)
                and io.sha(header["second"])==data["second_sha256"],
                "cold trace uses another ROM or program")
    # The lab binds flat [x,y,z,state] rows. The strobe trace separately
    # hashes [(x,y,z),state] pairs. Rebuild both from this very same board.
    voxels = io.sha([[*p,raw] for p,raw in sorted(board.blocks.items())])
    require(data["status"]=="CLOSED" and data["loads"]==3 and len(data["rounds"])==4
            and data["header_sha256"]==digest(folder/"header.json")
            and header["board"]["voxels_sha256"]==voxels
            and header["board"]["pins_sha256"]==io.sha([board.inputs,board.outputs]),
            "missing or unrelated cold chain")
    control=board.inputs.index(tuple(layout["control"]))
    comparators=sorted(p for p,s in board.blocks.items() if anvil._parse(s)[0]=="comparator")
    readers=[tuple(tap[-1]) for tap in layout["taps"]]
    cols=[comparators.index(p) for p in readers]
    rows=[]
    for stage,r in enumerate(data["rounds"]):
        path=folder/f"stage{stage}"
        launch=io.read(path/"launch.json")
        require(r["status"]=="PASS" and r["stage"]==stage and r["clean"]
                and not r["pending_block_or_fluid_ticks"] and r["take"]==launch["take"]
                and launch["raw_sha256"]["samples.csv"]==digest(path/"samples.csv")
                and launch["raw_sha256"]["events.csv"]==digest(path/"events.csv"),
                "unbound strobe evidence")
        wall=r["wall"]
        columns={c["pin"]:c for c in wall["columns"]}
        require(len(columns)==len(wall["columns"]) and columns.keys()==layouts.keys(),
                "missing, repeated or unrelated control column")
        column=columns[control]
        head_x,top,head_z=layout["head"]
        first=layout["taps"][0][0][1]
        require(column["taps"]==layout["taps"] and column["lever"]==layout["control"]
                and column["repeater"]==[head_x-2,top-1,head_z]
                and column["trapdoor"]==[head_x-1,top,head_z]
                and column["posts"]==[[head_x,y,head_z] for y in range(first,top+1)]
                and column["pin"]==control and wall["max_tap_skew_gt"]==0,
                "different physical wall or skewed readout")
        assert_edges=iter(column["edges"])
        active=0
        changes=phases=0
        delays=set()
        for i,sample in enumerate(meter._csv(path/"samples.csv")):
            wanted=int(sample["inputs"][control])
            if active!=wanted:
                ev=next(assert_edges,None)
                require(ev and ev["phase"]==i and ev["high"]==bool(wanted)
                        and ev["lever_gt"]==0 and ev["driver_gt"]==ev["door_gt"]
                        and len(ev["posts_gt"])==len(column["posts"])
                        and all(t==ev["driver_gt"] for t in ev["posts_gt"])
                        and len(ev["taps_gt"])==len(readers), "missed wall transition")
                for start,end,rise,fall,toggle,report in ev["taps_gt"]:
                    require(start==rise==toggle and end==fall and end-start==2
                            and ev["driver_gt"]<start<report, "wrong tap phase sequence")
                    delays.add(report)
                changes+=1
                active=wanted
            require(sample["status"]=="PASS" and all(
                int(sample["cell_power_hex"][j],16)==15*wanted for j in cols),
                "wrong physical tap amplitude")
            phases+=1
        totals=sum(len(c["edges"])*len(c["taps"]) for c in columns.values())
        require(not active and phases==r["phases"] and changes>0 and next(assert_edges,None) is None
                and wall["observer_pulses"]==wall["bulb_toggles"]==totals,
                "extra pulse, missing toggle or unparked phase")
        anvil_rows=io.read(path/"anvil.json")
        bounds=cold.extent(board.blocks)
        if port is None:
            material,levels=cold._decode(anvil_rows,bounds)
        else:
            from .flash_records import _split_projection
            require(digest(path/"inventory.json")==r["inventory_sha256"]
                    and r["saved_program_sha256"]==data["second_sha256"],
                    "stale or unbound ROM inventory")
            material,levels=_split_projection(anvil_rows,bounds,port,io.read(path/"inventory.json"),
                                               header["second"])
        require(cold.state_hash(material,levels)==launch["anvil_crosscheck"]
                and all(levels[q]==0 for q in readers)
                and all(anvil._parse(material[tuple(t[2])])[1]["lit"]=="false"
                        for t in layout["taps"]), "unparked bulb or comparator in save")
        rows.append(dict(stage=stage,phases=phases,changes=changes,toggles=changes*len(readers),
                         reader_delays_gt=sorted(delays)))
    return dict(status="PASS",taps=len(readers),rounds=rows,
                result_sha256=digest(folder/"result.json"),graph_sha256=layout["assembly_sha256"])
