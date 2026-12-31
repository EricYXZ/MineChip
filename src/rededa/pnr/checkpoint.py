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
    if getattr(plan.c, "word_strips", None):
        record.append({"word_strips": plan.c.word_strips})
    if getattr(plan.c, "register_pitch", 8) != 8:
        record.append({"register_pitch": plan.c.register_pitch})
    if plan.returns:record.append(plan.returns)
    if getattr(plan, "state_layers", None):
        record.append({"state_layers": plan.state_layers})
    if getattr(plan, "folded_routes", False):
        record.append({"topology": "direct-columns-1"})
    if hasattr(plan, "inlet_base"):
        record.append(dict(inlet_base=plan.inlet_base, inputs=plan.input_layers,
                           outputs=plan.output_layers))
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
    if getattr(pack.plan.c, "register_pitch", 8) != 8:
        record["register_pitch"] = pack.plan.c.register_pitch
    program = getattr(pack.plan.c, "program", None) or {}
    if program.get("hex"):
        record["hybrid_receiver"] = ("balanced22" if program.get("folded") else
                                     "balanced" if program.get("balanced") else "compact")
    if getattr(pack, 'jogs', None):
        from .local_jog import encode as jog_record
        record['jogs'] = jog_record(pack)
    if hasattr(pack, "mesh"):
        record["mesh"] = _encode_mesh(pack)
        from .clock_planes import enabled
        if enabled(pack):
            record["clock_planes"] = "weave/planes-1"
    if hasattr(pack.plan, "inlet_base"):
        record["memory_mesh"] = "weave/ingress-1"
    if hasattr(pack,'ingress'):
        record.update(ingress=encode(pack.ingress,'compact','balanced',0),fast_trunk=pack.fast_trunk,
                      toggles=list(pack.plan.c.partition.toggles))
        if getattr(pack,'ticket_objective',False):
            record['ticket_objective']=True
        if getattr(pack,'distributed_io',False):
            record['distributed_io']=True
            if hasattr(pack, "clock_policy"):
                record["clock_policy"] = dict(pack.clock_policy)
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


def _directions():
    # In block coordinates a three-block step contains two consecutive
    # diodes. A one-block horizontal step has no isolation and is forbidden.
    values = {"U": (0, 1, 0)}
    for width, codes in ((2, "EWSN"), (3, "ewsn")):
        values.update(zip(codes, ((width, 0, 0), (-width, 0, 0),
                                  (0, 0, width), (0, 0, -width)), strict=True))
    return values


def _encode_mesh(pack):
    """One bounded direction string per scheduled arc, in pin declaration order."""
    paths = []
    if getattr(pack, "mesh_pitch", None) != 1:
        raise ValueError("mesh positions require physical block units")
    codes = {v: k for k, v in _directions().items()}
    for b in pack.keys:
        for a in pack.sources[b]:
            route = pack.mesh[a, b]
            moves = []
            for p, q in zip(route, route[1:]):
                delta = tuple(v - u for u, v in zip(p, q, strict=True))
                if delta not in codes:
                    raise ValueError("invalid mesh step length")
                moves.append(codes[delta])
            paths.append([*a, *b, *route[0], "".join(moves)])
    if len(paths) != len(pack.mesh):
        raise ValueError("unused three-dimensional routing paths")
    return dict(format="weave/mesh-2", paths=paths)


