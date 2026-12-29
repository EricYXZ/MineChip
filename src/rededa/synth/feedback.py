"""Two-phase read-modify-write return paths for hard memories.

A capture repeater samples a stable combinational write expression. Its Q
(and only its Q) can actuate a descending observer shaft. A much later
edge commits all functional registers and SRAM banks. These temporary
samples are eliminated only after checking the clock cones, every data
arrival, and that no temporary has a path to a lamp or another sample.
"""
from __future__ import annotations
from graphlib import TopologicalSorter, CycleError
from functools import lru_cache
from collections import Counter
from math import ceil
from ..clocktree import ring
from ..lvs import expect,RuleError


def _order(hard, nets):
    """Choose a legal bank order with few distinct sampled signals.

    'hard[i]' holds prerequisites for read addresses. A pair (P, C)
    specifies all source and destination macros of a *single* write net,
    as bit masks. A return channel is charged at its earliest consumer
    if the producing banks are not ready. A later consumer can share the
    same sampler. The order ideal is sufficient DP state for this cost.
    """
    n=len(hard)
    end=(1<<n)-1
    bundles=Counter(nets)
    fan=[[(p,c,weight) for (p,c),weight in bundles.items() if c&(1<<i)] for i in range(n)]
    def choices(done):
        for i, prereq in enumerate(hard):
            if done&(1<<i) or prereq&~done:continue
            needs=0
            for parents, loads, weight in fan[i]:
                if parents&~done and not loads&done:needs+=weight
            yield needs,i
    @lru_cache(maxsize=None)
    def solve(done):
        if done==end:return 0,()
        best=None
        for needs,i in choices(done):
            cost,order=solve(done|(1<<i))
            pair=needs+cost,(i,*order)
            if best is None or pair<best:best=pair
        if best is None:raise ValueError("asynchronous address feedback is not a clocked path")
        return best
    if n<=15:
        try:return solve(0)[1]
        finally:solve.cache_clear()
    # Same legality and cost, bounded work instead of exponential search.
    order=[];done=0
    while done!=end:
        ready=min(choices(done),default=None)
        if ready is None:raise ValueError("asynchronous address feedback is not a clocked path")
        _,i=ready
        done|=1<<i
        order.append(i)
    return tuple(order)


def _returns(design,c,parent):
    names={m.path:i for i,m in enumerate(design.instances)}
    hard=[0]*len(names)
    loads=Counter()
    sources={}
    pins=[]
    for m in design.instances:
        i=names[m.path]
        reads=set(m.addr)
        for p in m.inputs.values():
            v=c.outputs[p]
            if not parent[v]:continue
            drivers=sum(1<<names[r] for r in parent[v])
            if p in reads or m.kind=="rom":
                hard[i]|=drivers
            else:
                sources[v]=drivers
                loads[v]|=1<<i
                pins.append((i,p,v))
    order=_order(hard,[(sources[v],loads[v]) for v in loads])
    before={};done=0
    for i in order:
        before[i]=done
        done|=1<<i
    return {p for i,p,v in pins if sources[v]&~before[i]}


def cut(design,c,*,minimize=True):
    """Only break write dependencies inside the strongly coupled portion.
    Address feedback is always an error. Acyclic chips use no sample bank."""
    if not design.clock:return {}
    parent={v:set() for v in c.sources}
    for m in design.instances:
        for p in m.outputs.values():parent[c.inputs[p]]={m.path}
    for v,g in c.gates.items():parent[v]=set().union(*(parent[p] for p in g.args))
    relations={}
    for m in design.instances:
        relations[m.path]=set().union(*(parent[c.outputs[p]] for p in m.inputs.values()))
    try:
        TopologicalSorter(relations).prepare()
        return {}
    except CycleError:pass
    # A read-address edge may force one SRAM in front of another. Keep
    # all forward writes in the same order on ordinary level-coded paths.
    selected=_returns(design,c,parent) if minimize else None
    reachable={}
    for instance in relations:
        bag=set();stack=[instance]
        while stack:
            j=stack.pop()
            if j in bag:continue
            bag.add(j);stack.extend(relations[j]-bag)
        reachable[instance]=bag
    mark=1+max([1,*c.sources,*c.gates])
    rows={};seen={};mapping={}
    for m in design.instances:
        if m.kind=="rom":continue
        for k,p in m.inputs.items():
            if p in m.addr:continue
            old=c.outputs[p]
            if selected is not None and p not in selected:continue
            if not any(m.path in reachable[r] for r in parent[old]):continue
            if old not in seen:
                index=len(seen)
                leaf=f"$sample{index}"
                q,d="$q."+leaf,"$d."+leaf
                c.inputs[q]=mark+index
                c.outputs[d]=old
                seen[old]=c.inputs[q]
                rows[leaf]=q,d
            mapping[p]=seen[old]
    if not rows:raise ValueError("asynchronous address feedback is not a clocked path")
    c.outputs.update(mapping)
    return rows


