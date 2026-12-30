"""Physical integration of combinational logic and hard memories.

A placement boundary owns no logic semantics. The master is copied verbatim
(possibly mirrored), with a conductive pin on each accessible face. Each
combinational island is implemented as a sequence of sparse, two-block pitch
crosspoints between tiers. The final LVS starts at the outermost package.
"""
from __future__ import annotations
from collections import Counter,defaultdict
from dataclasses import dataclass
from statistics import median_low
from types import SimpleNamespace

from .. import fabric,macrogen,die,lvs,padcheck,laneplan,feedback
from ..pnr.layout import TORCH,LAMP
from ..clocktree import pad,SOUTH,NORTH,EAST,WEST,ring
from ..pnr.die import Geometry


@dataclass
class Tile:
    inst:object
    master:object
    at:int=0
    flip:bool=False

    def x(self,value):
        return self.at+(self.master.size[0]-1-value if self.flip else value)

    def point(self,q,y):
        return self.x(q[0]),y+q[1],q[2]


@dataclass
class Phase:
    plan:object
    group:list
    carry:list
    width:int
    number:int


def partition(design,masters,c,clock,max_banks=0,order='normal',dense=True,sample=None,early=None):
    """Plan by data dependencies. A combinational path can pass through
    any number of asynchronous lookups. Read-modify-write expressions are
    cut at actual capture cells before scheduling this acyclic graph."""
    todo=list(design.instances)
    if order=='reverse':todo.reverse()
    current={c.inputs[k] for k in design.inputs}|set(c.ties)
    current.update(c.inputs[q] for q,d in design.registers.values())
    if sample:
        current.update(c.inputs[q] for q,d in sample.values())
        current.add(early)
    if clock is not None:current.add(clock)
    phases=[]
    def incoming(m):
        return [c.outputs[k] for k in m.inputs.values()]+([clock] if m.clock else [])
    def outgoing(m):return [c.inputs[k] for k in m.outputs.values()]
    def live(nets,available):
        found=set()
        stack=list(nets)
        while stack:
            v=stack.pop()
            if v in found:continue
            found.add(v)
            if v not in available and v in c.gates:stack.extend(c.gates[v].args)
        return found
    direct={c.inputs[q] for q,d in design.registers.values()}
    outputs=[c.outputs[n] for n in design.outputs if c.outputs[n] not in direct]
    if design.registers:
        outputs.extend(c.outputs[d] for q,d in design.registers.values())
        outputs.append(clock)
    if sample:
        outputs.extend(c.outputs[d] for q,d in sample.values())
        outputs.append(early)
    while True:
        available=set(current)
        for i,g in c.gates.items():
            if available.issuperset(g.args):available.add(i)
        ready=[m for m in todo if available.issuperset(incoming(m))]
        if todo and not ready:
            raise ValueError('physical dependency cycle through a write/address pin: '+', '.join(m.path for m in todo))
        if max_banks:ready=ready[:max_banks]
        todo=[m for m in todo if m not in ready]
        later=live([*outputs,*(v for m in todo for v in incoming(m))],available)
        carry=sorted(later&available) if ready else []
        targets=[*carry,*(v for m in ready for v in incoming(m))] if ready else outputs
        required=live(targets,current)
        if not available.issuperset(required):
            raise ValueError('unresolved hard macro or top-level pin')
        sub=fabric.Circuit({str(v):v for v in sorted(current)}, {},None)
        sub.gates={v:g for v,g in c.gates.items() if v in required and v not in current}
        sub.outputs={str(v):v for v in targets}
        plan=fabric.plan(sub,late=True)
        group=[Tile(m,masters[m.path]) for m in ready]
        width=sum(t.master.size[0]+3 for t in group)+len(carry)*2
        if dense:width=laneplan.pitch_width(group,carry)
        phases.append(Phase(plan,group,carry,max(width,2*max(map(len,plan.rows)),2*len(targets)),len(phases)))
        if not ready:break
        current=set(carry)|{v for m in ready for v in outgoing(m)}
    return phases


