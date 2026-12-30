"""Materialize independent vertical, branched and planar strong-power routes.

Each pin is bound to the elevation of its actual driver. Through columns
are reserved before local conductors. The level protocol remains valid on
combinational nets with multiple transitions.
"""
from __future__ import annotations
from dataclasses import dataclass
from math import prod
from .layout import DIR,LAMP,TORCH

FACE={(dx,dz):f for f,(dx,dy,dz) in DIR.items()}
WALL={(dx,dz):f for f,(dx,dy,dz) in DIR.items() for dx,dz in [(-dx,-dz)]}


def add(p,dx=0,dy=0,dz=0):
    return p[0]+dx,p[1]+dy,p[2]+dz


@dataclass(frozen=True, slots=True)
class Track:
    """A local basis in block units on a physical drive or collector plane."""
    lane: int
    y: int
    along_z: bool

    def at(self, u, dy=0):
        return (self.lane, self.y + dy, u) if self.along_z else (u, self.y + dy, self.lane)

    def direction(self, step):
        return (0, step) if self.along_z else (step, 0)

    @property
    def material(self):
        return "z" if self.along_z else "x"


def deck_levels(plan, base, gaps):
    """Index the physical contacts independently from the depth of each cone."""
    y = base
    for d, row in enumerate(plan.rows):
        if d:
            y += 4 + gaps.get(d - 1, 0)
        yield dict(stage=d, y=y, axis="Z" if d % 2 else "X", nets=list(row))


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
        self.stages=list(deck_levels(plan, base, self.gaps))
        self.top=self.stages[-1]["y"]
        if self.top>pdk['max_y']:raise ValueError(f'{self.depth} stages exceed build height')
        self.frontier={}
        self.pins={}
        self.events=[]
        self.sources()
        self.emit_deck()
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
        if hasattr(placement, "mesh"):
            self.local_routes = dict(folding=plan.folding, topology="mesh",
                                     routed_arcs=len(placement.mesh))
        elif self.packed and hasattr(plan.c, 'physical_groups'):
            from .free_route import route
            self.local_routes = route(self)
            if getattr(plan, "folded_routes", False):
                self.local_routes["folding"] = plan.folding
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
            d=getattr(self.plan,"state_layers",{}).get(v,0)
            self.solid((2*self.pack.spans[d,v].launch,self.stages[d]["y"] if d else self.base,
                        2*self.pack.coord[d,v]),'register')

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

    def _shaft(self, parent, child, track, pin):
        """An odd chain of upward inversions ends at the collecting OR."""
        start_y = self.stages[parent[0]]["y"]
        end_y = track.y - 2
        if end_y <= start_y or (end_y - start_y) % 4 != 2:
            raise ValueError(f"invalid signal polarity between {parent} and {child}")
        if self.stages[parent[0]]["axis"] == self.stages[child[0]]["axis"]:
            raise ValueError(f"parallel contacts cannot share an intersection: {parent}, {child}")
        x, _, z = track.at(pin)
        self.role = "join"
        for y in range(start_y + 1, end_y, 2):
            self.put((x, y, z), TORCH)
            if y + 1 < end_y:
                self.solid((x, y + 1, z), "join")
        via = dict(stage=child[0], src=parent[1], dst=child[1], kind="vertical_inverter",
                   start=(x, start_y, z), end=(x, end_y, z))
        if child[0] != parent[0] + 1:
            via.update(kind="level_column", source_stage=parent[0], inverters=(end_y-start_y)//2)
        self.vias.append(via)

    def _arms(self, key, track, origin, contacts, outgoing):
        """Join independently verified contacts to a single on-deck launch."""
        dy = 0 if outgoing else -2
        self.role = track.material if outgoing else "join"
        branch = getattr(self.pack, "jogs", {}).get((key, int(outgoing)))
        points = [origin, *contacts]
        for u in range(min(points), max(points) + 1):
            if outgoing and u == origin:
                continue
            if branch and 2*branch[0][0] < u < 2*branch[-1][0]:
                continue
            if u % 2:
                sign = 1 if (u > origin) == outgoing else -1
                self.diode(track.at(u, dy), track.direction(sign))
            else:
                self.solid(track.at(u, dy), "join" if not outgoing and u in contacts
                           else track.material)
        if branch:
            from .local_jog import emit
            emit(self, key, int(outgoing), branch, track.y + dy)

    def _collector(self, key, track, gate, pins, output):
        d, n = key
        span = self.pack.spans[key]
        c, s = 2 * span.collect, 2 * span.launch
        self._arms(key, track, c, pins, False)
        self.role = "gate"
        if gate.inv:
            step = span.step
            self.wall_torch(track.at(c + step, -2), track.direction(step))
            self.solid(track.at(c + step, -1), "gate")
            self.wall_torch(track.at(s, -1), track.direction(step))
        else:
            self.put(track.at(s, -1), TORCH)
        if output:
            self.role = "output"
            if self.distributed_io:
                self.solid(track.at(s), "gate")
            else:
                self.put(track.at(s), LAMP)
            self.pins[n] = track.at(s)
        else:
            self.solid(track.at(s), "gate" if len(pins) > 1 else track.material)
        self.cells.append(dict(stage=d, id=n, pins=gate.args, kind=gate.kind,
                               pos=track.at(s, -1), bypass=gate.args == (n,)))

    def emit_deck(self):
        """Commit through columns before a local conductor can consume their space."""
        pack = self.pack
        if hasattr(pack, "mesh"):
            from .mesh_route import emit
            emit(self)
            return
        outputs = set(self.plan.c.outputs.values())
        routes = []
        for stage, row in zip(self.stages, self.plan.rows, strict=True):
            d = stage["stage"]
            for n, gate in row.items():
                key = (d, n)
                track = Track(2*pack.coord[key], stage["y"], stage["axis"] == "Z")
                pins = tuple(2*pack.coord[k] for k in pack.sources[key])
                if gate:
                    self.tag = f"L{d}.{n}"
                    for parent, pin in zip(pack.sources[key], pins, strict=True):
                        self._shaft(parent, key, track, pin)
                routes.append((key, track, gate, pins))
        for key, track, gate, pins in routes:
            d, n = key
            self.tag = f"L{d}.{n}"
            output = d == self.depth and n in outputs
            if gate:
                self._collector(key, track, gate, pins, output)
            sinks = [2*pack.coord[k] for k in pack.sinks[key]]
            if key in pack.left:
                sinks.append(2*pack.left[key])
            self._arms(key, track, 2*pack.spans[key].launch, sinks, True)
            if not d and output:
                self.role = "output"
                self.diode(track.at(1), track.direction(1))
                self.put(track.at(2), LAMP)
                self.pins[n] = track.at(2)

    def bank(self):
        from ..synth.registers import close,columns
        if self.packed:columns(self)
        else:close(self)
