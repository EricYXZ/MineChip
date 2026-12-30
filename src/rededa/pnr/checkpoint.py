"""Portable, validated channel coordinates. No executable serialization.

Re-elaborate the supplied RTL and rebuild every scheduled edge on resume.
Only integer choices of geometry survive a checkpoint. A content fingerprint
binds the record to its exact circuit and schedule, including port names.
"""
from __future__ import annotations
import hashlib,json
from pathlib import Path
from ..synth.packing import Span


def fingerprint(plan):
    rows=[[[n,*([int(g.inv),*g.args] if g else [])] for n,g in row.items()] for row in plan.rows]
    record=[plan.c.as_dict(),rows]
    if plan.returns:record.append(plan.returns)
    body=json.dumps(record,sort_keys=True,separators=(',',':'))
    return hashlib.sha256(body.encode()).hexdigest()


def encode(pack,mapper,schedule,padding):
    pack.validate()
    nx,nz=pack.grid
    for k,span in pack.spans.items():
        a,b=pack.coord[k]+1,span.hi+1
        if k[0]%2:a,b=b,a
        nz=max(nz,a);nx=max(nx,b)
    record=dict(format='weave/channel-1',binding=fingerprint(pack.plan),mapper=mapper,schedule=schedule,
        padding=padding if pack.plan.c.state else 0,grid=[nx,nz,pack.columns],front=getattr(pack,'front',False),
        buried=bool(getattr(pack,'buried',False)),
        **({'htree':True} if getattr(pack,'htree',False) else {}),
        **({'tight_spine':True} if getattr(pack,'tight_spine',False) else {}),
        sites=pack.sites,keys=[[d,n,pack.coord[d,n],pack.spans[d,n].launch,pack.spans[d,n].step]
                           for d,n in pack.keys])
    if getattr(pack, 'jogs', None):
        from .local_jog import encode as jog_record
        record['jogs'] = jog_record(pack)
    if hasattr(pack,'ingress'):
        record.update(ingress=encode(pack.ingress,'compact','balanced',0),fast_trunk=pack.fast_trunk,
                      toggles=list(pack.plan.c.partition.toggles))
        if getattr(pack,'ticket_objective',False):
            record['ticket_objective']=True
        if getattr(pack,'distributed_io',False):
            record['distributed_io']=True
        cover=getattr(pack.plan.c,'cluster_cover','compact')
        if cover!='compact':
            record['cluster_cover']=cover
        if getattr(pack,'compact_decks',False):
            record['compact_decks']=True
        if getattr(pack,'stacked',False):
            record['stacked']=True
            if getattr(pack,'fold_ingress',False):
                record['fold_ingress']=True
        if getattr(pack,'branch_names',None):
            record['branched']=True
    return record


def settings(path):
    from ..synth.abcmap import MODES
    raw=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if raw.get('format')!='weave/channel-1':raise ValueError('invalid routing checkpoint')
    if raw.get('schedule') not in ('weave3','balanced','banked','compact','clustered','late','early','all'):raise ValueError('invalid schedule')
    if ('stacked' in raw or 'fold_ingress' in raw) and raw.get('schedule')!='clustered':
        raise ValueError('stacked decks require a clustered memory checkpoint')
    if raw.get('schedule')=='clustered':
        from ..synth.storage_cut import CLUSTER_COVERS
        sub=raw.get('ingress')
        toggles=raw.get('toggles',[])
        if (not isinstance(toggles,list) or len(toggles)>raw["grid"][0]
                or any(not isinstance(name,str) or not name for name in toggles)
                or len(set(toggles))!=len(toggles)):
            raise ValueError('invalid clustered memory checkpoint toggles')
        if (type(raw.get('fast_trunk')) is not bool or not isinstance(sub,dict)
                or any(type(raw.get(k,False)) is not bool
                       for k in ('ticket_objective','compact_decks','branched','distributed_io','stacked','fold_ingress'))
                or raw.get('fold_ingress') and not raw.get('stacked')
                or raw.get('stacked') and not (raw.get('compact_decks') and raw.get('distributed_io'))
                or raw.get('cluster_cover','compact') not in CLUSTER_COVERS
                or sub.get('format')!='weave/channel-1' or sub.get('grid')!=[*raw['grid'][:2],0]
                or sub.get('padding')!=0 or sub.get('sites')!={} or raw.get('mapper')!='compact'):
            raise ValueError('invalid clustered memory checkpoint')
    if raw.get('mapper') not in ('factor','parity','compact','binary','sop','cut2','cut3','cut4','cut4d',
            'select-guard','select-unate','select-outer','select-kernel','select-dual',
            'select-binary','select-kernel-care','select-exclusive','select-cut','select-parity',
            'select-factor','select-sop','refine-1','refine-2',*MODES):
        raise ValueError('unknown mapper')
    if type(raw.get('padding')) is not int or not 0<=raw['padding']<=30:raise ValueError('invalid padding')
    if len(raw['grid'])!=3 or any(type(x) is not int or x<0 or x>16384 for x in raw['grid']):
        raise ValueError('invalid checkpoint grid')
    if type(raw.get('front')) is not bool:raise ValueError('invalid board type')
    if 'clock_link' in raw:
        link=raw['clock_link']
        if (not raw['front'] or raw['grid'][2]!=1 or not isinstance(link,dict)
                or set(link)!={'span','line','cycle'} or type(link['span']) is not int
                or not 7<=link['span']<=256 or link['line'] not in ('pads','rail')
                or link['cycle'] not in ('capture','settled')):
            raise ValueError('invalid clock trunk checkpoint')
    if "tight_spine" in raw and (raw["tight_spine"] is not True or not raw["front"]):
        raise ValueError("invalid compact clock spine checkpoint")
    if 'htree' in raw and (raw['htree'] is not True or not raw.get('buried') or raw['front']):
        raise ValueError('invalid H-tree checkpoint')
    if type(raw.get('buried',False)) is not bool:raise ValueError('invalid clock type')
    if raw.get('return_path','column') not in ('column','critical','wall'):
        raise ValueError('invalid return path in checkpoint')
    if 'wall_budget' in raw and (raw.get('return_path')!='critical' or
            type(raw['wall_budget']) is not int or raw['wall_budget']<0):
        raise ValueError('invalid wall budget in checkpoint')
    if 'mapping_objective' in raw and raw['mapping_objective'] not in ('balanced','compact','speed','quiet','throughput','wallclock'):
        raise ValueError('invalid mapper objective in checkpoint')
    return raw