def _decode_mesh(pack, data):
    """Recover geometry only. Rebuild drivers and recheck every arc from the new plan."""
    if (not isinstance(data, dict) or data.get("format") != "weave/mesh-2"
            or not isinstance(data.get("paths"), list) or not getattr(pack, "sparse", False)):
        raise ValueError("invalid mesh checkpoint")
    paths = data["paths"]
    expected = [(a, b) for b in pack.keys for a in pack.sources[b]]
    if len(paths) != len(expected):
        raise ValueError("incorrect mesh path count")
    pack.mesh_pitch = 1
    directions = _directions()
    nx, nz = (2*n - 1 for n in pack.grid)
    mesh = {}
    for (a, b), row in zip(expected, paths, strict=True):
        if (not isinstance(row, list) or len(row) != 8 or any(type(i) is not int for i in row[:7])
                or row[:4] != [*a, *b] or not isinstance(row[7], str)):
            raise ValueError("invalid mesh arc correspondence")
        x, plane, z, moves = row[4:]
        if not (0 <= x < nx and 0 <= z < nz and plane == 2*a[0]
                and len(moves) <= nx*nz*2*(b[0]-a[0])):
            raise ValueError("invalid mesh origin or length")
        points = [(x, plane, z)]
        for step in moves:
            if step not in directions:
                raise ValueError("invalid mesh direction")
            dx, dy, dz = directions[step]
            x, plane, z = x+dx, plane+dy, z+dz
            if not (0 <= x < nx and 0 <= z < nz and plane < 2*b[0]):
                raise ValueError("mesh arc leaves its frame")
            points.append((x, plane, z))
        if plane != 2*b[0]-1:
            raise ValueError("incomplete mesh arc")
        mesh[a,b] = tuple(points)
    pack.mesh = mesh
    from . import mesh_route
    mesh_route.validate(pack)
    pack.length = mesh_route.steps(pack)


