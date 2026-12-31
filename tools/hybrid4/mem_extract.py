"""Mixed-strength memory LVS from raw contacts with edge-specific feedback cuts.

Each transparent latch is recovered as its own strongly connected component.
Only the feedback gate's rear *edge* reads prior state. The same conductor can
be the source of an independent read gate and that branch sees the updated Q.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from graphlib import TopologicalSorter, CycleError
from hashlib import sha256
import json

from rededa.export import anvil
from rededa.pnr import signal_strength as ss
from rededa.verify.hex import _number
from tools.weave3_micro.meter import require

from .extract import _capture, _sole, _word


@dataclass(frozen=True)
class Latch:
    junction: tuple
    write: tuple
    feedback: tuple
    retained: tuple
    loop: frozenset


def components(deps):
    """Iterative Kosaraju traversal, even for very long physical buses."""
    seen, finish, reverse = set(), [], defaultdict(list)
    for p, parents in deps.items():
        for q in parents:
            require(q in deps, "contact outside the extracted network")
            reverse[q].append(p)
    for p in deps:
        if p in seen:
            continue
        stack = [(p, False)]
        while stack:
            q, post = stack.pop()
            if post:
                finish.append(q)
            elif q not in seen:
                seen.add(q)
                stack.append((q, True))
                stack.extend((v,False) for v in deps[q] if v not in seen)
    seen.clear()
    for p in reversed(finish):
        if p in seen:
            continue
        stack, members = [p], set()
        while stack:
            q = stack.pop()
            if q not in seen:
                members.add(q)
                seen.add(q)
                stack.extend(reverse[q])
        if len(members)>1 or p in deps[p]:
            yield frozenset(members)


def latch(equations, loop):
    def eq(p):
        return equations[p][:2]

    junction = _sole((p for p in loop if eq(p)[0]=="max" and len(eq(p)[1])==2),
                     "feedback must have exactly one two-input storage junction")
    drivers = eq(junction)[1]
    feedback = _sole((q for q in drivers if q in loop), "ambiguous return driver")
    write = _sole((q for q in drivers if q not in loop), "no independent data injection")
    for p in (write,feedback):
        op,src = eq(p)
        require(op=="subtract" and len(src)==2 and src[1] not in loop,
                f"invalid memory mask at {p}")
    retained = eq(feedback)[1][0]
    require(retained in loop and eq(retained)[0] in {"max","compare"},
            "unregistered feedback input")
    # All other sites on the closed path must transport arbitrary 0..15.
    # A restoring repeater, second injection or inverted carry is forbidden.
    chain = {junction, feedback}
    p = retained
    comparators = 0
    while p != junction:
        op,src = eq(p)
        require(p in loop and p not in chain and op in {"max","compare"} and len(src)==1,
                "non-unary or non-strength feedback path")
        comparators += int(op=="compare")
        chain.add(p)
        p, = src
    require(chain==loop and comparators>0, "extra feedback or no stored comparator")
    return Latch(junction,write,feedback,retained,loop)


def _phase_distance(eq, order, source):
    """Minimum and maximum structural RT from the strobe, ignoring stable data."""
    lo,hi = {source:0}, {source:0}
    for p in order:
        _,src,_,delay = eq[p]
        parents = [q for q in src if q in lo]
        if parents:
            lo[p] = min(lo[q] for q in parents)+delay
            hi[p] = max(hi[q] for q in parents)+delay
    return lo,hi


class Extracted:
    def __init__(self, board):
        self.depth,self.width,self.reads = board.depth,board.width,board.reads
        self.lanes = self.width//4
        self.aw = (self.depth-1).bit_length()
        require(self.depth>=2 and self.depth==(1<<self.aw) and self.width>=4
                and self.width%4==0 and self.reads in (1,2),"invalid memory interface")
        self.inputs,self.outputs = list(board.inputs),list(board.outputs)
        require(len(self.inputs)==len(set(self.inputs))==self.width+self.aw*(1+self.reads)+3
                and len(self.outputs)==len(set(self.outputs))==self.width*self.reads,
                "aliased or missing memory terminal")
        self.we,self.clock,self.capture = self.inputs[-3:]
        self.blocks = dict(board.blocks)
        self.probes = dict(board.probes)
        self._contacts()
        self._cuts()
        self._check_paths()
        self.digest = sha256(json.dumps([sorted(board.blocks.items()),self.inputs,self.outputs,
            sorted((repr(k),p) for k,p in self.probes.items()), sorted(self.eq.items())],
            separators=(",",":")).encode()).hexdigest()

    def _contacts(self):
        self.walls = {}
        links = {}
        if any(raw.partition("[")[0]=="deepslate_brick_wall" for raw in self.blocks.values()):
            from . import wallclock
            commands=[self.capture]
            if self.reads==2:
                commands.append(self.we)
            self.blocks,links,self.walls=wallclock.recover_many(self.blocks,commands)
            require(self.capture in self.walls and set(links.values())==self.walls.keys()
                    and self.walls.keys()<=set(commands), "unattached or foreign control wall")
        lamps={p for p,v in self.blocks.items() if v=="redstone_lamp"}
        require(lamps==set(self.outputs),"extra or missing lamp")
        require(not any("powered=true" in raw or "locked=true" in raw or "lit=false" in raw
                        for raw in self.blocks.values()),"unexpected powered fixture")
        view=ss._Layout([(*p,"cyan_concrete" if p in lamps else s) for p,s in self.blocks.items()],
                        barrels=getattr(self,"barrels",()))
        require(view.controls==set(self.inputs),"memory pins disagree with physical levers")
        self.locks=dict(_capture(view,p) for p in self.outputs)
        require(len(self.locks)==len(lamps),"shared or unattached capture register")
        eq,fanout=self.eq,self.fanout={},defaultdict(set)
        todo=list(reversed(self.outputs))
        while todo:
            p=todo.pop()
            if p in eq:
                continue
            if p in self.locks:
                equation=self.locks[p]
            elif p in lamps:
                equation=("lamp",tuple(view.drivers(p)),-1,0)
            elif p in links:
                view.support(p,ss._DOWN)
                equation=("repeater",(links[p],),-1,3)
            else:
                equation=view.equation(p)
            kind,src,arg,_=eq[p]=equation
            if kind in ("compare","subtract"):
                require(arg<0,f"overridden comparator input at {p}")
            if kind=="max":
                require(1<=len(src)<=3,f"undriven or overfull junction {p}")
            for q in src:
                fanout[q].add(p)
            todo.extend(src)
        supports={ss._add(pin,view.at(pin)[1]):pin for pin in self.walls}
        require(len(supports)==len(self.walls),"two wall commands share an attachment")
        for p in view.cells.keys()-eq.keys():
            if p in supports:
                require(view.at(p)[0]=="solid" and set(view.drivers(p))=={supports[p]},
                        "wall lever contacts another driver")
                continue
            above=ss._add(p,ss._UP)
            require(view.at(p)[0] in {"solid","glass"} and above in eq
                    and view.at(above)[0] in ss._DIODES,
                    f"unused or unsupported device {p} {view.cells[p]}")
        require(set(self.probes.values())<=eq.keys() and set(links)<=eq.keys(),
                "detached internal observation or wall endpoint")
        self.comparators=sorted(q for q,item in eq.items()
                                if item[0] in ("compare","subtract") or q in links)

    def _cuts(self):
        deps={p:eq[1] for p,eq in self.eq.items()}
        cells=[latch(self.eq,group) for group in components(deps)]
        require(len(cells)==self.depth*self.lanes,"wrong number of independent retention loops")
        slots = {(r,j):self.probes.get(("q",r,j)) for r in range(self.depth)
                 for j in range(self.lanes)}
        by_point={cell.junction:cell for cell in cells}
        require(set(slots.values())==by_point.keys(),"wrong memory association or duplicate Q")
        self.cells={k:by_point[p] for k,p in slots.items()}
        self.cuts={cell.feedback:k for k,cell in self.cells.items()}
        for (r,j),cell in self.cells.items():
            for label,p in (("write",cell.write),("feedback",cell.feedback)):
                require(self.probes.get((label,r,j))==p, "masked write or retention endpoint changed")
            deps[cell.feedback]=deps[cell.feedback][1:]
        self.deps=deps
        try:
            self.order=tuple(TopologicalSorter(deps).static_order())
        except CycleError as exc:
            raise ValueError("feedback outside legal memory cut") from exc
        self.arr,self.support,self.upstream={},{},{}
        for p in self.order:
            op,_,_,delay=self.eq[p]
            sources=deps[p]
            self.arr[p]=delay+max((self.arr[q] for q in sources),default=0)
            self.support[p]={p} if op=="lever" else set().union(*(self.support[q] for q in sources))
            self.upstream[p]=frozenset((self.cuts[p],)) if p in self.cuts else frozenset().union(
                *(self.upstream[q] for q in sources))
        self.delay=max(self.arr.values())

    def _capture_paths(self):
        self.capture_arrivals=[]
        for _,(_, (data,lock),_,delay) in self.locks.items():
            require(self.capture not in self.support[data] and self.support[lock]=={self.capture},
                    "cross-domain register control")
            self.capture_arrivals.append(self.arr[lock]+delay)
            polarity,q=0,lock
            while q!=self.capture:
                op,src,_,_=self.eq[q]
                require(op in {"max","torch","repeater"} and len(src)==1,
                        "non-monotone capture control")
                polarity ^= int(op=="torch")
                q,=src
            require(polarity==1,"capture aperture inverted")
        require(len(set(self.capture_arrivals))==1,f"skewed capture {self.capture_arrivals}")
        self.capture_rt=self.capture_arrivals[0]

    def _check_paths(self):
        self._capture_paths()
        wa=set(self.inputs[self.width:self.width+self.aw])
        controls=wa|{self.we,self.clock}
        before={}
        self.handoff=[]
        lo,hi=_phase_distance({p:(k,self.deps[p],a,d) for p,(k,_,a,d) in self.eq.items()},
                              self.order,self.clock)
        seen_reads=set()
        masked=[set() for _ in range(self.reads)]
        for (r,j),cell in self.cells.items():
            wsrc,wgate=self.eq[cell.write][1]
            fgate=self.eq[cell.feedback][1][1]
            require(self.eq[wgate][0]=="repeater" and self.eq[wgate][3]==4
                    and self.eq[fgate][0]=="repeater" and self.eq[fgate][3]==1,
                    "wrong retention handoff delays")
            require(self.support[wgate]==self.support[fgate]==controls,
                    f"foreign or missing write control at row {r}, lane {j}")
            require(not self.upstream[wgate] and not self.upstream[fgate],
                    "write mask depends on storage")
            gap=lo[wgate]-hi[fgate]
            self.handoff.append(gap)
            require(gap>0, f"feedback closes too late at row {r}, lane {j}")
            upstream=self.upstream[wsrc]
            require((r,j) not in upstream and all(k==j for _,k in upstream),
                    "cross-column or same-row recirculation")
            if self.reads==1:
                require(not upstream,"dedicated write bus includes a stored value")
            before[r,j]=upstream
            for port in range(self.reads):
                mask=self.probes.get(("read",port,r,j))
                require(mask in self.eq and mask not in seen_reads,"missing or aliased read mask")
                seen_reads.add(mask)
                kind,pins,_,_=self.eq[mask]
                require(kind in ("subtract","compare") and len(pins)==2,"uncontrolled read mask")
                src,control=pins
                require(self.eq[control][0]=="repeater" and self.eq[control][3]==1,
                        "read mask requires a full-swing control")
                while src not in cell.loop:
                    op,parents,_,_=self.eq[src]
                    require(op in ("max","compare") and len(parents)==1,
                            f"read port {port} bypassed storage row {r}, lane {j}")
                    src,=parents
                offset=self.width+(port+1)*self.aw
                select=set(self.inputs[offset:offset+self.aw])
                inhibited=self.we in self.support[control]
                masked[port].add(inhibited)
                if inhibited:
                    select.add(self.we)
                require(self.support[control]==select and not self.upstream[control],
                        f"wrong read control, port {port} row {r} lane {j}")
        require(all(len(states)==1 for states in masked),"a read port only partly inhibits on WE")
        self.read_inhibited=frozenset(i for i,v in enumerate(masked) if True in v)
        require((not self.read_inhibited if self.reads==1 else 0 in self.read_inhibited),
                "write isolation disagrees with the data bus")
        if self.reads==2:
            # Infer the sub-banks from the contacts. Each connected segment
            # is a directed chain and each cell may see only preceding rows.
            for key,prefix in before.items():
                require(all(before[k]<prefix for k in prefix)
                        and sorted(len(before[k]) for k in prefix)==list(range(len(prefix))),
                        "multiple data parents or unordered shared bus")
                require(all((r,key[1]) in prefix for r,_ in prefix),"foreign data lane")
            tails=set(before)-set().union(*before.values())
            chains=[before[k]|{k} for k in sorted(tails)]
            require(sum(map(len,chains))==len(before) and all(len(c)>1 for c in chains),
                    "no shared read/write segment or duplicated row injection")
        self.shared_taps=sum(map(len,before.values()))
        self.before=before
        self._recover_banks()

    def _bus(self,port,j):
        return self.probes["bus",port,j]

    def _recover_banks(self):
        """Identify the independent bank ends by following each ADC upstream."""
        self.banks={}
        for port in range(self.reads):
            for j in range(self.lanes):
                q=self._bus(port,j)
                while self.eq[q][0] in {"max","compare"} and len(self.eq[q][1])==1:
                    q,=self.eq[q][1]
                op,arms,_,_=self.eq[q]
                require(op=="max" and len(arms)>=2,"missing parallel bank collector")
                groups=[]
                for p in arms:
                    kind,src,_,_=self.eq[p]
                    require(kind in {"compare","subtract"} and src,"unrestored bank end")
                    # Only a rear source establishes bank ownership. A fault
                    # driving a side input must not change the reference set.
                    provenance=self.upstream[src[0]]
                    require(provenance and all(lane==j for _,lane in provenance),
                            "empty or cross-nibble bank arm")
                    groups.append((tuple(sorted(r for r,_ in provenance)),p))
                require(sorted(r for rows,_ in groups for r in rows)==list(range(self.depth)),
                        "double-counted or disconnected bank row")
                for k,(rows,p) in enumerate(sorted(groups)):
                    self.banks[port,j,k]=(p,rows)

    def levels(self,drive,held,memory):
        """Simulate after settling. A transparent write has reached its final Q."""
        require(len(memory)==self.depth and all(type(v) is int and 0<=v<(1<<self.width)
                                                 for v in memory),"invalid retained word vector")
        values=dict(zip(self.inputs,_word(drive,len(self.inputs)),strict=True))
        stored=dict(zip(self.locks,_word(held,len(self.outputs)),strict=True))
        for p in self.order:
            if p in values:
                continue
            op,src,arg,_=self.eq[p]
            if p in self.cuts:
                r,j=self.cuts[p]
                levels=[memory[r]>>(4*j)&15,values[src[1]]]
            else:
                levels=[values[q] for q in src]
            if op=="lock":
                value=stored[p] if levels[1] else 15*int(bool(levels[0]))
                require(value==stored[p],f"output capture mismatch at {p}")
            elif op=="lamp":
                value=levels[0]
            else:
                value=_number(op,levels,arg)
            values[p]=value
        for (r,j),cell in self.cells.items():
            require(values[cell.retained]==values[cell.junction]==memory[r]>>(4*j)&15,
                    f"retention mismatch at row {r}, lane {j}")
        return values

    def image(self,drive,held,memory):
        values=self.levels(drive,held,memory)
        return self._image(drive,values)

    def _image(self,drive,values):
        states={}
        for p,raw in self.blocks.items():
            kind,props=anvil._parse(raw)
            attrs=props.copy()
            if kind in ("lever","repeater","comparator"):
                attrs["powered"]=str(bool(values[p])).lower()
                if kind=="repeater":
                    attrs["locked"]=str(bool(p in self.locks and values[self.eq[p][1][1]])).lower()
            elif kind in ("redstone_torch","redstone_wall_torch","redstone_lamp"):
                attrs["lit"]=str(bool(values[p])).lower()
            states[p]=anvil._state(kind,attrs)
        if self.walls:
            from . import wallclock
            for pin,spine in self.walls.items():
                wallclock.expand(spine,drive[self.inputs.index(pin)]=="1",states)
        return states,{p:values[p] for p in self.comparators}