def clock_options(opt,raw):
    """Replay an optional root-to-tree route without changing historical boards."""
    from dataclasses import replace
    if 'clock_link' not in raw:
        return opt
    if opt.clock_source=='external':
        raise ValueError('clock trunk checkpoint requires the board oscillator')
    link=raw['clock_link']
    return replace(opt,clock_source='ring',
                   clock_span=link['span'] if opt.clock_span is None else opt.clock_span,
                   clock_line=link['line'] if opt.clock_line is None else opt.clock_line,
                   cycle=link['cycle'] if opt.clock_span is None and opt.cycle=='settled' else opt.cycle)


def restore(pack,raw):
    if fingerprint(pack.plan)!=raw['binding']:
        raise ValueError('checkpoint belongs to another netlist or schedule')
    nx,nz=pack.grid
    c=pack.plan.c
    if set(raw['sites'])!=set(c.state):raise ValueError('checkpoint register names')
    for name,xy in raw['sites'].items():
        if len(xy)!=2 or any(type(i) is not int or i%2 for i in xy):
            raise ValueError('invalid register site')
        x,z=xy
        if x<0 or x+7>=2*nx or z<0 or z+2>=2*nz:raise ValueError('register outside grid')
        a,b=(0,c.state[name]),(pack.plan.end(name),c.next[name])
        pack.fixed[a]=pack.fixed[b]=z//2
        pack.left[a]=x//2+2;pack.left[b]=x//2
        pack.sites[name]=x,z
        if name in getattr(c, "write_enable", {}):
            if z+4>=2*nz:raise ValueError('write-enable contact outside grid')
            k=pack.plan.end(name),c.write_enable[name]
            pack.fixed[k],pack.left[k]=z//2+2,x//2+2
    pack.coord={};pack.spans={}
    if len(raw['keys'])!=len(pack.keys):raise ValueError('incorrect checkpoint cardinality')
    for key,row in zip(pack.keys,raw['keys'],strict=True):
        if len(row)!=5 or any(type(x) is not int for x in row):raise ValueError('invalid routing coordinate type')
        d,n,lane,launch,step=row
        if (d,n)!=key:raise ValueError('misordered routing coordinates')
        limit=nx if d%2==0 else nz
        width=nz if d%2==0 else nx
        if not (0<=lane<width and 0<=launch<limit and 0<=launch-step<limit):
            raise ValueError('routing outside grid')
        if key in pack.fixed and lane!=pack.fixed[key]:raise ValueError('moved register row')
        if d==0 and key in pack.left and launch!=pack.left[key]:raise ValueError('moved source')
        gate=pack.plan.rows[d][n]
        if abs(step)!=int(bool(gate and gate.inv)):raise ValueError('wrong turn for gate')
        pack.coord[key]=lane
        if step:pack.turn[key]=step
    for row in raw['keys']:
        d,n,lane,launch,step=row
        k=d,n
        if step and any((launch-pack.coord[v])*step<=0 for v in pack.sources[k]):
            raise ValueError('turn crosses a collector')
        points=[launch,launch-step,*[pack.coord[v] for v in pack.neighbors(k)]]
        if k in pack.left:points.append(pack.left[k])
        pack.spans[k]=Span(min(points),max(points),launch-step,launch)
    if getattr(pack,'lamp_panel',None) or getattr(c,'partition',None):
        for v in (*c.inputs.values(),*getattr(c,'program_pins',{}).values(),
                  *getattr(c,'read_pins',{}).values()):
            k=0,v
            pack.fixed[k]=pack.coord[k]
            pack.left[k]=pack.spans[k].launch
    pack.collisions=0
    pack.length=sum(s.hi-s.lo+1 for s in pack.spans.values())
    if 'jogs' in raw:
        from .local_jog import restore as restore_jogs
        restore_jogs(pack, raw['jogs'])
        pack.length += sum(len(path) - 1 - (path[-1][0] - path[0][0])
                           for path in pack.jogs.values())
    pack.validate()
    return pack
