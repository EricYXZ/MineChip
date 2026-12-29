"""Pitch-two folded rows with a negotiated-congestion detailed router.

The solver chooses scalar tracks, not paths through every voxel. A changed
track ripples only to its projections on the immediately neighboring layers.
The Python validator recomputes all intervals independently of the solver.
"""
from __future__ import annotations
import math
import subprocess
from minechip.paths import ROOT
from ..synth.toolchain import compile_helper
from functools import cache
from collections import defaultdict
from statistics import median_low
from ..synth.packing import Placement,Span
from ..synth.fabric import Gate,Plan


@cache
def executable():
    root = ROOT / "build/bin"
    return root, compile_helper("channel", root)


def pad(p:Plan,k=1):
    """Add symmetric landing stages where several registers share a row."""
    if not k:return p
    c=p.c
    first=[{v:Gate((v,)) for v in p.rows[0] if p.uses.get(v) or v in c.terminals} for _ in range(k)]
    early={c.next[name] for name in p.returns}
    last=[{v:Gate((v,)) for v in c.terminals if v not in early} for _ in range(k)]
    rows=[p.rows[0],*first,*p.rows[1:],*last]
    if early:
        rows=[row.copy() for row in rows]
        for name,level in p.returns.items():
            v=c.next[name]
            for d in range(level+k+1,level+2*k+1):
                if v in rows[d]:
                    raise ValueError('interior landing still drives another layer')
                rows[d][v]=Gate((v,))
    return Plan(c,rows,p.level,p.uses,banked=p.banked,compact=p.compact,input_pad=p.input_pad+k,
                returns={name:d+2*k for name,d in p.returns.items()})


def prepare_plan(p, padding=1, lamp_panel=None):
    """Replayable landing and distribution pass shared with layout analysis."""
    plan=pad(p,padding) if p.c.next else p
    if p.banked or lamp_panel == "16x16":
        from .panel_distribution import distribute
        plan=distribute(plan,limit=8 if p.banked else 16)
    return plan


class Congested(ValueError):
    pass


class Packed(Placement):
    def __init__(self,p,nx,nz,columns=0,*,seed=17,iters=200,padding=1,verbose=False,permutation=None,diagnose=False,escape=0,spread=False,front=False,checkpoint=None,lamp_panel=None,pinout=None):
        if nx<2 or nz<2:raise ValueError('insufficient grid')
        self.plan=plan=prepare_plan(p,padding,lamp_panel)
        self.columns=columns
        self.front=front
        self.lamp_panel=lamp_panel
        self.grid=(nx,nz)
        self.seed=seed;self.diagnose=diagnose
        self.keys=[(d,n) for d,row in enumerate(plan.rows) for n in row]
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
        if plan.c.next:
            if not columns or columns*4>nx or math.ceil(len(plan.c.state)/columns)*2>nz:
                raise ValueError('bank exceeds grid')
            names=permutation or list(plan.c.state)
            if sorted(names)!=sorted(plan.c.state):raise ValueError('register permutation')
            locations=None
            if p.compact and hasattr(plan.c,'partition'):
                from .near_place import sites as cluster_sites
                locations=cluster_sites(plan.c,(nx,nz,columns))
            elif p.compact and not checkpoint:
                from .compact_schedule import sites
                locations=sites(names,columns,nx,nz)
            for j,name in enumerate(names):
                col,row=j%columns,j//columns
                x=4*col;z=2*row
                if spread:
                    x+=round((nx-4*columns)*col/max(columns-1,1))
                    z+=round((nz-2*math.ceil(len(names)/columns))*row/max(math.ceil(len(names)/columns)-1,1))
                if locations is not None:x,z=locations[0][col],locations[1][row]
                a,b=(0,plan.c.state[name]),(plan.end(name),plan.c.next[name])
                self.fixed[a]=self.fixed[b]=z
                self.left[a]=x+2
                self.left[b]=x
                self.sites[name]=(x*2,z*2)
        if front:
            if not plan.c.clock or columns!=1 or spread:raise ValueError('front bank requires a single regular column')
            for j,v in enumerate(plan.c.inputs.values()):
                if 2*j+1>=nz:raise ValueError('insufficient front IO slots')
                self.fixed[0,v]=2*j+1
                self.left[0,v]=0
        if lamp_panel and (not checkpoint or pinout):
            from .pixel_panel import switch_sites
            switch_sites(self,nx,nz)
        if pinout:
            pinout(self)
        self.table={k:i for i,k in enumerate(self.keys)}
        self.escape=escape
        if checkpoint is not None:
            from .checkpoint import restore
            restore(self,checkpoint)
        elif p.compact:
            from .compact_route import route
            route(self,iters)
        elif p.banked:
            from .banked import route
            route(self,iters)
        else:self.solve(iters,verbose)
        if not diagnose:self.validate()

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

    def solve(self,iters,verbose):
        nx,nz=self.grid
        coords={}
        # Stable bus interleaving is an inexpensive initial spreading prior.
        counts=defaultdict(int)
        for k in self.keys:
            d,n=k
            i=counts[d];counts[d]+=1
            coords[k]=self.fixed.get(k,(i//max(2,int(math.sqrt(len(self.plan.rows[d]))))) if d%2 else i%nz)
        # Solve local barycentric equations to seed negotiation. Coordinates
        # are compared only on like axes (distance two in the layer graph).
        if self.lamp_panel=="16x16":
            from .panel_distribution import bank_seed
            coords=bank_seed(self,coords)
        for step in range(0 if self.lamp_panel=="16x16" else 5):
            for k in (self.keys if step%2 else reversed(self.keys)):
                if k in self.fixed:continue
                votes=[coords[k]]
                for nb in self.neighbors(k):
                    if nb in self.left:votes.extend([self.left[nb]]*3)
                    others=[coords[t] for t in self.neighbors(nb) if t!=k]
                    if others:votes.append(sum(others)/len(others))
                coords[k]=sum(votes)/len(votes)
        lines=[f'{len(self.keys)} {nx} {nz} {self.plan.depth} {iters} {self.seed} {int(verbose)}']
        for k in self.keys:
            d,n=k; gate=self.plan.rows[d][n]
            args=[self.table[a] for a in self.sources[k]]
            low=0;high=(nx if d%2 else nz)-1
            if self.escape:
                for a in self.neighbors(k):
                    if a in self.left:
                        low=max(low,self.left[a]-self.escape)
                        high=min(high,self.left[a]+self.escape)
            rec=(d,self.fixed.get(k,-1),self.left.get(k,-1),int(gate.inv) if gate else 0,round(coords[k]),low,high,len(args),*args)
            lines.append(' '.join(map(str,rec)))
        root,cmd=executable()
        result=subprocess.run(cmd,input=('\n'.join(lines)+'\n').encode(),cwd=root,stdout=subprocess.PIPE,
                              stderr=None if verbose else subprocess.PIPE,timeout=240)
        if result.returncode:
            raise ValueError('router failed: '+str(result.stderr))
        data=result.stdout.decode().splitlines()
        collisions,self.length=map(int,data[0].split())
        self.collisions=collisions
        if collisions and not self.diagnose:
            raise Congested(f'{nx} x {nz} has {collisions} conflicting incidences, length {self.length}')
        self.coord={}
        for k,line in zip(self.keys,data[1:],strict=True):
            lane,dogleg=map(int,line.split())
            if k in self.fixed and lane!=self.fixed[k]:raise ValueError(f'pin moved {k}')
            self.coord[k]=lane
            if dogleg:self.turn[k]=dogleg
        self.spans={k:self.span(k) for k in self.keys}
        self.place_unused()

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
