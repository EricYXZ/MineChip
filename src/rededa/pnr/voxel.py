"""Physical generator for a powder-free, orthogonal, strong-power fabric."""
from __future__ import annotations
from math import prod
from .layout import DIR,LAMP,TORCH

FACE={(dx,dz):f for f,(dx,dy,dz) in DIR.items()}
WALL={(dx,dz):f for f,(dx,dy,dz) in DIR.items() for dx,dz in [(-dx,-dz)]}


def add(p,dx=0,dy=0,dz=0):
    return p[0]+dx,p[1]+dy,p[2]+dz


class Chip:
    """Only physical primitives are written here. Each voxel has a unique owner."""
    # Hard-macro and display geometries also use sources() without a routed core.
    input_span = clock_link = None

    def __init__(self,placement,pdk,io='local',base=64,half_rt=150,*,input_span=None,clock_link=None):
        self.pdk=pdk
        self.palette=pdk['palette']
        self.base=base
        self.io=io
        self.input_span=input_span
        self.clock_link=clock_link
        self.plan=plan=placement.plan
        self.pack=placement
        self.distributed_io=bool(getattr(placement,'distributed_io',False))
        self.packed=hasattr(placement,'sites') and not getattr(placement,'edge_contacts',False)
        self.front=getattr(placement,'front',False)
        self.half_rt=half_rt
        self.pads=[]
        self.oscillator=None
        self.die=None
        if self.packed and io=='rail':
            raise ValueError('use local terminals on folded grids')
        self.blocks={};self.tags={};self.classes={}
        self.inputs={};self.outputs={};self.registers={}
        self.cells=[];self.vias=[];self.stages=[]
        self.tag='IO';self.role='input'
        self.panel=False
        self.clock=plan.c.clock
        if hasattr(placement,'lower_pins'):
            from .near_place import bank_floor, ingress_drop
            placement.switch_level=base-ingress_drop(placement)
            # Every bank must see a positive-phase tap above the shared root.
            placement.clock_root_y=base+bank_floor(placement)-4
        self.depth=plan.depth
        self.shelf=min(plan.returns.values(),default=plan.depth)
        self.gaps=dict.fromkeys(sorted(set(plan.returns.values())),4)
        if getattr(plan.c,'partition',None):
            from .clustered import clearances
            self.gaps=clearances(plan)
        self.top=base+4*plan.depth+sum(self.gaps.values())
        if self.top>pdk['max_y']:raise ValueError(f'{self.depth} stages exceed build height')
        self.frontier={}
        self.pins={}
        self.events=[]
        self.sources()
        for d,row in enumerate(plan.rows):
            extra=sum(gap for shelf,gap in self.gaps.items() if d>shelf)
            self.stages.append(dict(stage=d,y=base+4*d+extra,axis='Z' if d%2 else 'X',nets=list(row)))
            self.layer(d,row)
        if self.clock:
            self.bank()
            self.registers={k:self.registers[k] for k in plan.c.state}
            if getattr(plan.c,'program',None):
                from .program_bus import attach
                attach(self)
        if self.front:
            from .clocktree import pins
            pins(self)
        if not self.front and self.io in ('pads','rail'):
            from .breakout import attach
            attach(self)
        else:self.outputs={name:self.pins[v] for name,v in plan.c.outputs.items()}
        self.inputs={name:self.inputs[name] for name in [*plan.c.inputs,*([self.clock] if self.clock else [])]}
        if hasattr(placement,'lower_pins'):
            from .near_emit import attach as attach_banks
            attach_banks(self)
        if self.packed and hasattr(plan.c, 'physical_groups'):
            from .free_route import route
            self.local_routes = route(self)
        self.refresh()

    def refresh(self):
        box=list(zip(*self.blocks))
        self.low=tuple(min(a) for a in box)
        self.high=tuple(max(a) for a in box)
        self.size=[h-a+1 for h,a in zip(self.high,self.low)]
        self.area=self.size[0]*self.size[2]
        self.volume=prod(self.size)
        if self.low[1]<self.pdk['min_y'] or self.high[1]>self.pdk['max_y']:
            raise ValueError(f'build height {self.low[1]}..{self.high[1]}')

    def put(self,p,b):
        if p in self.blocks:
            raise ValueError(f'collision {p} {b} ({self.tag}) vs {self.blocks[p]} ({self.tags[p]})')
        self.blocks[p]=b;self.tags[p]=self.tag;self.classes[p]=self.role

    def solid(self,p,role):
        self.put(p,self.palette[role])

    def diode(self,p,d,material=None,comparator=False,delay=1):
        below=add(p,dy=-1)
        if below not in self.blocks:
            self.solid(below,material or ('support_x' if d[0] else 'support_z'))
        elif self.blocks[below]!=self.palette['gate']:
            raise ValueError(f'invalid elevated diode {p} over {self.blocks[below]}')
        if comparator:
            self.put(p,f'comparator[mode=compare,facing={FACE[d]}]')
        else:
            self.put(p,f'repeater[delay={delay},facing={FACE[d]}]')

    def wall_torch(self,p,d):
        self.put(p,'redstone_wall_torch[facing='+WALL[d]+']')

    def sources(self):
        c=self.plan.c
        for name,v in c.inputs.items():
            z=2*self.pack.coord[0,v]
            self.tag='IN.'+name
            self.role='input'
            root=2*self.pack.spans[0,v].launch,self.base,z
            self.solid(root,'input')
            if self.clock and self.input_span is not None:
                # Pass underneath the neighboring wall returns and their
                # output pickup torches. Restore the level with two inverters.
                root=add(root,dy=-4)
                self.solid(root,'input')
                self.put(add(root,dy=1),TORCH)
                self.solid(add(root,dy=2),'input')
                self.put(add(root,dy=3),TORCH)
                from ..pnr.fastline import data_offset
                offset=data_offset(self.clock,self.input_span)
                if offset:
                    from .clocktree import straight
                    landing=add(root,dx=-offset)
                    self.solid(landing,'input')
                    straight(self,landing,root,'input','support_io')
                    root=landing
            if self.front or self.io=='pads':
                continue
            if self.packed:
                p=add(root,dy=-1)
                self.put(p,'lever[face=ceiling,facing=west]')
                self.inputs[name]=p
            elif self.io=='rail':
                if self.input_span is not None:
                    from ..pnr.fastline import route
                    route(self,root,name,self.input_span)
                else:self.rail(root,name)
            else:
                p=add(root,-1)
                self.put(p,'lever[face=wall,facing=west]')
                self.inputs[name]=p
        for name,v in getattr(c,'program_pins',{}).items():
            self.tag='ROM.'+name
            self.role='input'
            self.solid((2*self.pack.spans[0,v].launch,self.base,2*self.pack.coord[0,v]),'input')
        for name,v in getattr(c,'read_pins',{}).items():
            self.tag='READ.'+name
            self.role='input'
            self.solid((2*self.pack.spans[0,v].launch,self.base,2*self.pack.coord[0,v]),'input')
        for v,value in c.ties.items():
            z=2*self.pack.coord[0,v]
            p=2*self.pack.spans[0,v].launch,self.base,z
            self.tag=f'TIE{value}'
            self.solid(p,'constant'+str(value))
            if value:
                self.solid(add(p,dy=-2),'constant0')
                self.put(add(p,dy=-1),TORCH)
        for name,v in c.state.items():
            self.tag='FF.'+name
            self.role='register'
            self.solid((2*self.pack.spans[0,v].launch,self.base,2*self.pack.coord[0,v]),'register')

    def rail(self,root,name):
        # A level-coded switch is far enough from the observer for straight
        # rail updates to be useful. Only the external dwell-time domain may
        # drive this edge receiver. Never put it on a glitching logic net.
        x,y,z=root
        self.diode((-1,y,z),(1,0),'support_io',True)
        self.put((-2,y,z),'waxed_copper_bulb')
        self.put((-2,y-1,z),'observer[facing=down]')
        for j in range(-10,-1):
            self.solid((j,y-3,z),'support_io')
            self.put((j,y-2,z),'powered_rail[shape=east_west]')
        self.solid((-11,y-2,z),'input')
        p=-12,y-2,z
        self.put(p,'lever[face=wall,facing=west]')
        from .clocktree import pad
        pad(self,name,'input',p,(-11,y-2,z))
        self.inputs[name]=p
        self.events.append(dict(kind='rail',source=p,destination=root,receiver=(-2,y,z)))

    def layer(self,d,row):
        pack=self.pack
        y=self.stages[d]['y']
        gap=self.gaps.get(d-1,0)
        outs=set(self.plan.c.outputs.values())
        axis='z' if d%2 else 'x'
        jogs=getattr(pack,'jogs',{})
        if jogs:
            from .local_jog import emit as emit_jog
        for n,gate in row.items():
            k=d,n
            a=2*pack.coord[k]
            span=pack.spans[k]
            def pt(u,h=0):
                return (a,y+h,u) if d%2 else (u,y+h,a)
            def direction(step):
                return (0,step) if d%2 else (step,0)
            self.tag=f'L{d}.{n}'
            self.role=axis
            pins=[2*pack.coord[t] for t in pack.sources[k]]
            sinks=[2*pack.coord[t] for t in pack.sinks[k]]
            if k in pack.left:sinks.append(2*pack.left[k])
            c=2*span.collect
            s=2*span.launch
            if gate:
                self.role='join'
                for v,u in zip(gate.args,pins,strict=True):
                    # Two extra inverters cross an intermediate register
                    # plane without changing the logic level or the state cut.
                    for off in range(-4-gap,-4,2):
                        self.put(pt(u,off+1),TORCH)
                        self.solid(pt(u,off+2),'join')
                    self.put(pt(u,-3),TORCH)
                    self.vias.append(dict(stage=d,src=v,dst=n,kind='vertical_inverter',
                                      start=pt(u,-4-gap),end=pt(u,-2)))
                branch=jogs.get((k,0))
                for u in range(min([c,*pins]),max([c,*pins])+1):
                    if branch and 2*branch[0][0]<u<2*branch[-1][0]:continue
                    if u%2:
                        self.diode(pt(u,-2),direction(1 if u<c else -1))
                    else:
                        self.solid(pt(u,-2),'join' if u in pins else axis)
                if branch:emit_jog(self,k,0,branch,y-2)
                self.role='gate'
                if gate.inv:
                    step=span.step
                    self.wall_torch(pt(c+step,-2),direction(step))
                    self.solid(pt(c+step,-1),'gate')
                    self.wall_torch(pt(s,-1),direction(step))
                else:
                    self.put(pt(s,-1),TORCH)
                if d==self.depth and n in outs:
                    self.role='output'
                    if self.distributed_io:
                        self.solid(pt(s),'gate')
                    else:
                        self.put(pt(s),LAMP)
                    self.pins[n]=pt(s)
                else:
                    self.solid(pt(s),'gate' if len(pins)>1 else axis)
                self.cells.append(dict(stage=d,id=n,pins=gate.args,kind=gate.kind,
                                       pos=pt(s,-1),bypass=(gate.args==(n,))))
            self.role=axis
            branch=jogs.get((k,1))
            for u in range(min([s,*sinks]),max([s,*sinks])+1):
                if u==s:continue
                if branch and 2*branch[0][0]<u<2*branch[-1][0]:continue
                if u%2:
                    self.diode(pt(u),direction(1 if u>s else -1))
                else:self.solid(pt(u),axis)
            if branch:emit_jog(self,k,1,branch,y)
            if not d and not self.depth and n in outs:
                self.role='output'
                self.diode(pt(1),direction(1))
                self.put(pt(2),LAMP)
                self.pins[n]=pt(2)

    def bank(self):
        from ..synth.registers import close,columns
        if self.packed:columns(self)
        else:close(self)
