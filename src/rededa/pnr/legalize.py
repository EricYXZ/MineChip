"""Repair residual track collisions by generating sparse ordering constraints.

The negotiated grid is a relative floorplan, not a legal placement. Each
pass adds only missing difference constraints. Existing disjoint intervals
can still share a row. A transposed layer moves on its orthogonal axis.
"""
from __future__ import annotations
from collections import defaultdict,deque,Counter
from ..synth.packing import Span

class Unsatisfiable(ValueError):
    pass


def conflicts(p):
    occupancy={}
    pairs=set()
    for k,s in p.spans.items():
        if s.hi<0:continue
        d=k[0];lane=p.coord[k]
        for sub,nbs in enumerate((p.sources[k],p.sinks[k])):
            if not d and not sub:continue
            if (path:=getattr(p,'jogs',{}).get((k,sub))):
                from .local_jog import cells
                for i,j in cells(p,k,sub,path):
                    site=(d,sub,j,i)
                    if site in occupancy:pairs.add((occupancy[site],k,sub))
                    occupancy[site]=k
                continue
            axis=[s.launch]+[p.coord[t] for t in nbs]
            if sub and k in p.left:axis.append(p.left[k])
            for i in range(min(axis),max(axis)+1):
                site=(d,sub,lane,i)
                if site in occupancy:pairs.add((occupancy[site],k,sub))
                occupancy[site]=k
    return sorted(pairs)


