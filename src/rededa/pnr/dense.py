"""Multi-scale legalization for large folded register banks.

Use a bounded sequence of negotiation and local SAT repairs on each die
outline. A smaller outline is never published on the strength of a score:
it must pass exact channel validation. No absolute board coordinates are
preselected. Each move is replayable from the original placed graph.
"""
from __future__ import annotations
from copy import deepcopy
from .. import negotiated,refine,sat_route


def solve(initial,opt,passes):
    """Preserve a legal solution across a failed expansion or compaction."""
    records=[]
    def record(q,operation):
        records.append(dict(grid=q.grid,incidences=q.collisions,length=q.length,operation=operation))
    def legal(q):
        q.validate()
        q.collisions=0
        q.length=sum(s.hi-s.lo+1 for s in q.spans.values())
        return q
    def repair(q):
        if q.collisions==0:return legal(q)
        if q.collisions>28 or opt.repair not in ('auto','sat'):return None
        for window,radius in (((5,1),max(2,opt.radius)),((10,2),max(3,opt.radius))):
            clone=deepcopy(q)
            try:
                sat_route.legalize(clone,radius,window=window,budget_s=5,solver='native')
                legal(clone)
            except (ImportError,TimeoutError,negotiated.Congested,ValueError):
                continue
            record(clone,'sat-window')
            return clone
        return None
    high=opt.effort=='high'
    rounds=max(800 if high else 550,min(2500,2*opt.iters))
    budget=4 if high else 2
    def routed(q,target,seq,tries):
        seed=opt.seed
        cur=deepcopy(q)
        best=None
        for k in range(tries):
            j=k+seq
            move=refine.Pass(*target,(seed+37*j)&0x7fffffff,rounds,(2,0,2,1)[j%4],
                (1,4,2)[j%3],j%3,18,17,(6,9,11)[j%3],(14,9,8)[j%3],11)
            try:
                refine.compact(cur,refine.ROOT/'build/bin',(move,),allow_congested=True)
            except (negotiated.Congested,ValueError):
                break
            cur.escape=move.escape
            record(cur,'refine' if target==q.grid else 'shrink')
            if best is None or (cur.collisions,cur.length)<(best.collisions,best.length):
                best=deepcopy(cur)
            if cur.collisions==0:return legal(cur)
            if cur.collisions<=8 or k==tries-1:
                fixed=repair(cur)
                if fixed:return fixed
            if cur.collisions>max(180,len(cur.keys)//12) and k>0:break
        return best

    p=initial
    record(p,'seed')
    if p.collisions:
        p=routed(initial,p.grid,0,budget) or initial
        if p.collisions>initial.collisions:p=initial
    if p.collisions:
        # Leave the residual conflicts for the global legalizer. Never let
        # a failed local search masquerade as a placed checkpoint.
        p.history=records
        return p
    incumbent=legal(p)
    nrows=len({z for _,z in p.sites.values()})
    min_x=max(2,p.columns*4)
    min_z=max(2,2*nrows,2*len(p.plan.c.inputs) if p.front else 0)
    if not p.sites:min_z=2
    alternate=False
    for j in range(passes):
        x,z=incumbent.grid
        dx=1 if alternate else max(1,round(x/27))
        dz=1 if alternate else max(1,round(z/27))
        target=max(min_x,x-dx),max(min_z,z-dz)
        if target==incumbent.grid:break
        q=routed(incumbent,target,2+2*j,budget if high or j==0 else 1)
        if q is not None and not q.collisions:
            incumbent=legal(q);alternate=False
        elif alternate or dx==dz==1:break
        else:alternate=True
    incumbent.history=records
    return incumbent
