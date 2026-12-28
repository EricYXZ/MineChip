"""Local SAT legalization of a negotiated-congestion floorplan.

Coordinates are order-encoded. A pair of nets on a single metal plane is
legal iff their tracks differ or one full interval precedes the other.
Only add separating clauses for *actual* overlaps (lazy difference logic).
No voxel is waived: every model is finally checked by the independent grid
validator and is still subject to block-level extraction and RTL proof.
"""
from __future__ import annotations
from collections import defaultdict
from time import monotonic
from .packing import Span
from .negotiated import Congested


class Orders:
    def __init__(self, solver):
        self.s=solver;self.n=1;self.s.add_clause([1])
        self.bounds=[];self.base=[];self.pref=[]
        self.clauses=1

    def var(self,lo,hi,start):
        i=len(self.bounds)
        if hi<lo:raise Congested('empty coordinate domain')
        self.bounds.append((lo,hi))
        self.base.append(self.n-lo)
        self.pref.append(start)
        self.n+=hi-lo
        for v in range(lo+2,hi+1):
            self.add(-self.ge(i,v),self.ge(i,v-1))
        return i

    def ge(self,i,k):
        a,b=self.bounds[i]
        if k<=a:return 1
        if k>b:return -1
        lit=self.base[i]+k
        return -lit if k<=self.pref[i] else lit

    def add(self,*lits):
        if 1 in lits:return
        self.s.add_clause([x for x in lits if x!=-1])
        self.clauses+=1

    def lt(self,x,y,guard=1):
        # x < y if and only if for all k, x>=k implies y>=k+1.
        ax,bx=self.bounds[x];ay,by=self.bounds[y]
        if bx<ay:return
        if ax>=by or x==y:
            self.add(-guard);return
        for k in range(max(ax,ay),min(bx,by)+1):
            self.add(-guard,-self.ge(x,k),self.ge(y,k+1))

    def bit(self):
        self.n+=1;return self.n

    def read(self,model,i):
        l,h=self.bounds[i]
        if l==h:return l
        while l<h:
            t=(l+h+1)//2
            b=self.ge(i,t)
            if abs(b)<len(model):
                flag=model[abs(b)]==b
            else:flag=b<0
            if flag:l=t
            else:h=t-1
        return l

    def no_overlap(self,a,b):
        # Either choice separates *all* endpoints of two collinear paths.
        guards=[]
        for left,right in ((a[0],b[0]),(b[0],a[0]),(a[1],b[1]),(b[1],a[1])):
            if max(self.bounds[i][1] for i in left)<min(self.bounds[j][0] for j in right):
                raise AssertionError('solver reported a conflict between disjoint boxes')
            if max(self.bounds[i][0] for i in left)>=min(self.bounds[j][1] for j in right):
                continue
            if not set(left).isdisjoint(right):continue
            enable=self.bit();guards.append(enable)
            for i in left:
                for j in right:self.lt(i,j,enable)
        self.add(*guards)


def neighborhoods(p,reach=8,depth=2):
    """Union of geometric conflict windows. The returned tracks and exits
    are independently movable. All other intervals remain as obstacles."""
    from .legalize import conflicts
    centers=defaultdict(set)
    for a,b,part in conflicts(p):
        def ends(k):
            points=[p.spans[k].launch]
            points.extend(p.coord[v] for v in (p.sinks[k] if part else p.sources[k]))
            if part and k in p.left:points.append(p.left[k])
            return min(points),max(points)
        alo,ahi=ends(a);blo,bhi=ends(b)
        along=(max(alo,blo)+min(ahi,bhi))//2
        x,z=(p.coord[a],along) if a[0]%2 else (along,p.coord[a])
        for level in range(a[0]-depth,a[0]+depth+1):
            centers[level].add((x,z) if level%2 else (z,x))
    tracks=set();exits=set()
    for k in p.keys:
        d=k[0];span=p.spans[k]
        for lane,axis in centers[d]:
            if abs(lane-p.coord[k])>reach:continue
            if span.lo-reach<=axis<=span.hi+reach:tracks.add(k)
            if d and abs(span.launch-axis)<=reach:exits.add(k)
    return tracks,exits