def repair(p, *, max_steps=220, debug=0, squeeze=0):
    if getattr(p.plan, 'compact', False):
        # Expansion on a tiered bank must keep intermediate D terminals,
        # phase splitter pitch and panel switches in the same coordinate
        # system. The two-plane expander handles these anchors together.
        if conflicts(p):
            from .track_split import split
            expanded=split(p,ordered=True)
            for key in ('grid','coord','fixed','left','sites','spans','length',
                        'split_count','split_rounds'):
                setattr(p,key,getattr(expanded,key))
        p.validate()
        p.collisions=0
        return p
    # Project landing buffers into their register's private escape bay.
    # Otherwise a crossed local connection would impose an ordering cycle
    # between a fixed bank and the next unconstrained routing layer.
    if p.sites:
        blocked={v for a,b,_ in conflicts(p) if a in p.left and b in p.left for v in (a,b)}
        for k,x in p.left.items():
            if k not in blocked:continue
            sites=p.sources[k] if k[0] else p.sinks[k]
            if len(sites)!=1:raise Unsatisfiable('bank requires dedicated escape buffers')
            p.coord[sites[0]]=x
        p.spans={k:p.span(k) for k in p.keys}
    orig=p.coord.copy(); spans=p.spans.copy(); oldsites=p.sites.copy()
    oldleft=p.left.copy()
    dmax=p.plan.depth
    depends=defaultdict(dict)
    variables={k:(k,0) for k in p.keys}
    fixed={}
    init=p.coord.copy()
    for name,(x,z) in oldsites.items():
        z0=('row',z//2)
        x0=('col',x//2)
        a=(0,p.plan.c.state[name]);b=(dmax,p.plan.c.next[name])
        variables[a]=variables[b]=z0,0
        fixed[a]=(x0,2);fixed[b]=(x0,0)
        init[x0]=x//2;init[z0]=z//2
    for k in list(fixed):
        if k[0] not in (0,dmax):raise ValueError('bad terminal')
    def edge(a,b,gap):
        if a==b:
            if gap>0:raise Unsatisfiable('cannot separate fixed contacts')
            return False
        if depends[a].get(b,-10000)>=gap:return False
        depends[a][b]=gap;return True
    for role,distance in [('row',2),('col',4)]:
        pins=sorted(x for x in init if x[0]==role)
        for a,b in zip(pins,pins[1:]):edge(a,b,distance)
    for k,d in p.turn.items():
        if d<0:
            for t in p.sources[k]:
                v,_=variables[t];init[v]=max(init[v],1)

    def bounds(k,part,coords,left,s):
        a=[coords[v] for v in (p.sinks[k] if part else p.sources[k])]+[s.launch]
        if part and k in left:a.append(left[k])
        return min(a),max(a)

    def contacts(k,part):
        a=[variables[v] for v in (p.sinks[k] if part else p.sources[k])]
        if part and k in fixed:a.append(fixed[k])
        s=p.spans[k]
        if k[0]:
            pin=min(p.sources[k],key=lambda n:abs(p.coord[n]-s.collect))
            item,w=variables[pin]
            if s.step or p.coord[pin]==s.launch:
                a.append((item,w+s.step))
            else:
                # Active output endpoint inside the input span.
                a.extend(v for v in [variables[t] for t in p.sinks[k]] if pos[v[0]]+v[1]==s.launch)
        return list(dict.fromkeys(a))

    def separate(a,b,part):
        aa,bb=contacts(a,part),contacts(b,part)
        changed=False
        for u,off in aa:
            for v,off2 in bb:
                if pos[u]+off>=pos[v]+off2:
                    changed|=edge(u,v,off-off2+1)
        return changed

    def unfold():
        # Integer longest paths. Coordinates remain free to move independently
        # inside one original slot, including under pin-row stretching.
        queue=deque(depends)
        live=set(queue)
        count=Counter()
        while queue:
            v=queue.popleft();live.discard(v)
            for w,gap in depends[v].items():
                if pos[v]+gap<=pos[w]:continue
                pos[w]=pos[v]+gap
                if w not in live:
                    live.add(w);queue.append(w)
                    count[w]+=1
                    if count[w]>15:
                        raise Unsatisfiable(f'ordering cycle at {w}')
        p.coord={k:pos[u]+d for k,(u,d) in variables.items()}
        p.left={k:pos[u]+d for k,(u,d) in fixed.items()}
        p.sites={name:(2*pos['col',x//2],2*pos['row',z//2]) for name,(x,z) in oldsites.items()}
        p.spans={k:p.span(k) for k in p.keys}
        unused=[k for k in p.spans if p.spans[k].hi<0]
        for k in unused:p.spans[k]=Span(0,-1,0,0)

    pos=init.copy()
    for step in range(max_steps):
        pairs=conflicts(p)
        if debug:print('repair',step,len(pairs),p.estimate(),flush=True)
        if not pairs:
            if squeeze:
                squeeze-=1
                pos={v:max(0,t-1) for v,t in pos.items()}
                for k,d in p.turn.items():
                    if d<0:
                        for t in p.sources[k]:
                            v,_=variables[t];pos[v]=max(pos[v],1)
                unfold();continue
            break
        changed=False
        for a,b,part in pairs:
            va,vb=variables[a][0],variables[b][0]
            if va==vb:
                if oldleft[a]>oldleft[b]:a,b=b,a
                changed|=separate(a,b,part)
                continue
            if orig[a]==orig[b]:
                lo,hi=bounds(a,part,orig,oldleft,spans[a])
                m,n=bounds(b,part,orig,oldleft,spans[b])
                if hi<m or n<lo:
                    first,second=(a,b) if hi<m else (b,a)
                    # Orient endpoints in the original order. If an exit has
                    # changed pin, fall back to splitting the tracks instead.
                    ab=contacts(first,part);bc=contacts(second,part)
                    if ab and bc and max(init[u]+o for u,o in ab)<min(init[u]+o for u,o in bc):
                        if separate(first,second,part):
                            changed=True;continue
            if (orig[a],a)>(orig[b],b):va,vb=vb,va
            changed|=edge(va,vb,1)
        if not changed:raise Unsatisfiable('no separating inequality')
        unfold()
    else:raise Unsatisfiable('compaction iteration limit')
    # Empty input terminals can use any unoccupied point in layer zero.
    occupied={(p.coord[k],x) for k,v in p.spans.items() if k[0]==0 for x in range(v.lo,v.hi+1)}
    nx,nz=p.grid
    free=((z,x) for z in range(nz) for x in range(nx) if (z,x) not in occupied)
    for k,s in p.spans.items():
        if s.hi<0:
            z,x=next(free);p.coord[k]=z;p.spans[k]=Span(x,x,x,x)
    p.fixed={v:p.coord[v] for v in fixed}
    p.validate()
    return p
