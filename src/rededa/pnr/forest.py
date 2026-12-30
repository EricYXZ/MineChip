"""Two-dimensional redstone clock tree synthesis.

A binary X distributor occupies a narrow strip outside the logic stack.
It feeds an equal-length Z approach in each register bank. Z branches are
folded upward between logic and storage. Integer repeater delay settings
compensate spatially unequal branches, including odd numbers of sinks.
"""
from __future__ import annotations
from dataclasses import dataclass
from functools import lru_cache
from ..clocktree import ring,straight,EAST,NORTH
from .layout import TORCH


@dataclass(frozen=True)
class Fork:
    location:int
    leaves:tuple
    height:int
    cost:int=0
    routes:tuple=()


def plan(points):
    """Minimize insertion over legal fork sites and adjacent half-splits.

    A route of 2*k blocks has k configurable repeaters and can realize
    any integral delay in [k, 4*k]. The extra vertical inversion at every
    tree level is common to all leaves, so is omitted in this recursion.
    """
    pts=tuple(sorted(set(points)))
    if not pts or any((b-a)<4 or (b-a)%2 for a,b in zip(pts,pts[1:])):
        raise ValueError('clock leaf pitch must be even and at least four')
    @lru_cache(None)
    def branch(items,level):
        if len(items)==1:
            if not level:return Fork(items[0],items,0)
            nxt=branch(items,level-1)
            return Fork(items[0],items,level,0,((nxt,0),))
        if not level:return None
        best=None;best_key=None
        for m in sorted({len(items)//2,(len(items)+1)//2}):
            a=branch(items[:m],level-1)
            b=branch(items[m:],level-1)
            if a is None or b is None:continue
            for site in range(a.location+2,b.location,2):
                l=(site-a.location)//2
                r=(b.location-site)//2
                delay=max(l+a.cost,r+b.cost)
                if delay>min(4*l+a.cost,4*r+b.cost):continue
                key=(delay,abs(l-r),site)
                if best_key is None or key<best_key:
                    best_key=key
                    best=Fork(site,items,level,delay,((a,delay-a.cost),(b,delay-b.cost)))
        return best
    tree=branch(pts,(len(pts)-1).bit_length())
    if tree is None:raise ValueError('no feasible balanced split for clock leaves')
    return tree


def segment(p,a,b,delay):
    x,y,z=a
    dx=b[0]-x;dz=b[2]-z
    d=abs(dx+dz)
    if dx*dz or d%2 or y!=b[1] or not d//2<=delay<=2*d:
        raise ValueError(f'bad clock route {a} -> {b}')
    if not d:return
    unit=dx//d,dz//d
    extra=delay-d//2
    for k in range(1,d+1):
        loc=x+k*unit[0],y,z+k*unit[1]
        if k%2:
            up=min(3,extra)
            p.diode(loc,unit,'support_clock',delay=up+1)
            extra-=up
        else:p.solid(loc,'clock')


def rise(p,point,steps=1):
    x,y,z=point
    for j in range(steps):
        p.put((x,y+1,z),TORCH)
        p.solid((x,y+2,z),'clock')
        y+=2
    return x,y,z


def fan(p,axis,point,node,selected,planes=None):
    """Project nested noncrossing intervals on successive 2-block planes."""
    if not node.routes:
        return {node.location:point}
    outputs={}
    for child,delay in node.routes:
        if selected.isdisjoint(child.leaves):continue
        pos=list(point);pos[axis]=child.location;pos=tuple(pos)
        segment(p,point,pos,delay)
        if node.height>1:
            steps=(planes[child.height]-point[1])//2 if planes else 1
            pos=rise(p,pos,steps)
        outputs.update(fan(p,axis,pos,child,selected,planes))
    return outputs


def distribute(p):
    if getattr(p.pack,'htree',False):
        from .htree import distribute as cross
        taps=cross(p)
    else:
        taps=parallel(p)
    phases(p,taps)


def parallel(p):
    sites=p.pack.sites
    xs={x+1 for x,z in sites.values()}
    buried=getattr(p.pack,'buried',False)
    shift=-1 if buried else 2
    zs={z+shift for x,z in sites.values()}
    ax,az=plan(xs),plan(zs)
    # First X layer may sit below the top surface, outside the north face.
    # Z approaches are raised above the last logic layer. Preserve the
    # even number of inversions on the D path by rounding up in pairs.
    depth=getattr(p.pack,'console_depth',10) if getattr(p.pack,'console',False) else 10
    z0=-4 if depth in (6,8) else -6
    zl=az.height+(az.height%2)
    lead=p.top+2
    yt=lead+2*zl
    planes=None
    if buried:
        # In odd logic stages all data rails run along Z at even X.
        # Interleave clock rails at odd X and lift through odd/odd holes.
        # Clock and data diodes are parallel so no lateral locking occurs.
        # The Z splitter levels use the last pair of usable planes in each
        # odd stage. No feedback-column hole is reused.
        yt=p.top+2
        planes={i+1:p.top-4-8*(i//2)-2*(i%2) for i in range(az.height+1)}
        lead=planes[az.height+1]
        if lead<p.base+2:raise ValueError('not enough odd data stages for buried clock routing')
        zl=(yt-lead)//2
    y0=lead-2*ax.height
    p.bank_top=yt+2
    x0=ax.location
    p.tag='CLK.X';p.role='clock'
    if p.pack.ring:
        from .pixel_panel import DEEP
        y=p.base-8-(32 if getattr(p.pack,'lamp_panel',None) in DEEP else 0)
        if ((y0-y)//2+ax.height+zl)%2==0:y-=2
        if y>y0:raise ValueError('clock root cannot clear the X tree')
        west=min(-3,x0-5)
        p.pad_x=west
        ring(p,x0,y,z0,west,p.half_rt,north=getattr(p.pack,'console',False),direct_enable=depth==6)
        p.tag='CLK.X';p.role='clock'
    else:
        y=y0-2*((ax.height+zl+1)%2)
        sw=x0,y,z0-1
        p.inputs[p.clock]=sw
        p.put(sw,'lever[face=wall,facing=north]')
        p.solid((x0,y,z0),'clock')
    point=rise(p,(x0,y,z0),(y0-y)//2)
    roots=fan(p,0,point,ax,xs)
    taps={}
    for x,r in sorted(roots.items()):
        p.tag='CLK.Z.'+str(x)
        if ax.height:r=rise(p,r)
        b=x,lead,az.location
        p.solid(b,'clock')
        straight(p,r,b)
        wanted={z+shift for a,z in sites.values() if a+1==x}
        if az.height:
            b=rise(p,b,(planes[az.height]-lead)//2 if buried else 1+az.height%2)
        for z,v in fan(p,2,b,az,wanted,planes).items():
            if buried:
                start=rise(p,v,(yt-v[1])//2)
                z+=3
                v=(x,yt,z)
                p.solid(v,'clock')
                straight(p,start,v)
            taps[x,z]=v
    return taps


def phases(p,taps,*,top=None,sites=None):
    t=p.bank_top if top is None else top
    yt=t-2
    for x,z in (p.pack.sites.values() if sites is None else sites):
        k=z+2
        if taps[x+1,k]!=(x+1,yt,k):raise ValueError('misplaced clock terminal')
        if (x,z) in getattr(p,'write_sites',{}):
            from .gated_word import control
            control(p,(x,z),t)
            continue
        p.tag='CLK.PHASE'
        p.wall_torch((x+2,yt,k),EAST)
        p.diode((x+3,yt,k),EAST,'support_clock')
        p.diode((x+4,yt,k),EAST,'support_clock')
        p.solid((x+5,yt,k),'clock')
        for a,delay in ((x+1,4),(x+5,1)):
            rise(p,(a,yt,k))
            p.diode((a,t,z+1),NORTH,'support_clock',delay=delay)
