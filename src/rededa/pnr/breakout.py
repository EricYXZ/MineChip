"""Physical pad routing for folded Boolean and sequential arrays.

A pad is the last real conductive terminal. Input rows climb through paired
inverters. Output drivers can fan out into adjacent free lanes, then escape
outwards on shelves. A lane shared by multiple ports is ordered from the die
edge inwards, so no lifted inner driver can intersect an outer horizontal run.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from math import ceil
from ..clocktree import straight,pad,SOUTH
from .layout import LAMP,TORCH
from ..pnr.fastline import data_offset


def input_rows(pack):
    groups=defaultdict(list)
    for name,v in pack.plan.c.inputs.items():
        k=0,v
        groups[2*pack.coord[k]].append((2*pack.spans[k].launch,name))
    return groups


def base_height(pack):
    if not hasattr(pack,'sites') or getattr(pack,'front',False) or getattr(pack,'edge_contacts',False):return 68
    return max(68,62+4*ceil(max(map(len,input_rows(pack).values()),default=0)/2))


def lift(p,point,end,mat):
    x,h,z=point
    if end<h or (end-h)%2:raise ValueError('invalid lift')
    for y in range(h,end,2):
        p.put((x,y+1,z),TORCH);p.solid((x,y+2,z),mat)
    return x,end,z


def drive(p,name,socket,face):
    x,y,z=socket
    contact=(x+(-1 if face=='west' else 1),y,z)
    p.put(contact,f'lever[face=wall,facing={face}]')
    pad(p,name,'input',contact,socket,face)
    p.inputs[name]=contact


def split(items,lo,hi):
    a=sorted(items)
    # Among the minimum-height cuts choose the one with shortest leads.
    n=len(a);i=n//2
    if n%2 and a[i][0]-lo<=hi-a[i][0]:i+=1
    yield from ((x,name,'west',j) for j,(x,name) in enumerate(a[:i]))
    yield from ((x,name,'east',j) for j,(x,name) in enumerate(reversed(a[i:])))


def inputs(p,west,east):
    if p.io=='rail':return
    for z,items in sorted(input_rows(p.pack).items()):
        for x,name,face,j in split(items,west,east):
            p.tag='IN.'+name;p.role='pad_in'
            if p.packed:
                y=p.base-4*(j+1)
                lift(p,(x,y,z),p.base-2,'input')
                p.put((x,p.base-1,z),TORCH)
                p.solid((x,y,z),'input')
            else:
                # The west face reserves a separate row for each source.
                span=getattr(p,'input_span',None)
                y=p.base-(4 if p.clock and span is not None else 0)
                x-=data_offset(p.clock,span)
                face='west'
            sx=west+1 if face=='west' else east-1
            socket=sx,y,z
            if sx!=x:
                p.solid(socket,'input')
                straight(p,socket,(x,y,z),'input','support_io')
            drive(p,name,socket,face)


def replace(p,point,mat):
    if p.blocks[point]!=LAMP:raise ValueError(f'no pickup lamp at {point}')
    p.blocks[point]=p.palette[mat]


def register_pickup(p,name):
    r=p.registers[name]
    x,y,z=r.get('feedback',r['q'])
    replace(p,(x,y,z),'register')
    if p.packed:
        # Read the cap strongly driven by the registered output, never D.
        u,t,w=r['slave']
        if (p.bank_top - t) % 4:
            raise ValueError("registered output face would invert the captured value")
        return lift(p, (u+2,t,w), p.bank_top, 'register')
    # The wall receiver exposes a strong tap. Lift beside its footprint.
    p.wall_torch((x,y,z+1),SOUTH)
    p.solid((x,y+1,z+1),'register')
    p.wall_torch((x,y+1,z+2),SOUTH)
    p.solid((x,y+2,z+2),'register')
    return x,y+2,z+2


def lower_tap(p,point,clear_y):
    """A terminal within a register bank can escape through the open
    channels between rows. Move at the intermediate inversion plane."""
    x,y,z=point
    replace(p,point,'gate')
    if y==clear_y:return point
    if clear_y<y+4 or (clear_y-y)%4:raise ValueError('missing output escape layer')
    for delta in (0,2,-2,4,-4,6,-6,8,-8):
        v=z+delta
        if v<0:continue
        # Test every occupied and support location without modifying the die.
        through={(x,y+1,z),*((x,h,v) for h in range(y+3,clear_y+1))}
        through.update((x,y+2,k) for k in range(min(z,v),max(z,v)+1))
        through.update((x,y+1,k) for k in range(min(z,v)+1,max(z,v),2))
        if not through.isdisjoint(p.blocks):continue
        middle=lift(p,point,y+2,'gate')
        if delta:
            p.solid((x,y+2,v),'gate')
            straight(p,middle,(x,y+2,v),'x','support_x')
        return lift(p,(x,y+2,v),clear_y,'gate')
    raise ValueError(f'no free landing above {point}')


def assign_lanes(groups,limit):
    """Allocate disjoint local Z ranges. Each low-cost assignment reflects
    both total lead length and the maximum number of X shelves."""
    by_column=defaultdict(list)
    for x,y,z in groups:by_column[x].append(z)
    bands={}
    for x,column in by_column.items():
        zs=sorted(column)
        for j,z in enumerate(zs):
            low=(zs[j-1]+z)//4*2+2 if j else 0
            high=(zs[j+1]+z)//4*2 if j+1<len(zs) else limit
            bands[x,z]=range(low,high+1,2)
    counts=Counter()
    targets=defaultdict(list)
    used=set()
    # A cluster containing multiple aliases is the most constrained.
    key=lambda pos:(len(bands[pos[0],pos[2]])-len(groups[pos]),-len(groups[pos]),pos)
    for point in sorted(groups,key=key):
        x,y,z=point
        for name in groups[point]:
            possible=[t for t in bands[x,z] if (x,t) not in used and
                      (x-1,t) not in used and (x+1,t) not in used]
            if not possible:
                # One physical landing can serve more than one shelf. Each
                # output still has a separate final driver and lamp.
                possible=[t for t in bands[x,z] if (x-1,t) not in used and (x+1,t) not in used]
            if not possible:raise ValueError(f'no separated output lane for {point}')
            t=min(possible,key=lambda a:(counts[a]*5+abs(z-a),abs(z-a),a))
            targets[point].append((t,name))
            counts[t]+=1;used.add((x,t))
    return targets


def outputs(p,west,east):
    state={v:k for k,v in p.plan.c.state.items()}
    names=defaultdict(list)
    for name,v in p.plan.c.outputs.items():names[v].append(name)
    top=p.bank_top if p.clock and p.packed else p.top
    groups={}
    for v,ports in names.items():
        p.role='pad_out';p.tag='OUT.'+ports[0]
        if v in state:
            point=register_pickup(p,state[v])
            if not p.packed:
                x,y,z=point
                for j,name in enumerate(ports):
                    p.tag='OUT.'+name
                    if j:point=lift(p,point,y+4*j,'register')
                    light=west,point[1],z
                    p.put(light,LAMP);straight(p,point,light,'register','support_register')
                    pad(p,name,'output',light,light)
                    p.outputs[name]=light
                continue
        else:point=lower_tap(p,p.pins[v],top)
        groups[point]=ports
    if not groups:return
    span=max(pos[2] for pos in p.blocks)
    targets=assign_lanes(groups,span//2*2)
    lanes=defaultdict(list)
    for (x,y,z),terms in targets.items():
        p.role='pad_out';p.tag='OUT.'+terms[0][1]
        root=lift(p,(x,y,z),y+2,'gate')
        ends=[z,*(t for t,_ in terms)]
        for t in (min(ends),max(ends)):
            if t==z or (x,y+2,t) in p.blocks:continue
            p.solid((x,y+2,t),'gate')
            straight(p,root,(x,y+2,t),'z','support_z')
        for t,name in terms:lanes[t].append((x,name))
    for z,items in sorted(lanes.items()):
        columns=defaultdict(list)
        for x,name,face,j in split(items,west,east):
            columns[x].append((j,face,name))
        for x,leads in columns.items():
            point=(x,top+2,z)
            for j,face,name in sorted(leads):
                p.role='pad_out';p.tag='OUT.'+name
                point=lift(p,point,top+4+4*j,'gate')
                lamp=(west if face=='west' else east,point[1],z)
                p.put(lamp,LAMP)
                straight(p,point,lamp,'x','support_x')
                pad(p,name,'output',lamp,lamp,face)
                p.outputs[name]=lamp


def attach(p):
    p.refresh()
    p.die=dict(low=p.low,high=p.high,size=p.size,area=p.area,volume=p.volume,blocks=len(p.blocks))
    if getattr(p,'distributed_io',False):
        from .near_emit import die_ports
        die_ports(p)
        return
    if getattr(p.pack,'lamp_panel',None):
        from .pixel_panel import attach as attach_pixels
        attach_pixels(p)
        return
    if getattr(p.pack,'console',False):
        console(p)
        return
    west=p.low[0] if p.io=='rail' or p.oscillator else p.low[0]-3
    if getattr(p,'input_span',None) is not None:
        west=-p.input_span-data_offset(p.clock,p.input_span)
    east=p.high[0]+3
    if p.clock and not p.oscillator:
        clk=p.inputs[p.clock]
        x,y,z=clk
        pad(p,p.clock,'clock',clk,(x,y,z+1),'north')
    inputs(p,west,east)
    outputs(p,west,east)
    p.pads.sort(key=lambda t:('input','clock','run','output').index(t['kind']))
    p.outputs={name:p.outputs[name] for name in p.plan.c.outputs}


def console(p):
    """Fold a regular group of register outputs into a readable short bus.

    A noncrossing staircase brings the outer taps toward the central clock
    controls. No observer or implicit bus alias is added to the feedback path.
    """
    state={v:k for k,v in p.plan.c.state.items()}
    c=p.plan.c
    if not set(c.outputs.values())<=set(state) or len(c.inputs)>1:
        raise ValueError('console requires registered outputs and at most one data switch')
    mid,_,_=p.oscillator['root']
    y=p.base-3
    edge=p.oscillator['run'][2]
    if c.inputs:
        name,v=next(iter(c.inputs.items()))
        x=2*p.pack.spans[0,v].launch;z=2*p.pack.coord[0,v]
        p.role='pad_in';p.tag='IN.'+name
        h=p.base-8
        lift(p,(x,h,z),p.base-2,'input')
        p.put((x,p.base-1,z),TORCH)
        p.solid((x,h,z),'input')
        turn=mid-7
        if abs(x-turn)==1:turn-=2
        a=turn,h,edge
        inlet=turn,h,edge+1
        p.put(a,'lever[face=wall,facing=north]')
        p.solid(inlet,'input')
        corner=turn,h,z
        if turn!=x:
            p.solid(corner,'input')
            straight(p,corner,(x,h,z),'input','support_io')
        straight(p,inlet,corner,'input','support_io')
        pad(p,name,'input',a,inlet,'north')
        p.inputs[name]=a
    groups=[]
    for name,v in c.outputs.items():
        r=p.registers[state[v]]
        x,_,z=r['q']
        replace(p,(x,y,z),'register')
        p.tag='OUT.'+name;p.role='pad_out'
        p.diode((x-1,y,z),(-1,0),'support_register')
        p.solid((x-2,y,z),'register')
        groups.append((x-2,z,name))
    groups.sort()
    if len({x for x,z,n in groups})!=len(groups):raise ValueError('console needs separate register columns')
    # Pick the median Q trunk as the centre of the lamp bank.
    centre=len(groups)//2
    anchor=groups[centre][0]
    compact=getattr(p.pack,'console_depth',10)<10
    if compact:
        # A bend is a powered conductor. Terminating a lamp directly on
        # the last bend saves a repeater and a routing track. Keep all
        # U-turns ordered, skipping the one lane used by the clock riser.
        lanes={}
        for direction in (-1,1):
            k=0
            for i in range(centre+direction,len(groups) if direction>0 else -1,direction):
                x,z,_=groups[i]
                dest=anchor+2*(i-centre)
                k=min(k-1,z-2)
                while k>edge:
                    path=[(u,y,k) for u in range(min(x,dest),max(x,dest)+1)]
                    if all(q not in p.blocks and (q[0],y-1,q[2]) not in p.blocks for q in path):
                        break
                    k-=1
                if k<=edge:raise ValueError('no safe track for compact console')
                lanes[i]=k
    elif any(abs(i-centre)*2>-edge-2 for i in range(len(groups))):
        raise ValueError('not enough bezel channels to fold this output bus')
    for i,(x,z,name) in enumerate(groups):
        dest=anchor+2*(i-centre)
        p.tag='OUT.'+name;p.role='pad_out'
        q=x,y,z
        if dest!=x:
            k=lanes[i] if compact else -2*abs(i-centre)
            # A branch may pass through the vertical clock injection shaft.
            # Shift its bend by one, preserving the ordering of the shelf.
            if not compact and min(x,dest)<=mid<=max(x,dest) and k==p.oscillator['root'][2]-1:
                k+=1
            b=(x,y,k);c1=(dest,y,k)
            p.solid(b,'register');p.solid(c1,'register')
            straight(p,q,b,'register','support_register')
            straight(p,b,c1,'register','support_register')
            q=c1
        light=dest,y,edge
        p.put(light,LAMP)
        if q[2]==edge+1:
            pad(p,name,'output',light,q,'north')
        else:
            straight(p,q,light,'register','support_register')
            pad(p,name,'output',light,light,'north')
        p.outputs[name]=light
    p.outputs={name:p.outputs[name] for name in c.outputs}
