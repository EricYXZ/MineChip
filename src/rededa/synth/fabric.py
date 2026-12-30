"""Phase-aware multi-level covering for the two-block-pitch process.

At a crossing a torch complements a solid rail. A physical collector therefore
computes a NAND of *positive physical pins*, optionally inverted on exit.
Signs are optimized during covering; no implicit inversion survives placement.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import cache
from graphlib import TopologicalSorter
from itertools import pairwise
from .. import synth


@dataclass(frozen=True, slots=True)
class Gate:
    args: tuple[int,...]
    inv: bool=False

    @property
    def kind(self):
        return ('INV' if self.inv else 'BUF') if len(self.args)==1 else ('NAND' if self.inv else 'AND')


@dataclass
class Circuit:
    inputs: dict[str,int]
    state: dict[str,int]
    clock: str|None
    gates: dict[int,Gate]=field(default_factory=dict)
    outputs: dict[str,int]=field(default_factory=dict)
    next: dict[str,int]=field(default_factory=dict)
    ties: dict[int,int]=field(default_factory=dict)

    @property
    def endpoints(self):
        return list(dict.fromkeys([*self.next.values(), *getattr(self, "write_enable", {}).values(),
                                   *self.outputs.values()]))

    @property
    def terminals(self):
        return list(dict.fromkeys([*self.next.values(), *getattr(self, "write_enable", {}).values(),
                                   *(v for v in self.outputs.values() if v not in self.state.values())]))

    @property
    def sources(self):
        return [*self.state.values(),*self.inputs.values(),*self.ties]

    def as_dict(self):
        result = dict(inputs=self.inputs,state=self.state,clock=self.clock,
                      cells={i:dict(op=c.kind,pins=c.args) for i,c in self.gates.items()},
                      outputs=self.outputs,next=self.next,constants=self.ties)
        if getattr(self, "write_enable", None):
            result["write_enable"] = self.write_enable
        return result


class Products:
    """A complemented-edge DAG with factoring, structural hashing and absorption."""
    def __init__(self,g,fanin):
        self.g=g
        self.start=max(g.nodes)+1
        self.cache={}
        self.terms={}
        self.fanin=fanin

    def product(self,*args):
        vals=set(args)-{1}
        if -1 in vals or any(-v in vals for v in vals):
            return -1
        # A & A.B = A.B, A & ~(A.B) = A & ~B. Bound rewriting by fan-in.
        for v in sorted(tuple(vals)):
            if v not in vals: continue
            sub=self.terms.get(abs(v))
            if sub is None:continue
            if v>0:
                if any(-u in vals for u in sub): return -1
                vals.difference_update(sub)
            elif len(sub)==2:
                a,b=sub
                if -a in vals or -b in vals:
                    vals.remove(v)
                elif a in vals or b in vals:
                    vals.remove(v)
                    vals.add(-b if a in vals else -a)
        if any(-v in vals for v in vals): return -1
        if len(vals)<2:
            return next(iter(vals),1)
        key=tuple(sorted(vals))
        if len(key)>self.fanin:
            return self.product(*(self.product(*key[i:i+self.fanin]) for i in range(0,len(key),self.fanin)))
        if key not in self.cache:
            i=self.start+len(self.terms)
            self.terms[i]=key
            self.cache[key]=i
        return self.cache[key]

    def translate(self,mode):
        g=self.g
        table={1:1,**{i:i for i in [*g.inputs.values(),*g.state_bits.values()]}}
        def lit(x):
            return table[x] if x>=0 else -table[-x]
        if mode.startswith('cut'):
            # Use the native cover only as an alternate source of factored cubes.
            import copy
            gg=copy.copy(g)
            gg.inputs={**g.inputs,**g.state_bits}
            gg.outputs={**g.outputs,**{'$D.'+k:v for k,v in g.next_bits.items()}}
            mapped=synth.native(gg,{'max_fanin':8,'cells':{
                k:{'cost':v} for k,v in [('NOR',5),('OR',7),('UP3',3),('INV_UP3',3)]},
                'weights':{'stage':28}},int(mode[3]),mode.endswith('d'))
            table[0]=-1
            for i in TopologicalSorter({i:[abs(x) for x in args] for i,(args,inv) in mapped.cells.items()}).static_order():
                if i in table: continue
                args,inv=mapped.cells[i]
                y=self.product(*(-lit(a) for a in args))
                table[i]=y if inv else -y
            return ({k:lit(mapped.outputs[k]) for k in g.outputs},
                    {k:lit(mapped.outputs['$D.'+k]) for k in g.next_bits})
        cones=set()
        stack=[abs(v) for v in [*g.outputs.values(),*g.next_bits.values()]]
        refs=Counter(stack)
        while stack:
            i=stack.pop()
            if i in cones or i in table: continue
            cones.add(i)
            op,args=g.nodes[i]
            if op not in ('OR','XOR'):raise ValueError(f'unsupported gate {op}')
            stack.extend(map(abs,args));refs.update(map(abs,args))
        for i in sorted(cones):
            op,pins=g.nodes[i]
            if op=='OR':
                args=[]
                for a in pins:
                    v=-lit(a)
                    if mode!='binary' and v in self.terms and refs[abs(a)]==1 and len(args)+len(self.terms[v])<=self.fanin:
                        args.extend(self.terms[v])
                    else:args.append(v)
                table[i]=-self.product(*args)
            else:
                a,b=map(lit,pins)
                if mode=='parity':
                    table[i]=self.product(-self.product(a,b),-self.product(-a,-b))
                elif mode=='sop':
                    table[i]=-self.product(-self.product(-a,b),-self.product(a,-b))
                else:
                    # A four-NAND XOR using two shared terms. Keep the common
                    # negative edge here: it can also feed the carry cone.
                    c=-self.product(a,b)
                    def nand(x,y):
                        key=tuple(sorted((x,y)))
                        if key not in self.cache:
                            j=self.start+len(self.terms)
                            self.terms[j]=key;self.cache[key]=j
                        return -self.cache[key]
                    table[i]=nand(nand(a,c),nand(b,c))
        # Keep the literal correspondence on the short-lived mapper. Physical
        # cone queries must follow both phases and cannot infer it from IDs.
        self.table=table
        return {k:lit(v) for k,v in g.outputs.items()},{k:lit(v) for k,v in g.next_bits.items()}

    def bind(self,outs,ds):
        g=self.g
        c=Circuit(dict(g.inputs),dict(g.state_bits),g.clock)
        fixed={i:i for i in c.sources}
        def physical(v):
            if v in fixed:return fixed[v]
            if abs(v)==1:
                t=1 if v>0 else 0
                c.ties[t]=t
                fixed[v]=t
                return t
            if abs(v) in self.terms:
                args=tuple(physical(t) for t in self.terms[abs(v)])
                gate=Gate(args,v<0)
            elif v<0 and -v in fixed:
                gate=Gate((-v,),True)
            else:
                raise ValueError(f'missing driver {v}')
            t=self.start+len(c.gates)
            c.gates[t]=gate
            fixed[v]=t
            return t
        c.outputs={k:physical(v) for k,v in outs.items()}
        c.next={k:physical(v) for k,v in ds.items()}
        # Each flip-flop needs its own final egress, even when D pins coincide.
        if c.next:
            used=set(c.outputs.values())
            for k,v in c.next.items():
                if v in used:
                    t=self.start+len(c.gates)
                    c.gates[t]=Gate((v,))
                    c.next[k]=t
                used.add(v)
        self.fixed=fixed
        return c


def cover(g,mode='factor',fanin=6):
    if mode=='compact':
        from .compact_logic import cover as compact_cover
        return compact_cover(g,fanin)
    mapper=Products(g,fanin)
    return mapper.bind(*mapper.translate(mode))


@dataclass
class Plan:
    c:Circuit
    rows:list[dict[int,Gate|None]]
    level:dict[int,int]
    uses:dict[int,list[int]]
    banked:bool=False
    compact:bool=False
    # Only early D landings are listed. Registration is synchronous across
    # the whole chip regardless of the physical height of the landing.
    returns:dict[str,int]=field(default_factory=dict)
    input_pad:int=0

    @property
    def depth(self):return len(self.rows)-1

    def end(self,name):
        return self.returns.get(name,self.depth)


def plan(c,late=False,even=False):
    earliest={n:0 for n in c.sources}
    uses=defaultdict(list)
    for n,cell in c.gates.items():
        earliest[n]=1+max(earliest[v] for v in cell.args)
        for v in cell.args:uses[v].append(n)
    depth=max((earliest[v] for v in c.terminals),default=0)
    if c.next:
        depth=max(2,depth+depth%2)
    elif even and depth%2:
        depth+=1
    if late=='compact':
        from ..pnr.compact_schedule import schedule
        return schedule(c,earliest,uses,depth)
    levels=dict(earliest)
    if late in ('balanced','banked'):
        from ..pnr.schedule import spread
        levels=spread(c,earliest,uses,depth)
        if late=='banked':
            from ..pnr.banked import schedule
            if not c.next:
                raise ValueError('banked scheduling requires a register bank')
            depth=schedule(c,levels,earliest,uses,depth)
    elif late:
        for i in reversed(c.gates):
            latest=min((levels[v]-1 for v in uses[i]),default=depth)
            # Move toward consumers if this saves a relay or balances the cut.
            if late=='all' or sum(len(uses[a])==1 for a in c.gates[i].args)<=1:
                levels[i]=latest
    ends={v:depth for v in c.terminals}
    rows=[dict.fromkeys(c.sources)]+[{} for _ in range(depth)]
    for n,d in levels.items():
        end=max([levels[k]-1 for k in uses[n]]+[ends.get(n,d)])
        if d: rows[d][n]=c.gates[n]
        for t in range(d+1,end+1):
            rows[t][n]=Gate((n,))
    return Plan(c,rows,levels,uses,banked=late=='banked')

