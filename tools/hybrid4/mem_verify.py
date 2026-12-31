"""Whole-word, address-indexed integer oracle for the physical memory graph."""
from __future__ import annotations

from hashlib import sha256

import numpy as np

from tools.weave3_micro.meter import require


def _drives(e):
    """Cross all mux addresses and all control combinations, even illegal ones.

    A second block explicitly walks every strength through each writable word,
    with different neighbouring rows, two read aliases, and both lock phases.
    """
    aw,width,depth,reads=e.aw,e.width,e.depth,e.reads
    assert depth<=16 and width<=32
    packed=np.arange(1<<((1+reads)*aw+3),dtype=np.int64)
    address=[packed>>(i*aw)&(depth-1) for i in range(1+reads)]
    flags=[packed>>((1+reads)*aw+i)&1 for i in range(3)]
    rng=np.random.default_rng(0xBeef+width+depth*reads)
    d=rng.integers(0,1<<width,packed.size,dtype=np.int64)
    ext=np.arange(4*16*depth,dtype=np.int64)
    row=ext%depth
    new=ext//depth%16
    value=sum(((new+5*j)&15)<<(4*j) for j in range(e.lanes))
    phase=ext//(16*depth)
    extra=[value,row,row]+([np.where(phase%2,row,(row+1)%depth)] if reads==2 else [])
    extra.extend((phase<2,phase%2==0,phase%2))
    data,*rest=[np.concatenate([x,y]).astype(np.int64) for x,y in
                zip([d,*address,*flags],extra,strict=True)]
    old=rng.integers(0,1<<width,(depth,data.size),dtype=np.int64)
    for r in range(depth):
        old[r,packed.size:]=sum(((new+3*j+r+1)&15)<<(4*j) for j in range(e.lanes))
    previous=rng.integers(0,1<<width,(reads,data.size),dtype=np.int64)
    return data,rest[0:reads+1],rest[-3:],old,previous,packed.size


def _lanes(number, width):
    return [15*((number>>i)&1).astype(np.int16) for i in range(width)]


def integer_check(e):
    """Evaluate actual voxels, without borrowing the RedProof bit-blast."""
    d,addresses,flags,old,held,combinations=_drives(e)
    wa,*ra=addresses
    we,clk,capture=flags
    targets=old.copy()
    idx=np.arange(d.size)
    writing=(we&clk)!=0
    targets[wa[writing],idx[writing]]=d[writing]
    raw=[targets[q,idx] for q in ra]
    if e.reads==2:
        raw[0]=np.where(we,d,raw[0])
        if 1 in e.read_inhibited:
            raw[1]=np.where(we,0,raw[1])
    output=[np.where(capture,word,last) for word,last in zip(raw,held,strict=True)]
    expected={}
    for j in range(e.lanes):
        shift=4*j
        nib=d>>shift&15
        expected["data",j]=nib
        if e.reads==2:
            expected["inlet",j]=nib*we
        for r in range(e.depth):
            chosen=writing & (wa==r)
            stored=targets[r]>>shift&15
            expected["q",r,j]=stored
            expected["write",r,j]=chosen*nib
            expected["feedback",r,j]=(~chosen)*(old[r]>>shift&15)
            for port,address in enumerate(ra):
                enabled=(address==r) & ((we==0) if port in e.read_inhibited else True)
                expected["read",port,r,j]=enabled*stored
        for port,word in enumerate(raw):
            v=word>>shift&15
            expected["bus",port,j]=v
            for weight in (8,4,2):
                expected["adc",port,j,weight]=v%weight
    for i in range(e.width):
        expected["weight","d",i]=(1-(d>>i&1))<<(i%4)
    require(e.probes.keys()==expected.keys(), f"unexpected meter contacts: {e.probes.keys()^expected.keys()}")
    pins=_lanes(d,e.width)
    for field in addresses:
        pins.extend(_lanes(field,e.aw))
    pins.extend(15*v.astype(np.int16) for v in flags)
    saved=[bit for word in held for bit in _lanes(word,e.width)]
    wanted=[bit for word in output for bit in _lanes(word,e.width)]
    digest=sha256()
    # Release each live array after its last consumer. The slot limit is
    # independent of the wire length and the number of passive repeaters.
    watches={}
    for key,p in e.probes.items():
        watches.setdefault(p,[]).append((key,expected[key]))
    for (port,j,k),(point,rows) in e.banks.items():
        valid=np.isin(ra[port],rows)
        if not port and e.reads==2:
            valid |= we!=0
        levels=valid*((raw[port]>>(4*j))&15)
        watches.setdefault(point,[]).append((("bank",port,j,k),levels))
    for (r,j),cell in e.cells.items():
        watches.setdefault(cell.retained,[]).append((("returned",r,j),expected["q",r,j]))
    for i,(p,b) in enumerate(zip(e.outputs,wanted,strict=True)):
        watches.setdefault(p,[]).append((("lamp",i),b))
    remaining={q:0 for q in e.order}
    for parents in e.deps.values():
        for q in parents:
            remaining[q]+=1
    values=dict(zip(e.inputs,pins,strict=True))
    prior=dict(zip(e.locks,saved,strict=True))
    for p in e.order:
        kind,src,arg,_=e.eq[p]
        xs=[values[q] for q in e.deps[p]]
        if p in e.cuts:
            r,j=e.cuts[p]
            xs.insert(0,(old[r]>>(4*j)&15).astype(np.int16))
        if p in values:
            result=values[p]
        elif kind=="constant":
            result=np.int16(arg)
        elif kind in ("torch","repeater","lock"):
            signal=15*np.asarray((xs[0]==0 if kind=="torch" else xs[0]>0),dtype=np.int16)
            result=np.where(xs[1],prior[p],signal) if kind=="lock" else signal
        elif kind in ("max","lamp"):
            result=xs[0]
            for other in xs[1:]:
                result=np.maximum(result,other)
        else:
            require(kind in ("subtract","compare") and arg<0, "unexpected analog operation")
            side=0
            for other in xs[1:]:
                side=np.maximum(side,other)
            result=(np.maximum(xs[0]-side,0) if kind=="subtract"
                    else np.where(xs[0]>=side,xs[0],0))
        values[p]=result
        for label,oracle in watches.get(p,()):
            mismatch=np.flatnonzero(result!=oracle)
            if mismatch.size:
                k=mismatch[0]
                actual=np.broadcast_to(result,d.shape)[k]
                raise ValueError(f"wrong {label} at {p}: D={d[k]}, WA={wa[k]}, "
                                 f"RA={[int(v[k]) for v in ra]}, WE/CLK/capture={we[k]}/{clk[k]}/{capture[k]}, "
                                 f"got {actual}, want {oracle[k]}")
            digest.update(np.asarray(oracle,dtype=np.uint8).tobytes())
        for q in e.deps[p]:
            remaining[q]-=1
            if not remaining[q]:
                del values[q]
    coverage=min(np.unique(expected["write",r,j]).size for r,j in e.cells)
    require(coverage==16,"not all amplitude levels were written")
    return dict(status="PASS",rows=d.size,address_control_cases=combinations,
                write_levels_per_cell=coverage,digest_sha256=digest.hexdigest())


