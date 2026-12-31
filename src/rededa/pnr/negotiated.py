"""Allocate a fixed launch grid and validate the negotiated global routes.

The native solver supplies a legal contact skeleton. Final local trees use
the placed voxel occupancy, including clock and storage keepouts.
"""
from __future__ import annotations
import math
from collections import defaultdict
from statistics import median_low
from ..synth.packing import RouteGeometry,Span
from ..synth.fabric import Gate,Plan


def pad(p:Plan,k=1):
    """Add symmetric landing stages where several registers share a row."""
    if not k:return p
    if getattr(p, "direct_schedule", False):
        from .clustered import landings
        return landings(p, k)
    c=p.c
    first=[{v:Gate((v,)) for v in p.rows[0] if p.uses.get(v) or v in c.terminals} for _ in range(k)]
    from ..synth.word_gate import anchors
    enable=anchors(c)
    early={c.next[name] for name in p.returns}
    early.update(enable[name] for name in p.returns if name in enable)
    last=[{v:Gate((v,)) for v in c.terminals if v not in early} for _ in range(k)]
    rows=[p.rows[0],*first,*p.rows[1:],*last]
    if early:
        rows=[row.copy() for row in rows]
        for name,level in p.returns.items():
            pins=[c.next[name]]
            if name in enable:pins.append(enable[name])
            for v in pins:
                for d in range(level+k+1,level+2*k+1):
                    if v in rows[d]:
                        raise ValueError('interior landing still drives another layer')
                    rows[d][v]=Gate((v,))
    return Plan(c,rows,p.level,p.uses,banked=p.banked,compact=p.compact,input_pad=p.input_pad+k,
                returns={name:d+2*k for name,d in p.returns.items()})


def prepare_plan(p, padding=1, lamp_panel=None):
    """Replayable landing and distribution pass shared with layout analysis."""
    if getattr(p, "direct_schedule", False):
        from .clustered import landings
        if not lamp_panel:
            return landings(p, padding)
        p = landings(p, adjacent=True)
    elif (getattr(p, "folded", False) and p.banked and p.compact and p.c.next
          and not lamp_panel and not getattr(p.c, "partition", None)):
        from .clustered import compute_mesh
        return compute_mesh(p, padding)
    plan=pad(p,padding) if p.c.next else p
    if p.banked or lamp_panel == "16x16":
        from .panel_distribution import distribute
        plan=distribute(plan,limit=8 if p.banked else 16)
    if getattr(p, "folded", False) and not lamp_panel:
        # Replication runs against the logical layers.  Only afterwards can
        # a run of unused crossings become a single reserved vertical link.
        from .clustered import compress
        plan = compress(plan)
    return plan


class Congested(ValueError):
    pass


