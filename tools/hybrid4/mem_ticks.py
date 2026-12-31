"""Conservative event preflight. Predicted tick budgets never enter timing scores."""

from __future__ import annotations

from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import require
from .mem_extract import Extracted
from .mem_workload import CAPTURE, GROUP


def devices(e):
    initial=e.levels("0"*len(e.inputs),"0"*len(e.outputs),(0,)*e.depth)
    result={}
    for p,(op,deps,_,delay) in e.eq.items():
        kind={"lever":"source","constant":"source","max":"wire","lock":"repeater"}.get(op,op)
        split=op in ("compare","subtract","lock")
        result[p]=Device(kind,deps[:1] if split else deps,deps[1:] if split else (),
                         max(delay,1),initial[p])
    return result


class Monitor:
    pulse_nodes=frozenset()

    def __init__(self,e,period,rows):
        self.period=period
        self.last=[0]*len(rows)
        self.edges=[0]*len(rows)
        self.changes=[0]*len(rows)
        self.out=[0]*len(rows)
        self.rows=rows
        self.lamps={p:i for i,p in enumerate(e.outputs)}
        self.held=[0]*len(e.outputs)
        self.q={cell.junction:key for key,cell in e.cells.items()}
        self.storage=dict.fromkeys(self.q,0)
        self.cursor=0

    def finish(self,n):
        for i in range(self.cursor,n):
            f=self.rows[i]
            require("".join(map(str,self.held))==f.held, f"wrong captured value after phase {i}")
            bad=[(p,r,j) for p,(r,j) in self.q.items()
                 if self.storage[p]!=(f.words[r]>>(4*j)&15)]
            require(not bad, f"unstable words after phase {i}: {bad[:3]}")
        self.cursor=n

    def changed_at(self,network,point,value):
        n,delta=divmod(network.now-1,self.period)
        self.finish(n)
        self.last[n]=max(self.last[n],delta)
        self.changes[n]+=1
        if point in self.q:
            self.storage[point]=value
        if point in self.lamps:
            i=self.lamps[point]
            bit=int(bool(value))
            require(n%GROUP==CAPTURE and bit==int(self.rows[n].held[i])
                    and self.held[i]!=bit,f"glitch at {n} on lamp {i}")
            self.held[i]=bit
            self.edges[n]+=1
            self.out[n]=max(self.out[n],delta-(0 if bit else 4))


def estimate(board,rows,*,warmup=0,sentinel=0):
    start=warmup*GROUP
    stop=len(rows)-sentinel*GROUP
    require(0<=start<stop<=len(rows) and len(rows)%GROUP==0, "bad preflight range")
    e=Extracted(board)
    period=2*e.delay+144
    monitor=Monitor(e,period,rows)
    prev="0"*len(e.inputs)
    drives=[]
    for i,f in enumerate(rows):
        drives.extend((1+i*period,p,int(bit)*15) for p,bit,old in
                      zip(e.inputs,f.drive,prev,strict=True) if old!=bit)
        prev=f.drive
    result=Network(devices(e),monitor=monitor,event_limit=10_000_000).run(
        drives,period*len(rows))
    require(not result["pending"] and not result["warning_counts"]
            and max(monitor.last)+14<period, f"unsettled preflight {result['warning_counts']}")
    monitor.finish(len(rows))
    active=[max(16,v+14)+1 for v in monitor.last]
    delays=[sum(active[i-CAPTURE:i])+monitor.out[i] for i in range(start,stop)
            if monitor.out[i]]
    cycles=(stop-start)//GROUP
    active=active[start:stop]
    return dict(status="PASS",cycles=cycles,delay_rt=e.delay,capture_rt=e.capture_rt,
                max_from_setup_rt=max(delays)/2,mean_ticks=sum(active)/cycles,
                mean_phase_ticks=[sum(active[i::GROUP])/cycles for i in range(GROUP)],
                modeled_changes=sum(monitor.changes[start:stop]),extra_output_edges=0,
                events=sum(monitor.edges[start:stop]))