def legalize(p,radius=3,*,budget_s=20,verbose=False,solver='glucose42',window=None):
    from pysat.solvers import Solver
    deadline=monotonic()+budget_s
    with Solver(name=solver) as sat:
        f=Orders(sat)
        lanes={};starts={};shapes=[];steps={};aux={}
        xs,zs=p.grid
        keys=p.keys
        if window is not None:tracks,exits=neighborhoods(p,*window)
        def constant(i):
            if i not in aux:aux[i]=f.var(i,i,i)
            return aux[i]
        for k in keys:
            n=zs if k[0]%2==0 else xs
            x=p.coord[k]
            r=0 if k in p.fixed or (window is not None and k not in tracks) else radius
            lanes[k]=f.var(max(0,x-r),min(n-1,x+r),x) if r else constant(x)
        for k in keys:
            d,i=k
            n=xs if d%2==0 else zs
            incoming=[lanes[v] for v in p.sources[k]]
            outgoing=[lanes[v] for v in p.sinks[k]]
            if k in p.left:
                x=p.left[k]
                pin=constant(x)
                outgoing.append(pin)
            if d:
                a=p.spans[k].launch
                t=starts[k]=(constant(a) if window is not None and k not in exits else
                               f.var(max(0,a-radius),min(n-1,a+radius),a))
                if p.plan.rows[d][i].inv:
                    positive=f.bit()*(1 if p.spans[k].step<0 else -1)
                    steps[k]=positive
                    for v in incoming:
                        f.lt(v,t,positive)
                        f.lt(t,v,-positive)
                incoming.append(t);outgoing.append(t)
                shapes.append((k,2*d-1,(lanes[k],),tuple(dict.fromkeys(incoming))))
            if outgoing:shapes.append((k,2*d,(lanes[k],),tuple(dict.fromkeys(outgoing))))
        cuts=set()
        active={i for i,(a,b) in enumerate(f.bounds) if a!=b}
        coord=f.pref.copy()
        dynamic=[]
        pitch=max(xs,zs)
        fixed={}
        for ix,(k,d,track,points) in enumerate(shapes):
            if track[0] in active or not active.isdisjoint(points):
                dynamic.append(ix)
                continue
            b=(d*pitch+coord[track[0]])*pitch
            v=[coord[i] for i in points]
            for site in range(b+min(v),b+max(v)+1):
                if site in fixed:raise Congested('unmovable track conflict')
                fixed[site]=ix
        # Statistically the initial model already routes the majority of the
        # die. Preserve the negotiated solution unless a constraint forces a move.
        for iteration in range(120):
            left=deadline-monotonic()
            if left<=0:raise TimeoutError('SAT legalization time budget')
            sat.conf_budget(24000)
            result=sat.solve_limited()
            if result is None:raise TimeoutError('SAT channel conflict budget')
            if not result:raise Congested(f'no routing within ±{radius} tracks')
            m=[0]+sat.get_model()
            for i in active:coord[i]=f.read(m,i)
            cells={};hits=set()
            for ix in dynamic:
                k,d,track,points=shapes[ix]
                b=(d*pitch+coord[track[0]])*pitch
                v=[coord[i] for i in points]
                for j in range(b+min(v),b+max(v)+1):
                    old=cells.get(j,fixed.get(j))
                    if old is not None:hits.add((min(old,ix),max(old,ix)))
                    cells[j]=ix
            if verbose and (iteration<6 or iteration%5==0 or not hits):
                print('SAT',iteration,'conflicts',len(hits),'cuts',len(cuts),'vars',f.n,'clauses',f.clauses,'remaining',round(left,1),flush=True)
            if not hits:
                for k in keys:p.coord[k]=coord[lanes[k]]
                p.spans={}
                for k in keys:
                    d,i=k
                    contacts=[p.coord[t] for t in p.neighbors(k)]
                    if k in p.left:contacts.append(p.left[k])
                    if d:
                        s=coord[starts[k]]
                        step=0
                        if k in steps:
                            a=steps[k]
                            step=1 if m[abs(a)]==a else -1
                            p.turn[k]=step
                        contacts.append(s)
                        p.spans[k]=Span(min(contacts),max(contacts),s-step,s)
                    else:p.spans[k]=p.span(k)
                p.place_unused()
                p.validate()
                p.sat_stats=dict(variables=f.n,clauses=f.clauses,iterations=iteration+1,cuts=len(cuts),radius=radius)
                if window is not None:p.sat_stats.update(window=window,movable=len(active),frozen_shapes=len(shapes)-len(dynamic))
                return p
            for a,b in sorted(hits):
                if (a,b) in cuts:raise AssertionError('unsatisfied track clause')
                cuts.add((a,b))
                f.no_overlap(shapes[a][2:],shapes[b][2:])
    raise Congested('channel separation limit')