class Assembly(Geometry):
    def __init__(self,design,masters,pdk,*,mode='factor',base=68,mirror='pair',max_banks=0,order='normal',delay=0,half=0,dense=True,commit_delay=64,extensions=None,mapped=None,return_path='column',anchors=None):
        super().__init__(clock=design.clock,base=base,pdk=pdk)
        self.design=design
        if return_path not in ('wall','column'):raise ValueError('unrecognized return path')
        self.return_path=return_path
        if mapped is not None:
            from copy import deepcopy
            self.c=c=deepcopy(mapped)
        elif mode=='select' or mode.startswith('select-'):
            from .. import selection
            self.c=c=selection.cover(design.graph,mode,pdk['fanin'])
        else:self.c=c=fabric.cover(design.graph,mode,pdk['fanin'])
        self.sample=feedback.cut(design,c,minimize=dense)
        self.captures={}
        self.commit_delay=commit_delay
        self.extensions=extensions or {}
        if self.sample:self.base=base=max(base,80)
        self.clock_id=(1+max([1,*c.sources,*c.gates])) if design.clock else None
        self.early_id=self.clock_id+1 if self.sample else None
        self.clocks={self.clock_id,self.early_id}
        self.dense=dense
        self.cap=max(m.high[2] for m in masters.values())//2*2
        self.phases=partition(design,masters,c,self.clock_id,max_banks,order,dense,self.sample,self.early_id)
        self.gx=max(t.width for t in self.phases)
        self.anchors=anchors or {}
        if anchors:
            from ..pnr.incremental import offset,base_height
            self.base=base=base_height(self.phases,anchors)
            for phase in self.phases:
                pinned=offset(phase.group,anchors,mirror)
                if pinned is not None:
                    self.gx=max(self.gx,phase.width+pinned)
        self.half=half
        self.ff=[*design.registers.items(),*self.sample.items()]
        nreg=len(design.registers)
        gap=10 if self.sample and nreg else 0
        output_lanes=len(design.outputs)
        if self.ff and dense:
            drivers={c.inputs[q] for q,d in design.registers.values()}
            output_lanes-=len(set(c.outputs[k] for k in design.outputs)&drivers)
        if self.ff:self.gx=max(self.gx,12+4*len(self.ff)+2*output_lanes+gap)
        self.floor_width=self.gx
        self.delay=delay
        self.signal_names={v:k for k,v in c.inputs.items()}
        for k,v in c.outputs.items():self.signal_names.setdefault(v,k)
        for k,v in c.ties.items():self.signal_names[k]=str(v)
        if design.clock:self.signal_names[self.clock_id]=design.clock
        if self.sample:
            self.signal_names[self.early_id]=design.clock
            self.signal_names[self.clock_id]='$commit'
        self.input_stubs={};self.cur={};self.y=base
        self.direct_outputs={};self.q_lights={}
        self.layer_id=0
        self.stages.append(dict(stage=0,axis='Z',y=base,nets=list(design.inputs)))
        initial=[c.inputs[n] for n in design.inputs]+list(c.ties)
        if self.clock_id:initial.insert(len(initial)//2,self.clock_id)
        if self.sample:initial.insert(initial.index(self.clock_id),self.early_id)
        self.ex=self.gx//2
        if self.ff:
            self.ex=max(8,2*((self.gx-4*len(self.ff)-gap-2*output_lanes)//4))
            self.fx=[self.ex+j*4+(gap if j>=nreg else 0) for j in range(len(self.ff))]
            self.groups=[]
            if nreg:self.groups.append((self.clock_id,0,nreg))
            if self.sample:self.groups.append((self.early_id,nreg,len(self.ff)))
            self.return_z=max(m.high[2] for m in masters.values())+10+2*((delay+7)//8)
            if self.return_z%2:self.return_z+=1
            for j,(name,(q,d)) in enumerate(self.ff):
                v=c.inputs[q]
                self.cur[v]=(self.fx[j],base,self.return_z)
                self.signal_names[v]=name
                aliases=[k for k in design.outputs if c.outputs[k]==v]
                if aliases:self.direct_outputs[v]=aliases[0]
        used={q[0] for q in self.cur.values()}
        free=[x for x in range(0,self.gx,2) if x not in used]
        if len(free)<len(initial):raise ValueError('insufficient source lanes')
        spare=max(0,(len(free)-len(initial))//2)
        for i,v in enumerate(initial):self.cur[v]=(free[i+spare],base,None)
        self.lower_controls=set()
        if self.half and dense and self.ff:
            lights=[self.cur[k][0] for k in self.direct_outputs]
            mid=median_low(lights) if lights else self.gx//2
            available=[x for x in free if 4<=x<=self.gx-8]
            if available:
                xt=min(available,key=lambda x:(abs(x-mid),x))
                main=self.early_id if self.sample else self.clock_id
                other=sorted((x for x in free if abs(x-xt)>=6),key=lambda x:(abs(x-xt),x))
                if len(other)+1>=len(initial):
                    self.cur[main]=(xt,base,None)
                    for v,x in zip([v for v in initial if v!=main],other):
                        self.cur[v]=(x,base,None)
                        if v not in self.clocks:self.lower_controls.add(v)
        self.top_inputs=dict((c.inputs[n],n) for n in design.inputs)
        if design.clock:self.top_inputs[self.clock_id]=design.clock
        if self.sample:self.top_inputs.update({self.early_id:design.clock,self.clock_id:'$commit'})
        self.mirror=mirror
        for phase in self.phases:self.phase(phase)
        self.plan=SimpleNamespace(c=SimpleNamespace(inputs=dict.fromkeys(design.inputs),
                 state=dict.fromkeys(design.state_bits),outputs=dict.fromkeys(design.outputs),clock=design.clock))
        self.captures={name:self.registers[name] for name in self.sample}
        self.registers={name:self.registers[name] for name in design.state_bits}
        if design.clock:
            names={'sram':'1RW','sram_1r1w':'1R1W','sram_2r1w':'2R1W'}
            modes={names[i.kind] for i in design.instances if i.kind!='rom'}
            self.memories=dict(bits=len(self.registers),banks=sum(i.kind!='rom' for i in design.instances),
                     mode='+'.join(sorted(modes)) or 'registers',clock=design.clock,peripheral_bits=nreg)
            if self.sample:self.memories['capture_bits']=len(self.sample)
        self.finish()

    def net(self,i):return self.signal_names.get(i,'U'+str(i))

    def routes(self,signals):
        """Route level-coded distribution on dedicated X columns."""
        for i,(x,y,z) in self.cur.items():
            loads=signals[i]
            if y!=self.y:raise ValueError('unbalanced staging plane')
            self.tag=self.net(i)
            self.role='clock' if i in self.clocks else 'z'
            if z is None:
                z=min(loads,default=0)
                if i in self.top_inputs:
                    self.input_stubs[self.top_inputs[i]]=(x,y,z)
                    self.solid((x,y,z),'clock' if i in self.clocks else 'input')
                else:
                    value=self.c.ties[i]
                    self.solid((x,y,z),'constant'+str(value))
                    if value:
                        self.solid((x,y-2,z),'constant0')
                        self.put((x,y-1,z),TORCH)
            if y==self.base and i in self.direct_outputs:
                self.q_lights[self.direct_outputs[i]]=(x,y,min([z,*loads]))
            if not loads:continue
            for end in (min([z,*loads]),max([z,*loads])):
                if end==z:continue
                self.solid((x,y,end),self.role)
                self.route((x,y,z),(x,y,end),self.role)

    def stage(self,tasks,terminal=False,branches=None):
        """Left-edge interval coloring. A NOR collector may be shared
        across the row only after all its physical taps have terminated."""
        if not tasks:raise ValueError('empty physical logic stage')
        self.layer_id+=1
        ranges=[]
        for index,(v,g,x) in enumerate(tasks):
            taps=[self.cur[i][0] for i in g.args]
            left=min([x,*taps]);right=max([x,*taps])
            ranges.append((left,right,index,taps))
        pitch=4 if any(g.inv for v,g,x in tasks) else 2
        last=[];slots={}
        signals=defaultdict(list)
        if self.dense:
            slots=laneplan.tracks(tasks,ranges,self.cur,terminal,self.cap)
        else:
            for lo,hi,j,taps in sorted(ranges):
                free=[t for t,n in enumerate(last) if n+2<=lo]
                if free:k=max(free,key=lambda t:last[t]);last[k]=hi
                else:k=len(last);last.append(hi)
                slots[j]=-pitch*(k+1)
        for j,name in (branches or {}).items():
            distance=self.extensions.get(name,0)
            if not distance:continue
            # A long private dogleg can absorb extra programmable delay
            # without modifying any device inside a frozen hard macro.
            lo,hi=ranges[j][:2]
            z=slots[j]-2*distance
            while any(k!=j and slots[k]==z and l<=hi and lo<=h for l,h,k,_ in ranges):
                z-=2
            slots[j]=z
        for j,(v,g,x) in enumerate(tasks):
            for i in g.args:signals[i].append(slots[j])
        self.routes(signals)
        h=self.y
        result=[]
        for lo,hi,j,taps in ranges:
            v,g,x=tasks[j];z=slots[j]
            label=self.net(v)
            clock=v in self.clocks
            self.role='clock' if clock else 'join'
            for arg,t in zip(g.args,taps,strict=True):
                self.tag=self.net(arg)
                self.put((t,h+1,z),TORCH)
                via=dict(stage=self.layer_id,src=arg,dst=v,kind='vertical_inverter',
                         start=(t,h,z),end=(t,h+2,z))
                self.vias.append(via)
                self.path(via['start'],via['end'])
            self.tag=label
            for u in range(lo,hi+1):
                if u%2:self.diode((u,h+2,z),(1 if u<x else -1,0),'support_clock' if clock else None)
                else:self.solid((u,h+2,z),'clock' if clock else 'join' if u in taps else 'x')
            self.path((lo,h+2,z),(hi,h+2,z))
            self.role='clock' if clock else 'gate'
            self.tag=label
            if g.inv:
                self.wall_torch((x,h+2,z+1),SOUTH)
                self.solid((x,h+3,z+1),'gate')
                self.wall_torch((x,h+3,z+2),SOUTH)
                end=z+2
            else:
                self.put((x,h+3,z),TORCH)
                end=z
            point=x,h+4,end
            self.solid(point,'clock' if clock else 'gate')
            self.path((x,h+2,z),(x,h+2,end),point)
            self.cells.append(dict(stage=self.layer_id,id=v,kind=g.kind,pos=(x,h+3,end),
                                   pins=g.args,bypass=g.args==(v,)))
            result.append(point)
        self.y+=4
        self.stages.append(dict(stage=self.layer_id,y=self.y,axis='X',nets=[v for v,g,x in tasks]))
        return result

    def logic(self,row):
        free=set(range(0,self.gx,2))
        if len(free)<len(row):raise ValueError('logic array too narrow')
        entries=[]
        # Give high-fan-in cells priority, then consume the nearest vacant
        # track to the median of the contributing column coordinates.
        for i,g in sorted(row.items(),key=lambda a:(-len(a[1].args),a[0])):
            mid=median_low([self.cur[j][0] for j in g.args])
            u=min(free,key=lambda x:(abs(x-mid),x))
            free.remove(u)
            entries.append((i,g,u))
        self.cur={v:q for (v,g,x),q in zip(entries,self.stage(entries),strict=True)}

    def phase(self,ph):
        plan=ph.plan
        for row in plan.rows[1:-1]:self.logic(row)
        def driver(v):return plan.rows[-1][v] if plan.depth else fabric.Gate((v,))
        if not ph.group:
            # Always emit a distinct driver even when two outputs are aliases.
            out=[n for n in self.design.outputs if n not in self.q_lights]
            start=self.fx[-1]+6 if self.ff else 2*max(0,(self.gx//2-len(out))//2)
            tasks=[(self.c.outputs[k],driver(self.c.outputs[k]),start+2*i) for i,k in enumerate(out)]
            if self.ff:
                tasks.extend((self.c.outputs[d],driver(self.c.outputs[d]),self.fx[j])
                              for j,(name,(q,d)) in enumerate(self.ff))
                tasks.extend((clk,driver(clk),self.fx[i]-6) for clk,i,j in self.groups)
            control={len(out)+len(self.ff)+i:'$controller' for i,(clk,_,_) in enumerate(self.groups)
                     if clk==self.clock_id} if self.ff else {}
            land=self.stage(tasks,branches=control)
            self.light_stubs=dict(zip(out,land[:len(out)],strict=True))
            if self.ff:
                for k,(clk,i,j) in enumerate(self.groups):
                    self.controller(land[len(out)+i:len(out)+j],land[len(out)+len(self.ff)+k],i,j)
                self.layer_id+=1
                self.y+=4
                self.stages.append(dict(stage=self.layer_id,y=self.y,axis='X',nets=[k for k,v in self.ff]))
            return
        group=ph.group
        offset=2*max(0,(self.gx-ph.width)//4)
        pinned=None
        if self.anchors:
            from ..pnr.incremental import offset as pinned_offset
            pinned=pinned_offset(group,self.anchors,self.mirror)
            if pinned is not None:offset=pinned
        if self.dense:
            ports=[self.clock_id if k==tile.master.clock else self.c.outputs[tile.inst.inputs[k]]
                   for tile in group for k in tile.master.inputs]
            def position(v):return [self.cur[j][0] for j in driver(v).args]
            offset,lanes=laneplan.choose(group,ph.carry,self.gx,ports,position,self.mirror,pinned=pinned)
        tasks=[];pins=[];x=offset
        for j,tile in enumerate(group):
            tile.at=x
            tile.flip=self.mirror=='mirror' or (self.mirror=='pair' and j%2==1)
            x+=tile.master.size[0]+3
            m=tile.inst
            for local,pos in tile.master.inputs.items():
                v=self.clock_id if local==tile.master.clock else self.c.outputs[m.inputs[local]]
                tasks.append((v,driver(v),tile.x(pos[0])))
                pins.append((tile,local))
        for v in ph.carry:
            tasks.append((v,driver(v),lanes[v] if self.dense else x));x+=2
        points=self.stage(tasks,True,{j:m.inst.path for j,(m,k) in enumerate(pins) if k==m.master.clock})
        h=self.y
        target=h+max(q.master.high[1] for q in group)+4
        boundary={}
        for tile in group:self.install(tile,h)
        for point,(tile,local),(v,g,_) in zip(points[:len(pins)],pins,tasks[:len(pins)],strict=True):
            dst=tile.point(tile.master.inputs[local],h)
            self.tag=self.net(v);self.role='clock' if v in self.clocks else 'z'
            self.route(point,dst,self.role)
        for v,pt in zip(ph.carry,points[len(pins):],strict=True):
            self.tag=self.net(v);self.role='clock' if v in self.clocks else 'z'
            boundary[v]=self.up(pt,target-h,self.role)
        for tile in group:
            for k,q in tile.master.outputs.items():
                name=tile.inst.outputs[k]
                v=self.c.inputs[name]
                self.role='z';self.tag=name
                src=tile.point(q,h)
                delay=self.delay if tile.inst.kind!='rom' and (self.ff or ph.number+2<len(self.phases)) else 0
                if src[2]%2 or delay:src=self.hold_pad(src,delay)
                boundary[v]=self.up(src,target-src[1],'z')
        self.cur=boundary;self.y=target
        self.layer_id+=1
        self.stages.append(dict(stage=self.layer_id,y=target,axis='Z',nets=list(boundary)))

    def hold_pad(self,src,delay):
        x,h,z=src
        n=max(1,(delay+3)//4)
        if (z+n+1)%2:n+=1
        dest=(x,h,z+n+1)
        rem=max(n,delay)
        for i in range(n):
            k=min(4,rem-(n-1-i));rem-=k
            self.diode((x,h,z+1+i),SOUTH,'support_z',delay=k)
        self.solid(dest,'z');self.path(src,dest)
        return dest

    def install(self,tile,h):
        a=tile.master;m=tile.inst
        conv=lambda q:tile.point(q,h)
        base=m.path+'.'
        for q,b in a.blocks.items():
            self.tag=base+a.tags[q]
            self.role=a.classes[q]
            self.put(conv(q),macrogen.rotate(b,mirror=tile.flip))
        for name,reg in a.registers.items():
            self.registers[m.state[name]]={key:conv(x) for key,x in reg.items()}
        for cell in a.cells:
            self.cells.append({**cell,'stage':self.layer_id,'pos':conv(cell['pos']),'instance':m.path})
        for v in a.vias:
            self.vias.append({**v,'stage':self.layer_id,'instance':m.path,
                              'start':conv(v['start']),'end':conv(v['end'])})
        box=die.bounds([conv(a.low),conv(a.high)])
        pins=[{**item,'position':conv(item['position']),'socket':conv(item['socket'])}
              for item in macrogen.pins_of(a)]
        self.instances.append(dict(name=m.path,master=a.spec.name,kind=m.kind,**box,
             orient='MY' if tile.flip else 'R0',depth=m.depth,width=m.width,pins=pins,
             input_nets={k:self.net(self.c.outputs[v]) for k,v in m.inputs.items()}|
                     ({'clk':self.net(self.clock_id)} if m.clock else {}),output_nets=m.outputs))
        if getattr(m,'inferred',False):
            self.instances[-1].update(inferred=True,state_map=m.state)
        self.keepouts.append(box)

    def controller(self,stubs,clock,first,stop):
        """Edge-triggered controller row on the south edge. The transmitting
        repeater is the actual Q and drives both a trapdoor and the shaft.
        Observer shafts are outside all memory keepouts."""
        z=self.return_z
        h=self.y;t=h+4
        self.role='clock';self.tag='CLK.CTRL'
        x=clock[0]
        start=x,h,z-2
        self.solid(start,'clock');self.route(clock,start,'clock')
        self.wall_torch((x,h,z-1),SOUTH)
        self.diode((x,h,z),SOUTH,'support_clock')
        self.diode((x+1,h,z-2),EAST,'support_clock')
        self.solid((x+2,h,z-2),'clock')
        for k in (z-1,z):self.diode((x+2,h,k),SOUTH,'support_clock',delay=4)
        self.solid((x+2,h,z+1),'clock')
        self.diode((x+1,h,z+1),WEST,'support_clock')
        self.solid((x,h,z+1),'clock')
        self.put((x,h+1,z+1),TORCH)
        launch=x,h+2,z+1
        end=self.fx[stop-1]+2,h+2,z+1
        self.solid(launch,'clock');self.solid(end,'clock')
        self.route(launch,end,'clock')
        for i,((name,(qn,dn)),stub) in enumerate(zip(self.ff[first:stop],stubs,strict=True)):
            x=self.fx[first+i]
            self.tag='CLK.CTRL';self.role='clock'
            self.put((x+2,t-1,z+1),TORCH)
            self.solid((x+2,t,z+1),'clock')
            lock=x+1,t,z+1
            self.diode(lock,WEST,'support_clock')
            self.tag='FF.'+name;self.role='register'
            entry=x,h,z
            self.solid(entry,'register')
            self.route(stub,entry,'register')
            d=self.up(entry,4,'register')
            q=x,t,z+1
            self.diode(q,SOUTH,'support_register')
            self.registers[name]=dict(q=q,d=d,slave=q,lock=lock)
            self.cells.append(dict(id=self.c.inputs[qn],stage=self.layer_id+1,pos=q,kind='REG',
                                   pins=[self.c.outputs[dn]],bypass=False))
            self.role='return'
            b=self.base-4
            if self.return_path=='wall':
                # The trapdoor is directly driven by Q. When it opens, the
                # central post is propagated down a straight, braced wall.
                door=x,t,z+2
                self.put(door,'iron_trapdoor[half=bottom,facing=north]')
                for y in range(b+2,t+1):
                    for side in (-1,1):self.solid((x+side,y,z+3),'spine')
                    self.put((x,y,z+3),self.palette['return']+'[east=low,west=low,up=false]')
                self.put((x,b+1,z+3),'observer[facing=up]')
            else:
                self.solid((x,t,z+2),'register')
                door=x,t,z+3
                self.put(door,'iron_trapdoor[half=bottom,facing=south]')
                for y in range(b+1,t):self.put((x,y,z+3),'observer[facing=up]')
            receiver=x,b,z+3
            self.put(receiver,'waxed_copper_bulb')
            self.diode((x,b,z+2),NORTH,'support_register',True)
            self.diode((x,b,z+1),NORTH,'support_register')
            bottom=x,b,z
            self.solid(bottom,'register')
            self.up(bottom,4,'register')
            self.events.append(dict(kind=self.return_path,state=name,source=door,receiver=receiver,destination=bottom))
            self.path(q,(x,t,z+2),(x,t,z+3),receiver,bottom,(x,self.base,z),net=name)

    def finish(self):
        self.refresh()
        self.core=die.bounds(self.blocks)
        low,high=self.low[2],self.high[2]
        if self.sample:
            low=feedback.fork(self,low)
            self.refresh()
            high=self.high[2]
        elif self.half:
            x,y,z=self.input_stubs[self.clock]
            origin=x,self.base-8,low-6
            ring(self,*origin,None,self.half,north=True,max_span=self.gx-x-1 if self.dense else None)
            self.role='clock';self.tag=self.clock
            contact=self.up(origin,8,'clock')
            self.route(contact,(x,y,z),'clock')
            low-=7
        for name in [*self.design.inputs,*([self.clock] if self.clock else [])]:
            if self.half and name==self.clock:continue
            x,y,z=self.input_stubs[name]
            target=x,y,z
            if self.c.inputs.get(name) in self.lower_controls:
                y=self.oscillator['run'][1]
            pin=x,y,low-3
            sock=x,y,low-2
            self.tag=name;self.role='pad_in'
            self.put(pin,'lever[face=wall,facing=north]')
            self.inputs[name]=pin
            self.solid(sock,'clock' if name==self.clock else 'input')
            start=sock
            if y!=target[1]:
                turn=(x,y,low+1)
                self.solid(turn,'input')
                self.route(sock,turn,'input')
                start=self.up(turn,target[1]-y,'input')
            self.route(start,target,'clock' if name==self.clock else 'input')
            self.path(pin,sock)
            pad(self,name,'clock' if name==self.clock else 'input',pin,sock,'north')
        for name,s in self.light_stubs.items():
            self.tag=name;self.role='pad_out'
            lamp=s[0],s[1],high+3
            self.put(lamp,LAMP)
            self.route(s,lamp,'z')
            self.outputs[name]=lamp
            pad(self,name,'output',lamp,lamp,'south')
        for name,s in self.q_lights.items():
            self.tag=name;self.role='pad_out'
            lamp=s[0],s[1],low-3
            self.put(lamp,LAMP)
            self.route(s,lamp,'register')
            self.outputs[name]=lamp
            pad(self,name,'output',lamp,lamp,'north')
        self.inputs={n:self.inputs[n] for n in [*self.design.inputs,*([self.clock] if self.clock else [])]}
        self.outputs={n:self.outputs[n] for n in self.design.outputs}
        self.refresh()
        self.depth=self.layer_id
        self.top=self.y


def build(design,masters,pdk,*,mode='factor',mirror='pair',base=68,max_banks=0,order='normal',half=0,dense=True,mapped=None,prebalance=True,return_path='column',anchors=None):
    delay=0;commit_delay=64;extensions=Counter();best=None;tries=0
    for attempt in range(9):
        p=Assembly(design,masters,pdk,mode=mode,base=base,mirror=mirror,max_banks=max_banks,order=order,delay=delay,half=half,dense=dense,commit_delay=commit_delay,extensions=dict(extensions),mapped=mapped,return_path=return_path,anchors=anchors)
        try:
            # Solve the actual private clock segments before deciding where
            # data needs hold buffers. An untuned clock can create hundreds
            # of ticks of false hold debt on every read output.
            if prebalance and dense and design.clock and p.memories['banks']+int(bool(design.registers))>1:
                from .wordcells import clock_branches
                deps,sources=clock_branches(vars(p),p.blocks)
                _tune_branches(p,deps,sources)
                if tries<3 and _extend_branches(p,sources,extensions):
                    tries+=1
                    continue
                phy=lvs.extract(vars(p),p.blocks)
            else:
                phy=lvs.extract(vars(p),p.blocks)
                if design.clock:phy=balance_clocks(p,phy)
        except lvs.RuleError as exc:
            if exc.info['rule']=='RAM.PRELOAD':
                commit_delay+=10-int(exc.info['reason'].split()[2])
                continue
            if exc.info['rule']!='RAM.HOLD':raise
            margin=int(exc.info['reason'].split()[2])
            delay+=4-margin
            continue
        p.pad_result=padcheck.verify(vars(p),phy)
        tree=phy.stats['cts']
        skew=tree.get('commit_skew_rt',tree.get('bank_skew_rt',0))
        choice=skew,p.area,len(p.blocks)
        if best is None or choice<best[0]:best=choice,p,phy
        if not dense or not skew or tries>=3:break
        sources=[s for s in tree['pulse_sources'] if s['position']!=tree.get('sample_source')]
        _extend_branches(p,sources,extensions)
        tries+=1
    if best:return best[1:]
    raise ValueError('unable to close interbank write timing')


def _extend_branches(p,sources,extensions):
    target=max(s['open_rt'] for s in sources)
    changed=False
    for source in sources:
        delta=target-source['open_rt']
        if delta<=0:continue
        q=source['position']
        branch=next((i['name'] for i in p.instances
                     if all(a<=v<=b for a,v,b in zip(i['low'],q,i['high']))),'$controller')
        extensions[branch]+=max(1,(delta+3)//4)
        changed=True
    return changed


def balance_clocks(p,result):
    """Tune private, pre-detector branches only. Shared trunks, both arms
    of every one-shot and the interior of each hard macro stay unchanged."""
    sources=result.stats['cts'].get('pulse_sources',[])
    if p.sample:
        early=tuple(result.stats['cts']['sample_source'])
        sources=[s for s in sources if tuple(s['position'])!=early]
    if len(sources)<2:return result
    _tune_branches(p,result.deps,[dict(s) for s in sources])
    return lvs.extract(vars(p),p.blocks)


def _tune_branches(p,deps,sources):
    def ancestors(q):
        seen=set()
        while q not in seen:
            seen.add(q)
            v=deps[q]
            if len(v)!=1:break
            q=v[0]
        return seen
    branches=[]
    for item in sources:
        pulse=tuple(item['position'])
        a,b=deps[pulse]
        common=ancestors(a)&ancestors(b)
        branches.append(common)
    counts=Counter(q for branch in branches for q in branch)
    goal=max(m['open_rt'] for m in sources)
    for item,available in zip(sources,branches,strict=True):
        extra=goal-item['open_rt']
        for point in sorted(available,key=lambda q:(-q[1],q[2],q[0])):
            if extra<=0:break
            if counts[point]!=1 or not p.blocks[point].startswith('repeater'):continue
            if p.classes[point]!='clock' or any(
                all(a<=i<=b for a,i,b in zip(box['low'],point,box['high'])) for box in p.keepouts
            ):continue
            block=p.blocks[point]
            _,props=lvs.parse(block)
            delay=int(props.get('delay',1))
            change=min(extra,4-delay)
            if change:
                p.blocks[point]=block.replace('delay='+str(delay),'delay='+str(delay+change))
                extra-=change
                item['open_rt']+=change
