"""A self-timed redstone source, a manual clock socket and matched fanout.

The generator is a disable-dominant inverting ring. Its logical equations are
checked from voxels by lvs, independently of the coordinates chosen here.
"""
from __future__ import annotations
from math import ceil
from .layout import TORCH,LAMP

EAST=(1,0); WEST=(-1,0); SOUTH=(0,1); NORTH=(0,-1)


def straight(p,a,b,material='clock',support='support_clock'):
    """Join conductive endpoints already in the design. No dust at bends."""
    x,y,z=a
    dx,dz=b[0]-x,b[2]-z
    if y!=b[1] or dx*dz or abs(dx+dz)<2:raise ValueError(f'invalid straight segment {a} to {b}')
    n=abs(dx+dz)
    direction=(dx//n,dz//n)
    for k in range(1,n):
        loc=x+k*direction[0],y,z+k*direction[1]
        if k%2 or k==n-1:p.diode(loc,direction,support)
        else:p.solid(loc,material)


def pad(p,name,kind,contact,socket,face='west'):
    p.pads.append(dict(name=name,kind=kind,contact=contact,socket=socket,facing=face))


def switch(p,name,kind,loc):
    x,y,z=loc
    s=x+1,y,z
    p.put(loc,'lever[face=wall,facing=west]')
    p.solid(s,'input' if kind=='input' else 'clock')
    pad(p,name,kind,loc,s)
    if kind!='run':p.inputs[name]=loc
    return s


def ring_path(xt, zt, half, max_span=None):
    """Plan the feedback bends in X/Z for both the keepout and the emitter."""
    k=zt+2
    ctrl=xt+3
    lanes=1
    width=max(6,ceil((half+10)/8))
    if max_span is not None:
        while width>max(6,max_span) and lanes<63:
            lanes+=2
            width=max(6,ceil((half+10)/(4*(lanes+1))))
    edge=xt+width
    # Leave an empty column between the outbound hairpins and the return.
    # Only the last run extends to the return column. Corner conductors
    # restore a straight, directed edge at every 90 degree bend.
    path=[(xt,k)]
    for row in range(lanes):
        z=k+2*(row+1)
        path.append((path[-1][0],z))
        path.append((edge if row==lanes-1 else edge-2 if row%2==0 else xt,z))
    path.extend([(edge,k),(ctrl,k)])
    return path


def ring(p,xt,yt,zt,west,half,*,north=False,max_span=None,direct_enable=False,step_lane=None):
    """Install the horizontal ring around a single driver T.
    T is reached by a root repeater from B = manual OR NOT A.
    A = NOT RUN OR delay(B). Both inhibit and release are physical.
    """
    p.tag='OSC';p.role='oscillator'
    path=ring_path(xt,zt,half,max_span)
    ctrl,k=path[-1]
    a=(ctrl,yt,k)
    b=(xt,yt,k)
    p.solid(a,'clock')
    p.solid(b,'clock')
    p.wall_torch((xt+2,yt,k),WEST)
    p.diode((xt+1,yt,k),WEST,'support_clock')
    for x,z in path[1:-1]:p.solid((x,yt,z),'clock')
    devices=[]
    for (x,z),(ex,ez) in zip(path,path[1:]):
        n=abs(ex-x)+abs(ez-z)
        dx,dz=(ex-x)//n,(ez-z)//n
        devices.extend(((x+j*dx,yt,z+j*dz),(dx,dz)) for j in range(1,n))
    total=max(half,len(devices)+2)
    extra=total-len(devices)-2
    for q,d in devices:
        inc=min(extra,3)
        p.diode(q,d,'support_clock',delay=1+inc)
        extra-=inc
    if extra:raise ValueError('short oscillator channel')
    # One control row with four-block spacing between the two switches.
    # A remote trunk leaves the ring towards the north. Cross beneath it
    # on glass and use the existing RUN inversion to return to ring height.
    underground=not north and bool(getattr(p,'clock_link',None))
    inhibit=(ctrl,yt-2,k-2) if underground else (ctrl,yt,k-3)
    p.solid(inhibit,'clock')
    if underground:
        p.put((ctrl,yt-1,k-2),TORCH)
        p.solid((ctrl,yt,k-2),'clock')
    else:
        p.wall_torch((ctrl,yt,k-2),SOUTH)
    p.diode((ctrl,yt,k-1),SOUTH,'support_clock')
    if north:
        panel=getattr(getattr(p,'pack',None),'lamp_panel',None)
        if getattr(getattr(p,'pack',None),'distributed_io',False):
            edge = -18
        elif panel:
            from .pixel_panel import north_edge
            edge=north_edge(panel)
        else:
            edge=k-(4 if direct_enable else 6)
        run=ctrl,yt,edge
        inlet=ctrl,yt,edge+1
        p.put(run,'lever[face=wall,facing=north]')
        if inlet!=inhibit:
            p.solid(inlet,'clock')
            straight(p,inlet,inhibit)
        pad(p,'RUN','run',run,inlet,'north')
    else:
        run=west,inhibit[1],k-6
        inlet=switch(p,'RUN','run',run)
        corner=ctrl,inhibit[1],k-6
        p.solid(corner,'clock')
        straight(p,inlet,corner)
        straight(p,corner,inhibit)
    # The manual clock uses the same root, driven only while RUN is off.
    p.tag='CLK';p.role='clock'
    corner2=xt-2 if step_lane is None else step_lane,yt,k
    p.solid(corner2,'clock')
    if north:
        manual=xt-2,yt,edge
        cm=xt-2,yt,edge+1
        p.inputs[p.clock]=manual
        p.put(manual,'lever[face=wall,facing=north]')
        p.solid(cm,'clock')
        pad(p,p.clock,'clock',manual,cm,'north')
        if cm[0]!=corner2[0]:
            # Keep STEP on its original north-facing socket. Only the
            # interior leg detours around a registered memory downlink.
            bend=cm[0],yt,edge+3
            turn=corner2[0],yt,bend[2]
            p.solid(bend,'clock')
            p.solid(turn,'clock')
            straight(p,cm,bend)
            straight(p,bend,turn)
            cm=turn
        straight(p,cm,corner2)
    else:
        manual=west,yt,zt
        cm=switch(p,p.clock,'clock',manual)
        corner1=xt-2,yt,zt
        p.solid(corner1,'clock')
        straight(p,cm,corner1)
        straight(p,corner1,corner2)
    straight(p,corner2,b)
    root=xt,yt,zt+1
    p.diode(root,NORTH,'support_clock')
    p.solid((xt,yt,zt),'clock')
    p.oscillator=dict(root=root,run=run,clock=manual,period_gt=4*total,
                      half_rt=total,control=a,feedback=b)


def tree(p):
    """Recursive equal-distance binary tree with pruned unused leaves.
    At each leaf a 4 RT master lock balances the other branch's
    additional inverter, two 1 RT repeaters and 1 RT slave lock.
    """
    sites=p.pack.sites
    if any(x!=0 for x,z in sites.values()):raise ValueError('single spine requires one bank')
    h=p.top+4
    n=len(sites)
    levels=max(1,(n-1).bit_length())
    xt=1-2*levels
    zt=2*(1<<levels)
    yt=p.base-8
    # At xt-5 the manual socket is still two cells from the first bend.
    # A single isolated repeater bridges that gap. The two outer columns
    # formerly held only redundant approach wires and their supports.
    west=xt-(5 if getattr(p.pack,"tight_spine",False) else 7)
    p.pad_x=west
    if getattr(p,'clock_link',None):
        from ..pnr.fastline import remote_ring
        remote_ring(p,xt,yt,zt,west,**p.clock_link)
    else:
        ring(p,xt,yt,zt,west,p.half_rt)
    # Odd number of inverters, so the distribution spine is active low.
    for y in range(yt+2,h-1,2):
        p.put((xt,y-1,zt),TORCH)
        p.solid((xt,y,zt),'clock')
    y=h-2
    def split(x,z,start,count):
        if count==1:
            return
        for side in (-1,1):
            j=start+(count//2 if side==1 else 0)
            if j>=n:continue
            mid=z+side*count
            p.solid((x,y,mid),'clock')
            straight(p,(x,y,z),(x,y,mid))
            p.solid((x+2,y,mid),'clock')
            straight(p,(x,y,mid),(x+2,y,mid))
            split(x+2,mid,j,count//2)
    split(xt,zt,0,1<<levels)
    for x,z in sites.values():
        k=z+2
        p.wall_torch((2,y,k),EAST)
        p.diode((3,y,k),EAST,'support_clock')
        p.diode((4,y,k),EAST,'support_clock')
        p.solid((5,y,k),'clock')
        for a,delay in [(1,4),(5,1)]:
            p.put((a,y+1,k),TORCH)
            p.solid((a,y+2,k),'clock')
            p.diode((a,y+2,z+1),NORTH,'support_clock',delay=delay)


def pins(p):
    """Physical package contacts. The output lamp itself is strongly
    powered by a terminating repeater, so it also serves as a conductive pad.
    """
    c=p.plan.c
    x=p.pad_x
    for name,node in c.inputs.items():
        p.role='pad_in';p.tag='IN.'+name
        z=2*p.pack.coord[0,node]
        s=switch(p,name,'input',(x,p.base,z))
        straight(p,s,(0,p.base,z),'input','support_io')
    for name,v in c.outputs.items():
        if v not in c.state.values():raise ValueError('front outputs must come from the register bank')
        p.role='pad_out';p.tag='OUT.'+name
        q=p.registers[next(q for q,id in c.state.items() if id==v)]['q']
        lamp=x,q[1],q[2]
        p.put(lamp,LAMP)
        straight(p,q,lamp,'register','support_register')
        pad(p,name,'output',lamp,lamp)
        p.pins[v]=lamp
