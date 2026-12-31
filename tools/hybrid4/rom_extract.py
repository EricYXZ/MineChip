"""Read an open Hex socket directly from barrel contacts and physical terminals."""
from __future__ import annotations

from graphlib import TopologicalSorter, CycleError

from rededa.verify.hex import _number
from tools.weave3_micro.meter import require

from . import lab_io as io
from .extract import _word
from .mem_extract import Extracted as Memory
from .mem_proof import _adc_points


class Extracted(Memory):
    """All barrel strengths are free inputs, never encoder-supplied voltage tags."""

    def __init__(self,board):
        self.inputs,self.outputs=list(board.inputs),list(board.outputs)
        self.width,self.depth,self.reads=board.width,board.depth,1
        self.lanes,self.aw=self.width//4,(self.depth-1).bit_length()
        require(self.width in (4,8,16,32) and self.depth==1<<self.aw
                and len(self.outputs)==len(set(self.outputs))==self.width
                and len(self.inputs)==len(set(self.inputs))==self.aw+1,
                "wrong ROM control and output interface")
        self.capture=self.inputs[-1]
        self.blocks=dict(board.blocks)
        self.probes=dict(board.probes)
        self.cells=tuple(tuple(tuple(p) for p in row) for row in board.cells)
        require(len(self.cells)==self.depth and all(len(row)==self.lanes for row in self.cells),
                "invalid ROM address width")
        self.barrels={point:(r,j) for r,row in enumerate(self.cells) for j,point in enumerate(row)}
        require(len(self.barrels)==self.depth*self.lanes and self.barrels.keys()==
                {p for p,s in self.blocks.items() if s.partition("[")[0]=="barrel"},
                "missing, aliased or unbound ROM barrel")
        self._contacts()
        self.deps={p:eq[1] for p,eq in self.eq.items()}
        try:
            self.order=tuple(TopologicalSorter(self.deps).static_order())
        except CycleError as exc:
            raise ValueError("feedback in read-only memory") from exc
        self.arr,self.support,self.upstream={},{},{}
        for p in self.order:
            kind,src,_,delay=self.eq[p]
            self.arr[p]=delay+max((self.arr[q] for q in src),default=0)
            self.support[p]={p} if kind=="lever" else set().union(*(self.support[q] for q in src))
            self.upstream[p]=(frozenset((self.barrels[p],)) if kind=="barrel"
                              else frozenset().union(*(self.upstream[q] for q in src)))
        self.delay=max(self.arr.values())
        self._capture_paths()
        self._check_reads()
        self._recover_banks()
        self.digest=io.sha([sorted(board.blocks.items()),self.inputs,self.outputs,self.cells,
                            sorted((repr(k),v) for k,v in self.probes.items()),sorted(self.eq.items())])

    def _bus(self,port,j):
        return self.probes["bus",j]

    def _check_reads(self):
        needed={}
        positions=set()
        for point,(r,j) in self.barrels.items():
            mask=self.probes.get(("read",r,j))
            require(mask in self.eq and mask not in positions,"unbound or duplicate ROM gate")
            positions.add(mask)
            kind,src,_,_=self.eq[mask]
            require(kind in ("compare","subtract") and len(src)==2,"uncontrolled ROM gate")
            reader,control=src
            require(self.eq[reader][:2]==("compare",(point,)) and self.fanout[point]=={reader}
                    and self.fanout[reader]=={mask},"wrong or unisolated programming contact")
            require(self.eq[control][0]=="repeater" and self.eq[control][3]==1
                    and self.support[control]==set(self.inputs[:-1])
                    and not self.upstream[control],"contaminated ROM word select")
            needed["reader",r,j]=reader
            needed["inhibit",r,j]=control
        buses=set()
        for j in range(self.lanes):
            track=self._bus(0,j)
            required={(r,j) for r in range(self.depth)}
            require(self.upstream[track]==required and track not in buses,
                    "missing data track or foreign read contact")
            buses.add(track)
            for weight in (8,4,2):
                adc=self.probes["adc",j,weight]
                kind,src,_,_=self.eq[adc]
                require(kind=="subtract" and len(src)==2 and self.upstream[adc]==required,
                        "unbound ROM converter residue")
                gap,correction=_adc_points(self,adc)
                needed["adc_weight",j,weight]=correction
                needed["adc_gap",j,weight]=gap
        for i,(_,(_, (data,lock),_,_)) in enumerate(self.locks.items()):
            require(self.upstream[data]=={(r,i//4) for r in range(self.depth)}
                    and not self.upstream[lock],"foreign ROM lane or data-controlled lock")
        self.read_tracks=len(buses)
        self.internal=needed

    def points(self):
        out={**self.probes,**self.internal}
        out.update({("bank",j,k):q for (_,j,k),(q,_) in self.banks.items()})
        return out

    def validate(self,program,drive,held):
        require(len(program)==self.depth and all(type(v) is int and 0<=v<1<<self.width for v in program),
                "expected unsigned ROM words")
        require(len(drive)==self.aw+1 and len(held)==self.width and not set(drive+held)-{"0","1"},
                "invalid ROM drive")
        addr=int(drive[:self.aw][::-1],2)
        require(drive[-1]=="0" or int(held[::-1],2)==program[addr],"wrong ROM readback")
        return addr

    def levels(self,program,drive,held):
        self.validate(program,drive,held)
        values=dict(zip(self.inputs,_word(drive,len(self.inputs)),strict=True))
        stored=dict(zip(self.locks,_word(held,len(self.outputs)),strict=True))
        values.update({p:program[r]>>(4*j)&15 for p,(r,j) in self.barrels.items()})
        for p in self.order:
            if p in values:
                continue
            op,src,arg,_=self.eq[p]
            levels=[values[q] for q in src]
            if op=="lock":
                value=stored[p] if levels[1] else 15*int(bool(levels[0]))
                require(value==stored[p],f"unexpected ROM sample at {p}")
            elif op=="lamp":
                value=levels[0]
            else:
                value=_number(op,levels,arg)
            values[p]=value
        return values

    def image(self,program,drive,held):
        return self._image(drive,self.levels(program,drive,held))
