"""Alternating-axis interval placement, in grid units (one track = two blocks).

A signal owns one column (or row), *only between its taps*. Consecutive
layers use orthogonal axes. With one axis held fixed, placement on the other
is a precedence-constrained interval coloring problem. Never reserve a full
crossbar for a sparse design.
"""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass
from statistics import median_low
import re,math
from .fabric import Plan

Key=tuple[int,int]


@dataclass(frozen=True,slots=True)
class Span:
    lo:int
    hi:int
    collect:int
    launch:int

    @property
    def step(self):
        return self.launch-self.collect


def bit_order(n):
    m=re.search(r'\[(\d+)\]$',n)
    return int(m[1]) if m else -1


def initial(plan,order):
    rows=plan.rows;c=plan.c
    coord={}
    state={v:2*i for i,v in enumerate(c.state.values())}
    if state:
        # Put the data switches in the gaps between Q rails.
        slots=[i for i in range(len(rows[0])*2+2) if i not in state.values()]
    else:
        slots=list(range(len(rows[0])))
    named=list(c.inputs.items())
    if order!='ports':
        named.sort(key=lambda p:bit_order(p[0]))
    state.update(zip([v for n,v in named]+list(c.ties),slots))
    coord.update({(0,v):t for v,t in state.items()})
    fixed={(0,v):t for v,t in state.items()}
    for d,row in enumerate(rows[1:],1):
        if d==plan.depth and c.next:
            for i,v in enumerate(c.next.values()):
                fixed[d,v]=2*i
        # Alternate source and load barycenters. An interval's location
        # two layers back is a direct measure of its eventual return cost.
        ranks={}
        for v,g in row.items():
            pred=[coord[d-1,u] for u in g.args]
            ranks[v]=sum(pred)/len(pred)
        reserved={fixed[d,v] for v in row if (d,v) in fixed}
        span=max(len(row),max(reserved,default=-1)+1)
        slots=iter(j for j in range(span) if j not in reserved)
        for v in sorted(row,key=lambda i:(ranks[i],i)):
            coord[d,v]=fixed[d,v] if (d,v) in fixed else next(slots)
    return coord,fixed