class Packed(RouteGeometry):
    def __init__(self,p,nx,nz,columns=0,*,seed=17,iters=200,padding=1,permutation=None,diagnose=False,escape=0,spread=False,front=False,checkpoint=None,lamp_panel=None,pinout=None,edge_rows=None):
        if nx<2 or nz<2:raise ValueError('insufficient grid')
        self.plan=plan=prepare_plan(p,padding,lamp_panel)
        self.columns=columns
        self.front=front
        self.lamp_panel=lamp_panel
        self.grid=(nx,nz)
        self.seed=seed;self.diagnose=diagnose
        self.keys=[(d,n) for d,row in enumerate(plan.rows) for n in row]
        self.sparse = bool(getattr(plan, "folded", False))
        if self.sparse:
            from .mesh_route import predecessors
            self.sources = predecessors(plan)
        else:
            self.sources={k:tuple((k[0]-1,u) for u in g.args) if g else ()
                          for k in self.keys for g in (plan.rows[k[0]][k[1]],)}
        self.sinks=defaultdict(list)
        for k in self.keys:
            for v in self.sources[k]:self.sinks[v].append(k)
        self.left={}
        self.fixed={}
        self.sites={}
        self.turn={}
        # Register tile is 8 x 4 blocks. Q return riser and D riser are
        # separated by two grid units. Unused external inputs still get pins.
        self.edge_contacts = edge_rows is not None
        direct_socket = (not lamp_panel and not checkpoint and not pinout
                         and (getattr(plan.c, "program", None) or {}).get("direct"))
        if self.edge_contacts:
            if columns or padding or front or pinout or plan.returns or getattr(plan.c, "write_enable", {}):
                raise ValueError("incompatible bank options for fixed perimeter contacts")
            if (set(edge_rows) != set(plan.rows[0]) or len(set(edge_rows.values())) != len(edge_rows)
                    or any(type(z) is not int or not 0 <= z < nz for z in edge_rows.values())):
                raise ValueError("invalid west-edge source rows")
            for v, z in edge_rows.items():
                self.fixed[0, v], self.left[0, v] = z, 0
            for j, v in enumerate(plan.c.next.values()):
                if 2 * j >= nz or (plan.depth, v) in self.fixed:
                    raise ValueError("invalid west-edge return rows")
                self.fixed[plan.depth, v], self.left[plan.depth, v] = 2 * j, 0
        elif plan.c.next and not direct_socket:
            from ..synth.word_gate import pitch
            spacing = pitch(plan.c) // 2 if p.compact and hasattr(plan.c, 'partition') else 4
            if not columns or (columns-1)*spacing+4>nx or math.ceil(len(plan.c.state)/columns)*2>nz:
                raise ValueError('bank exceeds grid')
            names=permutation or list(plan.c.state)
            if sorted(names)!=sorted(plan.c.state):raise ValueError('register permutation')
            locations=None
            if p.compact and hasattr(plan.c,'partition'):
                from .near_place import sites as cluster_sites
                locations=cluster_sites(plan.c,(nx,nz,columns))
            elif p.compact and not checkpoint and not front:
                from .compact_schedule import sites
                locations=sites(names,columns,nx,nz,enable=bool(getattr(plan.c,'write_enable',{})))
                if getattr(plan.c, "word_strips", None):
                    from .gated_word import arrange
                    names,locations=arrange(plan.c,(nx,nz,columns),names,locations)
            from ..synth.word_gate import anchors, control_offset, data_offset
            controls=anchors(plan.c)
            for j,name in enumerate(names):
                col,row=j%columns,j//columns
                x=4*col;z=2*row
                if spread:
                    x+=round((nx-4*columns)*col/max(columns-1,1))
                    z+=round((nz-2*math.ceil(len(names)/columns))*row/max(math.ceil(len(names)/columns)-1,1))
                if locations is not None:x,z=locations[0][col],locations[1][row]
                q=plan.c.state[name]
                a,b=(getattr(plan,"state_layers",{}).get(q,0),q),(plan.end(name),plan.c.next[name])
                self.fixed[a]=self.fixed[b]=z
                self.left[a]=x+2
                self.left[b]=x+data_offset(plan.c,name)//2
                self.sites[name]=(x*2,z*2)
                if name in controls:
                    k = plan.end(name), controls[name]
                    if not checkpoint and z + 2 >= nz:
                        raise ValueError("write-enable landing outside the fixed register grid")
                    self.fixed[k], self.left[k] = z + 2, x + control_offset(plan.c)//2
            if not checkpoint and getattr(plan.c, "word_strips", None):
                from .gated_word import validate
                validate(plan.c,self.sites)
        if front:
            if not plan.c.clock or columns!=1 or spread:raise ValueError('front bank requires a single regular column')
            for j,v in enumerate(plan.c.inputs.values()):
                if 2*j+1>=nz:raise ValueError('insufficient front IO slots')
                self.fixed[0,v]=2*j+1
                self.left[0,v]=0
        if lamp_panel and (not checkpoint or pinout):
            from .pixel_panel import switch_sites
            switch_sites(self,nx,nz)
        if direct_socket:
            from .program_bus import standalone_sites
            standalone_sites(self)
        if pinout:
            pinout(self)
        self.table={k:i for i,k in enumerate(self.keys)}
        self.escape=escape
        if checkpoint is not None:
            from .checkpoint import restore
            restore(self,checkpoint)
        else:
            self.route(iters)
        if not diagnose:self.validate()

    def route(self, iters):
        from .compact_route import route
        route(self, iters)

    def span(self,k):
        if k[0]:
            s=super().span(k)
            if s.step:return s
            ins=[self.coord[v] for v in self.sources[k]]
            outs=[self.coord[v] for v in self.sinks[k]]
            if k in self.left:outs.append(self.left[k])
            if outs:
                v=max(min(ins),min(max(ins),median_low(outs)))
            else:v=(min(ins)+max(ins))//2
            return Span(s.lo,s.hi,v,v)
        out=[self.coord[v] for v in self.sinks[k]]
        if k in self.left:out.append(self.left[k])
        if not out:return Span(0,-1,0,0)
        s=self.left.get(k,median_low(out))
        return Span(min(out),max(out),s,s)

    def validate(self):
        if hasattr(self, "mesh"):
            from .mesh_route import validate
            return validate(self)
        if getattr(self, "sparse", False):
            raise ValueError("folded routes require a complete physical mesh")
        if getattr(self, 'jogs', None):
            from .local_jog import verify
            return verify(self)
        used={}
        for (d,n),s in self.spans.items():
            k=d,n
            lane=self.coord[k]
            a=[self.coord[v] for v in self.sources[k]]+[s.launch]
            b=[self.coord[v] for v in self.sinks[k]]+[s.launch]
            if k in self.left:b.append(self.left[k])
            if s.lo<0 or abs(s.step)>1:
                raise ValueError(f'invalid exit {k} {s}')
            for sub,interval in enumerate((a if d else [],b)):
                if not interval:continue
                for t in range(min(interval),max(interval)+1):
                    p=(d,sub,lane,t)
                    if p in used:
                        raise ValueError(f'overlap {p}: {k} {used[p]}')
                    used[p]=k

    def place_unused(self):
        nx,nz=self.grid
        # A genuine terminal for any unused pin, outside occupied intervals.
        taken={(self.coord[k],x) for k,r in self.spans.items() if k[0]==0 for x in range(r.lo,r.hi+1)}
        # Fill the least used rows first to bound the number of I/O shelves.
        loads=defaultdict(int)
        for v in self.plan.c.inputs.values():
            if self.spans[0,v].hi>=0:loads[self.coord[0,v]]+=1
        def holes(z):
            return (x for x in range(nx) if (z,x) not in taken)
        free={z:holes(z) for z in range(nz)}
        for k,s in self.spans.items():
            if s.hi<0:
                while free:
                    z=min(free,key=lambda i:(loads[i],i))
                    x=next(free[z],None)
                    if x is not None:break
                    del free[z]
                else:raise Congested('no free terminal slots')
                loads[z]+=1
                self.coord[k]=z;self.spans[k]=Span(x,x,x,x)