def fork(p,low):
    """Two positive forks at identical height. The late fork uses a folded
    repeater delay beneath the entire array and below all observer receivers."""
    early=p.input_stubs[p.clock]
    late=p.input_stubs["$commit"]
    ax,bx=early[0],late[0]
    cross=abs(bx-ax)-1
    length=max(2,1+ceil((ceil(p.commit_delay/4)-cross)/2))
    # A shallow fork under the logic shares the same empty return plane
    # provided both legs turn before the first observer receiver.
    lift=4 if low-6+length<=p.return_z-4 else 12
    start=ax,p.base-lift,low-6
    target=bx,p.base-lift,low-6
    p.tag=p.clock;p.role="clock"
    if p.half:
        origin=ax,p.base-lift-4,low-6
        ring(p,*origin,None,p.half,north=True,max_span=max(6,p.gx-ax-1))
        p.up(origin,4,'clock')
    else:
        p.solid(start,'clock')
        p.input_stubs[p.clock]=start
    p.route(p.up(start,lift,'clock'),early,'clock')
    p.tag="CLK.COMMIT"
    p.solid(target,'clock')
    p.route(p.up(target,lift,'clock'),late,'clock')
    # One fixed length transverse connection and two identical legs.
    a=(ax,start[1],start[2]+length)
    b=(bx,target[1],target[2]+length)
    p.solid(a,'clock');p.solid(b,'clock')
    points=(start,a,b,target)
    extra=max(0,p.commit_delay-(cross+2*(length-1)))
    for u,v in zip(points,points[1:]):
        n=abs(u[0]-v[0])+abs(u[2]-v[2])
        if n<2:raise ValueError("need two tracks between clock risers")
        dx,dz=(v[0]-u[0])//n,(v[2]-u[2])//n
        for i in range(1,n):
            plus=min(3,extra)
            p.diode((u[0]+i*dx,u[1],u[2]+i*dz),(dx,dz),"support_clock",delay=1+plus)
            extra-=plus
    if extra:raise ValueError("delay fork has insufficient programmable repeaters")
    p.path(*points)
    return low-7


def check(e,states,samples,order,origins,arms,pulses,rel):
    """Derive the conditions for substituting D for each captured value.
    All times come from measured geometry in the extractor, not from
    user-supplied timing or net labels. Values are binary settled levels.
    """
    deps=e.inputs_by_device
    source={origins[r['lock']] for r in samples.values()}
    expect(len(source)==1,"CAP.CLOCK",None,"one sample pulse required")
    point=next(iter(source))
    expect(all(origins[r["lock"]]!=point for r in states.values()),"CAP.COMMIT",point,"sample and commit share a one-shot")
    for name,r in samples.items():
        q=r["q"];p=r["lock"]
        expect(e.kind(q)=="repeater" and q in e.locks,"CAP.CELL",q,name)
        while p!=point:
            expect(len(deps[p])==1 and p in rel,"CAP.ENABLE",p,"sampling must be unconditional")
            p=deps[p][0]
        expect(e.kind(r["lock"])=="repeater","CAP.LOCK",r["lock"],"invalid sampler lock")
    first=min(r["open_rt"] for r in states.values())
    last=max(r["close_rt"] for r in samples.values())
    # Treat each temporary state as an independent value until all such paths
    # have been proven to terminate strictly inside the commit aperture.
    qlist={r['q']:r for r in samples.values()}
    latest={}
    use=set()
    children={p:set() for p in order}
    for p in order:
        for v in deps[p]:children[v].add(p)
        times=[latest[v] for v in deps[p] if v in latest]
        if p in qlist:latest[p]=qlist[p]["open_rt"]+e.delay[p]
        elif times:latest[p]=max(times)+e.delay.get(p,0)
    for name,r in samples.items():
        expect(r["d"] not in latest and r["lock"] not in latest,
               "CAP.CYCLE",r['q'],"temporary depends on a previous sample")
    expect(not any(o in latest for o in e.outputs.values()),"CAP.VISIBLE",None,"temporary leaks to a read port")
    targets=set()
    margins=[(first-last,point)]
    for r in states.values():
        for pin in (r["d"],r["lock"]):
            if pin in latest:
                targets.add(pin)
                margins.append((r["open_rt"]-latest[pin],pin))
    expect(targets,"CAP.UNUSED",point,"sample has no functional sink")
    stack=list(targets)
    while stack:
        p=stack.pop()
        if p in use:continue
        use.add(p);stack.extend(deps[p])
    expect(set(qlist)<=use,"CAP.OPEN",None,"undriven return path or unused sampled bit")
    for p in latest:
        expect(children[p] or p in targets,"CAP.DANGLING",p,"sampled data has an unrecognized sink")
    margin,where=min(margins)
    expect(margin>=6,"RAM.PRELOAD",where,f"commit margin {margin} RT, need at least 6 RT")
    # This substitution is sound because every sampler opens and closes
    # unconditionally after setup and before a functional register may change.
    for r in samples.values():deps[r["q"]]=(r["d"],)
    try:expanded=tuple(TopologicalSorter(deps).static_order())
    except CycleError as exc:raise RuleError("CAP.LOOP",exc.args[1][0],"invalid temporary substitution") from exc
    return expanded,dict(capture_bits=len(samples),sample_source=point,
             last_sample_close_rt=last,first_commit_rt=first,min_commit_setup_rt=margin,
             commit_skew_rt=max(rel[p] for p in pulses if p!=point)-min(rel[p] for p in pulses if p!=point))
