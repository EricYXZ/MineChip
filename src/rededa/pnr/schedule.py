"""Mobility-constrained level assignment.

For a retiming candidate we update only changed birth/death events and
tap counts. No clock boundary is crossed, so the Boolean graph is unchanged.
"""
from collections import Counter
import random


def spread(c,earliest,uses,depth,seed=11,effort=6):
    rng=random.Random(seed)
    end=set(c.terminals)
    times=earliest.copy()
    # Start with gates on the critical paths in place. Bring very late
    # independent cones back toward the slots with spare collector capacity.
    latest={}
    for i in reversed(c.gates):
        latest[i]=min((latest[v]-1 for v in uses[i]),default=depth)
        if len(c.gates[i].args)==1 and c.gates[i].inv:continue
        if all(len(uses[a])>1 for a in c.gates[i].args):
            times[i]=min((times[v]-1 for v in uses[i]),default=depth)
    hist={i:Counter(times[j] for j in uses[i]) for i in times}
    live=[0]*(depth+1);logic=[0]*(depth+1);fanin=[0]*(depth+1);fanout=[0]*(depth+1)
    def last(i):
        return depth if i in end else max(times[i],max(hist[i],default=0)-1)
    for i in times:
        for d in range(times[i],last(i)+1):live[d]+=1
        for d,n in hist[i].items():fanout[d]+=n*n
        if i in c.gates:
            d=times[i];logic[d]+=1;fanin[d]+=len(c.gates[i].args)**1.3
    def penalty(d):
        # Heavy fanout distorts every destination projection, and a broad
        # fanin needs collector space distinct from live vertical rails.
        return (live[d]+1.35*logic[d]+fanin[d]*.85)**2+fanout[d]*95
    order=[i for i in c.gates if latest[i]>earliest[i]]
    for sweep in range(effort):
        if sweep%3==2:rng.shuffle(order)
        else:order.sort(reverse=bool(sweep%3==0))
        for i in order:
            args=c.gates[i].args
            lo=max(times[a] for a in args)+1
            hi=min((times[v]-1 for v in uses[i]),default=depth)
            old=times[i]
            if hi<=lo:continue
            wt=len(args)**1.3
            oldends={v:last(v) for v in args}
            for u in args:
                hist[u][old]-=1
                fanout[old]-=2*hist[u][old]+1
                if not hist[u][old]:del hist[u][old]
            for d in range(old,hi+1):live[d]-=1
            logic[old]-=1;fanin[old]-=wt
            for u in args:
                for d in range(last(u)+1,oldends[u]+1):live[d]-=1
            best=float('inf');choice=old
            floors=[last(u) for u in args]
            for t in range(lo,hi+1):
                delta=0
                for d in range(lo-1,hi+1):
                    a=live[d]+1.35*logic[d]+fanin[d]*.85
                    dv=int(d>=t)
                    if d<t:dv+=sum(f<d for f in floors)
                    if d==t:dv+=1.35+.85*wt
                    delta+=dv*(2*a+dv)
                delta+=95*sum(2*hist[u][t]+1 for u in args)
                if delta<best-1e-6 or (abs(delta-best)<1e-6 and t==old):
                    best=delta;choice=t
            t=choice
            times[i]=t
            for d in range(t,hi+1):live[d]+=1
            logic[t]+=1;fanin[t]+=wt
            for u,f in zip(args,floors):
                fanout[t]+=2*hist[u][t]+1
                hist[u][t]+=1
                for d in range(f+1,last(u)+1):live[d]+=1
    for n,gate in c.gates.items():
        if any(times[v]>=times[n] for v in gate.args):raise ValueError('illegal gate rank')
    return times