class Placement:
    def __init__(self,plan:Plan,order='median',sweeps=3,compact=True):
        self.plan=plan
        self.coord,self.fixed=initial(plan,order)
        self.keys=[(d,n) for d,row in enumerate(plan.rows) for n in row]
        self.sources={k:tuple((k[0]-1,u) for u in g.args) if g else ()
                      for k in self.keys for g in (plan.rows[k[0]][k[1]],)}
        self.sinks=defaultdict(list)
        for k in self.keys:
            for v in self.sources[k]:
                self.sinks[v].append(k)
        self.turn={}
        self.canonical=plan.c.next
        self.left={}
        # Off-grid launch locations are reserved by a one-unit pad.
        for k in self.keys:
            d,i=k
            if not d: self.left[k]=0
            if d==plan.depth and i in plan.c.next.values():
                self.left[k]=0
        for sweep in range(sweeps):
            self.reorder(sweep)
        self.spans={k:self.span(k) for k in self.keys}
        if compact:
            self.pack()
        self.validate()

    def neighbors(self,k):
        return (*self.sources[k],*self.sinks[k])

    def reorder(self,sweep):
        # The coordinate that a neighbor wants for this net is measured on
        # this same axis: consider its *other* contacts, not its lane ID.
        coord=self.coord
        stages=range(1,self.plan.depth+1)
        if sweep%2:stages=reversed(stages)
        for d in stages:
            row=self.plan.rows[d]
            ranks={}
            for n in row:
                k=(d,n)
                if k in self.fixed:continue
                targets=[]
                for nb in self.neighbors(k):
                    points=[coord[x] for x in self.neighbors(nb) if x!=k]
                    if nb in self.left:points.append(0)
                    if points:targets.append(sum(points)/len(points))
                ranks[k]=(sum(targets)+coord[k]*.35)/(len(targets)+.35)
            slots=sorted(coord[k] for k in ranks)
            for k,t in zip(sorted(ranks,key=lambda k:(ranks[k],coord[k],k)),slots):
                coord[k]=t

    def span(self,k):
        coord=self.coord
        d,n=k
        ins=[coord[v] for v in self.sources[k]]
        outs=[coord[v] for v in self.sinks[k]]
        if k in self.left:outs.append(self.left[k])
        if not d:
            return Span(0,max(outs,default=0),0,0)
        cell=self.plan.rows[d][n]
        low,high=min(ins),max(ins)
        if cell.inv:
            # A pair of side torches folds outward before it can turn back.
            def score(sign):
                origin=(low if sign<0 else high)+sign
                if origin<0:return math.inf
                return (max([origin,*outs])-min([origin,*outs])+
                    .2*max([abs(t-origin) for t in outs]+[0])+.02*origin)
            sign=-1 if score(-1)<score(1) else 1
            if k in self.turn:sign=self.turn[k]
            c=high if sign>0 else low
            s=c+sign
        else:
            c=s=min(high,max(low,median_low(outs or ins)))
        return Span(min([low,s,*outs]),max([high,s,*outs]),c,s)

    def pack(self):
        # A sweep computes fixed conflict orders for one dimension. Endpoints
        # in another channel are also ordered so that an existing shared track
        # cannot short when one of its contacts moves.
        for axis in [1,0,1,0]:
            self.squeeze(axis)

    def squeeze(self,axis):
        coord=self.coord; constraints=defaultdict(dict)
        def edge(a,b,gap):
            if a is None or b is None:return
            if not coord[b]>=coord[a]+gap or a==b:
                raise ValueError(f'bad compaction constraint {a} {b} {gap}')
            constraints[b][a]=max(gap,constraints[b].get(a,0))
        for d,row in enumerate(self.plan.rows):
            if d%2==axis:
                # Conflict edges via an interval skyline. At each position
                # only the most recent predecessor matters by transitivity.
                skyline={}
                for i in sorted(row,key=lambda n:coord[d,n]):
                    k=d,i
                    s=self.spans[k]
                    pred={skyline[j] for j in range(s.lo,s.hi+1) if j in skyline}
                    for v in pred:edge(v,k,1)
                    for j in range(s.lo,s.hi+1):skyline[j]=k
            else:
                lanes=defaultdict(list)
                for i in row:lanes[coord[d,i]].append((d,i))
                for occupants in lanes.values():
                    occupants.sort(key=lambda k:self.spans[k].lo)
                    if len(occupants)<2:continue
                    for a,b in zip(occupants,occupants[1:]):
                        for ka in self.neighbors(a):
                            for kb in self.neighbors(b):
                                # An outward dogleg needs one extra slot.
                                pa=int(self.spans[a].step>0 and ka in self.sources[a])
                                pb=int(self.spans[b].step<0 and kb in self.sources[b])
                                edge(ka,kb,1+pa+pb)
        for k in self.keys:
            if k[0]%2!=axis:
                self.turn[k]=self.spans[k].step
        ordered=sorted((k for k in self.keys if k[0]%2==axis),key=lambda k:(coord[k],k))
        lower=defaultdict(int)
        for v,s in self.turn.items():
            if s<0:
                for u in self.sources[v]:lower[u]=1
        for k in ordered:
            if k in self.fixed:continue
            coord[k]=max([lower[k]]+[coord[q]+g for q,g in constraints[k].items()])
        self.spans={k:self.span(k) for k in self.keys}

    def validate(self):
        occupied={}
        for k,s in self.spans.items():
            d,n=k
            if s.lo<0:raise ValueError('negative rail')
            for t in range(s.lo,s.hi+1):
                p=(d,self.coord[k],t)
                if p in occupied:
                    raise ValueError(f'overlap {p}: {k} {occupied[p]}')
                occupied[p]=k

    def estimate(self):
        ext=[0,0]
        for k,s in self.spans.items():
            ax=k[0]%2
            ext[ax]=max(ext[ax],s.hi)
            ext[1-ax]=max(ext[1-ax],self.coord[k])
        return [n*2+1 for n in ext],sum(s.hi-s.lo+1 for s in self.spans.values())
