"""Packing of the control logic between memory tiers.

Boundary pins must retain their horizontal coordinate across the face of a
black box. Bypass nets ascend *north* of it and may use gaps in the union
of the entry and exit tracks. Choose the offset and monotonically ordered
assignment together, minimizing distance and peak interval congestion.
"""
from __future__ import annotations
from statistics import median_low


def pitch_width(group, carries):
    span=sum(t.master.size[0]+3 for t in group)
    busy=sum(len({q[0] for q in [*t.master.inputs.values(),*t.master.outputs.values()]}) for t in group)
    return max(span,2*(busy+len(carries)))


def assign(entries,slots):
    """Optimal ordered L1 matching to a subset of the available columns."""
    if not entries:return 0,{}
    if len(entries)>len(slots):raise ValueError('too few escape columns')
    from math import inf
    # Each assignment is confined to a band of width (#free + 1).
    gaps=len(slots)-len(entries)
    parents=[]
    previous=[0]*(gaps+1)
    for i,(target,_) in enumerate(entries):
        path=[];cost=[]
        best=inf;j=0
        for offset in range(gaps+1):
            if previous[offset]<best:best=previous[offset];j=offset
            path.append(j)
            cost.append(best+abs(target-slots[i+offset]))
        parents.append(path);previous=cost
    pos=min(range(gaps+1),key=previous.__getitem__)
    cost=previous[pos]
    where={}
    for i in reversed(range(len(entries))):
        where[entries[i][1]]=slots[i+pos]
        pos=parents[i][pos]
    return cost,where


def choose(group,carries,width,inputs,position,mirror,*,pinned=None):
    """Minimize the channel's peak density before optimizing wire length."""
    body=sum(t.master.size[0]+3 for t in group)
    entry=sorted((median_low(position(v)),v) for v in carries)
    taps=[position(v) for v in inputs]
    fixed=[]
    obstacles=set()
    start=0
    for j,tile in enumerate(group):
        tile.at=start
        tile.flip=mirror=='mirror' or (mirror=='pair' and j%2==1)
        fixed.extend(tile.x(p[0]) for p in tile.master.inputs.values())
        obstacles.update(tile.x(p[0]) for p in [*tile.master.inputs.values(),*tile.master.outputs.values()])
        start+=tile.master.size[0]+3
    best=None
    n=(width-body)//2
    # Large arrays sample offsets uniformly and near the median fan-in.
    offsets=range(n+1) if n<=36 else sorted({round(n*i/36) for i in range(37)})
    if pinned is not None:
        if pinned%2 or not 0<=pinned<=width-body:raise ValueError('invalid fixed column')
        offsets=(pinned//2,)
    for k in offsets:
        offset=2*k
        slots=[x for x in range(0,width,2) if x-offset not in obstacles]
        _,cols=assign(entry,slots)
        delta=[0]*(width//2+2)
        cost=0
        def add(x,points):
            nonlocal cost
            a,b=min(x,min(points)),max(x,max(points))
            delta[a//2]+=1;delta[b//2+1]-=1
            cost+=b-a
        for x,points in zip(fixed,taps,strict=True):add(x+offset,points)
        for v,x in cols.items():add(x,position(v))
        total=peak=0
        for d in delta:total+=d;peak=max(peak,total)
        key=(cost+peak*(len(entry)+len(inputs)),peak,abs(2*k-n),k)
        if best is None or key<best[0]:best=key,offset,cols
    if not best:raise ValueError('macro group exceeds the tier')
    return best[1:]


def tracks(tasks,ranges,cur,terminal,cap):
    """Left-edge interval coloring followed by track permutation.

    Each x is a unique output column. Two independent successive rows use
    a pitch of two, even with a dogleg inverter. The extra wall torch faces
    along Z and cannot point into an X driver. Its endpoint is on the next
    Y plane. A terminal bank keeps *both* torches north of the memory body.
    """
    last=[];groups=[]
    for lo,hi,i,taps in sorted(ranges):
        free=[j for j,end in enumerate(last) if end+2<=lo]
        if not free:
            k=len(last);last.append(hi);groups.append([])
        else:
            k=max(free,key=lambda j:last[j]);last[k]=hi
        groups[k].append(i)
    limit=(-4 if any(g.inv for _,g,_ in tasks) else -2) if terminal else cap-4
    def source_z(arr):
        z=[cur[p][2] for i in arr for p in tasks[i][1].args if cur[p][2] is not None]
        return median_low(z) if z else 0
    groups.sort(key=source_z,reverse=True)
    # Translate the interval graph to share Z extents with the tier below.
    # Select the median shift to minimize total vertical-channel length.
    target=[source_z(group)+2*i for i,group in enumerate(groups)]
    bias=min(limit,max(0,median_low(target)//2*2, min(limit,2*(len(groups)-1)-6)))
    return {i:bias-2*k for k,row in enumerate(groups) for i in row}