def parse_drive(e,drive):
    require(len(drive)==len(e.inputs) and not set(drive)-{"0","1"}, "invalid memory vector")
    host=drive[e.width:-3]
    d=int(drive[:e.width][::-1],2)
    locations=[int(host[k:k+e.aw][::-1],2) for k in range(0,len(host),e.aw)]
    return d,locations[0],locations[1:],*map(int,drive[-3:])


def observed(e):
    """Select real write, hold, return and read gates on several rows per nibble."""
    count=2*e.reads
    rows=[i*(e.depth-1)//(count-1) for i in range(count)]
    pins=[]
    for j in range(e.lanes):
        for i,r in enumerate(rows):
            cell=e.cells[r,j]
            tap=cell.retained
            while e.eq[tap][0]!="compare":
                tap,=e.eq[tap][1]
            pins.extend((cell.write,cell.feedback,tap,e.probes["read",i%e.reads,r,j]))
    require(len(set(pins))==len(pins)==2*len(e.outputs) and set(pins)<=set(e.comparators),
            "insufficient disjoint comparator taps")

    def expected(drive,held,memory):
        data,wa,ra,we,clk,capture=parse_drive(e,drive)
        require(len(memory)==e.depth and len(held)==len(e.outputs),"wrong state vector")
        if we and clk:
            require(memory[wa]==data,"memory did not capture addressed word")
        if capture:
            for port,addr in enumerate(ra):
                live=memory[addr]
                if we and port in e.read_inhibited:
                    live=0 if port else data
                require(int(held[port*e.width:(port+1)*e.width][::-1],2)==live,
                        "captured output disagrees with the read address")
        levels=[]
        for j in range(e.lanes):
            for i,r in enumerate(rows):
                active=bool(we and clk and wa==r)
                port=i%e.reads
                selected=ra[port]==r and not (port in e.read_inhibited and we)
                q=memory[r]>>(4*j)&15
                levels.extend((q if active else 0,0 if active else q,q,q if selected else 0))
        return "".join(format(v,"x") for v in levels)
    return pins,expected
