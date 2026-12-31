"""Independent ROM integer oracle and expected passive meter amplitudes."""
from __future__ import annotations

from hashlib import sha256

import numpy as np

from tools.weave3_micro.meter import require
from .flash_protocol import program


def integer_check(e, words=None):
    """Exercise every address, both latch modes and all per-port amplitudes."""
    patterns=16 if words is None else 1
    rows=np.arange(e.depth*patterns*2,dtype=np.int64)
    address,pattern,opened=rows%e.depth,(rows//e.depth)%patterns,rows//(e.depth*patterns)
    data={}
    if words is not None:
        words=program(words,e.width)
    for _,(r,j) in e.barrels.items():
        data[r,j]=(((pattern+5*r+3*j)&15) if words is None else
                   np.full(rows.shape,(words[r]>>(4*j))&15,dtype=np.int64))
        require(np.unique(data[r,j]).size==patterns,"missing ROM amplitude")
    reference={}
    for (r,j),numbers in data.items():
        reference["reader",r,j]=numbers
        reference["read",r,j]=(address==r)*numbers
        reference["inhibit",r,j]=15*(address!=r)
    expected=[]
    for j in range(e.lanes):
        live=np.choose(address,[data[r,j] for r in range(e.depth)])
        reference["bus",j]=live
        for weight in (8,4,2):
            reference["adc",j,weight]=live%weight
            reference["adc_weight",j,weight]=live&weight
            reference["adc_gap",j,weight]=np.maximum(weight-live%(2*weight),0)
        expected.extend((live>>i)&1 for i in range(4))
    for (_,j,k),(_,subset) in e.banks.items():
        reference["bank",j,k]=np.isin(address,subset)*reference["bus",j]
    require(e.points().keys()==reference.keys(),"missing ROM calibration port")
    taps={p:15*((address>>i)&1) for i,p in enumerate(e.inputs[:-1])}
    taps[e.capture]=15*opened
    taps.update({p:data[key] for p,key in e.barrels.items()})
    old={p:15*((rows+i)&1) for i,p in enumerate(e.locks)}
    for p in e.order:
        if p in taps:
            continue
        kind,src,arg,_=e.eq[p]
        xs=[taps[q] for q in src]
        if kind=="constant":
            y=arg
        elif kind in ("lamp","max"):
            y=xs[0]
            for x in xs[1:]:
                y=np.maximum(y,x)
        elif kind in ("torch","repeater","lock"):
            v=15*np.asarray(xs[0]==0 if kind=="torch" else xs[0]>0,dtype=np.int16)
            y=np.where(xs[1],old[p],v) if kind=="lock" else v
        else:
            require(kind in ("compare","subtract") and arg<0,"invalid ROM level operation")
            side=0
            for x in xs[1:]:
                side=np.maximum(side,x)
            y=(np.maximum(xs[0]-side,0) if kind=="subtract" else np.where(xs[0]>=side,xs[0],0))
        taps[p]=y
    h=sha256()
    for key,point in sorted(e.points().items(),key=lambda pair:repr(pair[0])):
        actual=taps[point]
        require(np.array_equal(reference[key],actual),f"wrong ROM amplitude at {key}")
        h.update(np.asarray(actual,dtype=np.uint8).tobytes())
    for bit,(pin,lock) in enumerate(zip(e.outputs,e.locks,strict=True)):
        target=np.where(opened,15*expected[bit],old[lock])
        require(np.array_equal(taps[pin],target) and np.array_equal(taps[lock],target),
                "ROM capture or hold disagrees with independent integer lookup")
        h.update(np.asarray(target,dtype=np.uint8).tobytes())
    return dict(assignments=rows.size,addresses=e.depth,patterns=patterns,sha256=h.hexdigest())


def observed(e):
    """Eight raw comparator reads per lane, balanced with the binary meter."""
    points=[]
    for j in range(e.lanes):
        require(len([1 for p,k,_ in e.banks if not p and k==j])==2,"meter needs two banks")
        points.extend(e.probes["read",r,j] for r in (0,e.depth-1))
        points.extend(e.banks[0,j,b][0] for b in range(2))
        points.append(e.probes["bus",j])
        points.extend(e.probes["adc",j,k] for k in (8,4,2))
    require(len(set(points))==len(points)==2*e.width and set(points)<=set(e.comparators),
            "aliased or unreachable ROM observation")

    def expected(program,drive,held):
        address=e.validate(program,drive,held)
        word=program[address]
        samples=[]
        for j in range(e.lanes):
            digit=word>>(4*j)&15
            samples.extend((int(address==0)*digit,int(address==e.depth-1)*digit))
            samples.extend((int(address in e.banks[0,j,k][1])*digit for k in range(2)))
            samples.extend((digit,digit%8,digit%4,digit%2))
        return "".join(format(level,"x") for level in samples)
    return points,expected
