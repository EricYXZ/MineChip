"""Shared launch and collector geometry for the fixed 3-D routing grid."""
from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import median_low


@dataclass(frozen=True,slots=True)
class Span:
    lo:int
    hi:int
    collect:int
    launch:int

    @property
    def step(self):
        return self.launch-self.collect


class RouteGeometry:
    """Construct local spans from a negotiated placement and its fixed contacts."""

    def neighbors(self,k):
        return (*self.sources[k],*self.sinks[k])

    def span(self,k):
        coord=self.coord
        d,n=k
        ins=[coord[v] for v in self.sources[k]]
        outs=[coord[v] for v in self.sinks[k]]
        if k in self.left:outs.append(self.left[k])
        if not d:
            return Span(0,max(outs,default=0),0,0)
        cell=self.plan.rows[d][n]
        low,high=min(ins),max(ins)
        if cell.inv:
            # A pair of side torches folds outward before it can turn back.
            def score(sign):
                origin=(low if sign<0 else high)+sign
                if origin<0:return math.inf
                return (max([origin,*outs])-min([origin,*outs])+
                    .2*max([abs(t-origin) for t in outs]+[0])+.02*origin)
            sign=-1 if score(-1)<score(1) else 1
            if k in self.turn:sign=self.turn[k]
            c=high if sign>0 else low
            s=c+sign
        else:
            c=s=min(high,max(low,median_low(outs or ins)))
        return Span(min([low,s,*outs]),max([high,s,*outs]),c,s)