def settings(path):
    from ..synth.abcmap import MODES
    from ..synth.optimize import WEIGHTS
    raw=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if raw.get('format')!='weave/channel-1':raise ValueError('invalid routing checkpoint')
    if "hybrid_receiver" in raw and (
            raw["hybrid_receiver"] not in ("compact", "balanced", "balanced22")
            or raw.get("schedule") not in ("clustered", "weave3")):
        raise ValueError("invalid direct voltage receiver in checkpoint")
    if ("register_pitch" in raw and
            (type(raw["register_pitch"]) is not int or raw["register_pitch"] not in (6, 8)
             or raw.get("schedule") not in ("weave3", "clustered"))):
        raise ValueError("invalid checkpoint register pitch")
    if raw.get('schedule') not in ('weave3','balanced','banked','compact','clustered','late','early','all'):raise ValueError('invalid schedule')
    if "clock_planes" in raw and (
            raw["clock_planes"] != "weave/planes-1" or "mesh" not in raw
            or raw.get("register_pitch") != 6 or raw.get("cluster_cover") != "native"
            or raw["schedule"] != "clustered" or not raw.get("distributed_io")):
        raise ValueError("invalid clock plane checkpoint")
    if "clock_policy" in raw:
        policy = raw["clock_policy"]
        if (raw["schedule"] != "clustered" or not raw.get("distributed_io")
                or not isinstance(policy, dict) or set(policy) != {"cycle", "objective", "max_peak_per_gt"}
                or policy["cycle"] not in ("capture", "settled")
                or policy["objective"] not in tuple(WEIGHTS)
                or (policy["max_peak_per_gt"] is not None and (
                    type(policy["max_peak_per_gt"]) is not int or policy["max_peak_per_gt"] < 0))):
            raise ValueError("invalid clustered clock policy in checkpoint")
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
        if "memory_mesh" in sub and (sub["memory_mesh"] != "weave/ingress-1"
                or "mesh" not in sub or not raw.get("stacked") or not raw.get("branched")):
            raise ValueError("invalid elevated memory checkpoint")
        if "clock_planes" in sub:
            raise ValueError("clock planes belong to the compute mesh")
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
    from ..synth.optimize import DefaultPolicy
    policy = raw.get("clock_policy")
    if not policy and raw.get("distributed_io") and raw.get("fast_trunk"):
        # The earlier rail-only checkpoints predate the explicit policy.
        policy = dict(cycle="capture", objective="wallclock", max_peak_per_gt=8192)
    if policy:
        if opt.clock_source == "external":
            raise ValueError("clustered clock checkpoint requires the board oscillator")
        return replace(
            opt, clock_source="ring",
            cycle=policy["cycle"] if opt.cycle is DefaultPolicy.CYCLE else opt.cycle,
            objective=policy["objective"] if opt.objective is DefaultPolicy.OBJECTIVE else opt.objective,
            max_peak_per_gt=(policy["max_peak_per_gt"] if opt.max_peak_per_gt is None
                             else opt.max_peak_per_gt),
        )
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
    expected = "weave/ingress-1" if hasattr(pack.plan, "inlet_base") else None
    if raw.get("memory_mesh") != expected:
        raise ValueError("memory mesh topology differs from physical binding")
    if fingerprint(pack.plan)!=raw['binding']:
        raise ValueError('checkpoint belongs to another netlist or schedule')
    nx,nz=pack.grid
    c=pack.plan.c
    from ..synth.word_gate import anchors, data_offset, control_offset
    if raw.get("register_pitch", 8) != getattr(c, "register_pitch", 8):
        raise ValueError("checkpoint register pitch differs from physical binding")
    controls=anchors(c)
    if set(raw['sites'])!=set(c.state):raise ValueError('checkpoint register names')
    for name,xy in raw['sites'].items():
        if len(xy)!=2 or any(type(i) is not int or i%2 for i in xy):
            raise ValueError('invalid register site')
        x,z=xy
        if x<0 or x+7>=2*nx or z<0 or z+2>=2*nz:raise ValueError('register outside grid')
        q=c.state[name]
        a,b=(getattr(pack.plan,"state_layers",{}).get(q,0),q),(pack.plan.end(name),c.next[name])
        pack.fixed[a]=pack.fixed[b]=z//2
        pack.left[a]=x//2+2;pack.left[b]=(x+data_offset(c,name))//2
        pack.sites[name]=x,z
        if name in controls:
            if z+4>=2*nz:raise ValueError('write-enable contact outside grid')
            k=pack.plan.end(name),controls[name]
            pack.fixed[k],pack.left[k]=z//2+2,(x+control_offset(c))//2
    if getattr(c, "word_strips", None):
        from .gated_word import validate
        validate(c,pack.sites)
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
        gate=pack.plan.rows[d][n]
        if gate is None and key in pack.left and launch!=pack.left[key]:raise ValueError('moved source')
        if abs(step)!=int(bool(gate and gate.inv)):raise ValueError('wrong turn for gate')
        pack.coord[key]=lane
        if step:pack.turn[key]=step
    for row in raw['keys']:
        d,n,lane,launch,step=row
        k=d,n
        if "mesh" in raw:
            pack.spans[k]=Span(min(launch,launch-step),max(launch,launch-step),launch-step,launch)
            continue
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
    if "mesh" in raw:
        if "jogs" in raw:
            raise ValueError("mesh cannot contain a separate planar jog")
        from .clock_planes import enabled
        # Old archives negotiated their data paths around the unfurled H tree.
        # Restore that footprint before the first physical obstacle audit.
        pack.planar_clock = "clock_planes" in raw
        if pack.planar_clock and (raw["clock_planes"] != "weave/planes-1" or not enabled(pack)):
            raise ValueError("clock plane checkpoint differs from physical binding")
        if getattr(c, "partition", None) and "ingress" in raw:
            # The central clock shaft avoids the lower copy of each Q.
            # Recreate those read/write pin constraints before the first
            # obstacle check, in the same order as the original cold run.
            from .near_place import read_contacts
            read_contacts(pack, replay=True)
        _decode_mesh(pack, raw["mesh"])
    if 'jogs' in raw:
        from .local_jog import restore as restore_jogs
        restore_jogs(pack, raw['jogs'])
        pack.length += sum(len(path) - 1 - (path[-1][0] - path[0][0])
                           for path in pack.jogs.values())
    pack.validate()
    return pack
