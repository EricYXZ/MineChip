"""Block-only LVS for aperture-written, static word cells.

The address comparator and bit/word routing are NOT trusted. Only a unique
two-arm edge detector and the lock behaviour of a single repeater are modeled.
Everything between them is extracted as gates and checked against the RTL.
"""
from collections import Counter,defaultdict
from graphlib import CycleError,TopologicalSorter
from ..lvs import expect,RuleError,Result,TORCH,TIE,shift,UP,SIDE,TRAP,BULB,WALL,conductor


def wall(e,p,obs,pin):
    """Recognize a complete east-west wall, driven by a locked Q to its north."""
    e.require(pin,'repeater')
    expect(e.dirs[p]==e.dirs[pin]==SIDE['south'] and e.delay[pin]==1,
           'RAM.RECEIVER',p,'invalid wall receiver')
    expect(e.facing(obs)==UP,'EDGE.SENSE',obs,'expected upward observer')
    v=shift(obs,UP)
    while e.kind(v)==WALL:
        expect(v not in e.memory_walls,'RAM.SHARE',v,'shared wall')
        e.memory_walls.add(v)
        for direction in ('east','west'):
            side=shift(v,SIDE[direction])
            expect(e.kind(side)=='polished_deepslate' and e.prop(v,direction) in ('low','tall'),
                   'RAM.WALL_SIDE',side,'missing side support')
        expect(e.kind(shift(v,SIDE['south']))=='air','RAM.WALL_SHORT',v,'south neighbor at wall')
        top=e.kind(shift(v,UP))!=WALL
        if not top:expect(e.kind(shift(v,SIDE['north']))=='air','RAM.WALL_SHORT',v,'north neighbor at wall')
        if top:break
        v=shift(v,UP)
    e.require(v,WALL)
    expect(e.kind(shift(v,UP))=='air','RAM.WALL_CAP',v,'covered top')
    door=shift(v,SIDE['north'])
    q=shift(door,SIDE['north'])
    e.require(door,TRAP)
    expect(e.facing(door)==SIDE['north'] and e.prop(door,'half','bottom')=='bottom','RAM.DOOR',door,'bad hinge')
    e.require(q,'repeater')
    expect((q in e.qpins or q in e.sample_pins) and q in e.locks and e.power(door)==(q,)
           and e.driven[door]==[q],'RAM.TRANSMIT',door,'door must be driven only by the stored Q')
    e.wall_uses.add(door)
    e.inputs_by_device[p]=(q,)
    e.delay[p]=2


def column(e,p,obs,pin):
    """A storage bit can drive one descending event shaft. Only the level
    after the storage repeater can actuate the trapdoor; lock transitions
    themselves must never be observed."""
    e.require(pin,'repeater')
    expect(e.dirs[p]==e.dirs[pin]==SIDE['south'] and e.delay[pin]==1,
           'RAM.RECEIVER',p,'unknown feedback receiver geometry')
    v=obs;count=0
    while e.kind(v)=='observer':
        expect(e.facing(v)==UP,'EDGE.SENSE',v,'flipped feedback observer')
        e.observers.add(v);count+=1
        v=shift(v,UP)
    e.require(v,TRAP)
    cap=shift(v,SIDE['north'])
    q=shift(cap,SIDE['north'])
    e.require(q,'repeater')
    expect((q in e.qpins or q in e.sample_pins) and q in e.locks and e.power(v)==(q,) and conductor(e.kind(cap))
           and e.driven[cap]==[q],'RAM.TRANSMIT',v,'expected one actuator driven by the stored Q')
    e.wall_uses.add(v)
    e.inputs_by_device[p]=(q,)
    e.delay[p]=count+1


def clock_branches(layout,blocks):
    """Read pulse roots before deskew. This yields no circuit graph.

    A late, unbalanced word line may violate hold before tuning. Recover
    only the disjoint clock routes, then fully extract the modified layout
    to determine both hold and the sample-to-commit constraint.
    """
    from ..lvs import Extractor
    e=Extractor(layout,blocks)
    e.trace_devices()
    if e.oscillator:e.clock_source()
    return _scan(e,branches_only=True)


def extract(e):
    return _scan(e,branches_only=False)


def _scan(e,*,branches_only):
    deps=e.inputs_by_device
    clk=next((p for p,k in e.inputs.items() if k==e.clock),None)
    expect(clk is not None,'RAM.CLOCK',clk,'requires one independent clock input')
    ctrl=e.layout.get('memories',{}).get('peripheral_bits',0)
    expect(len(e.sample_pins)==e.layout.get('memories',{}).get('capture_bits',0),
           'CAP.COUNT',None,'invalid number of capture cells')
    # Word-cell returns register their doors in wall_uses. The independently
    # recovered package shafts register every individual wall block there
    # instead. Partition the two by their real block types and check both
    # unions exactly. A package receiver must never stand in for a Q return.
    external = e.external_links
    doors = {link["source"] for link in external.values()}
    posts = {shift(link["observer"], UP, i) for link in external.values()
             for i in range(1, link["height"] + 1)}
    taps = {p for p in e.wall_uses if e.kind(p) == TRAP}
    internal = e.rec.keys() - external.keys()
    expect(external.keys() <= e.rec.keys() and len(doors) == len(external)
           and len(posts) == sum(link["height"] for link in external.values())
           and not doors & taps and not posts & e.memory_walls
           and e.wall_uses == taps | posts and len(internal) == len(taps) == ctrl + len(e.sample_pins)
           and not e.rails, 'RAM.EDGE', None, 'unrecognized feedback domains')
    for kind,valid in [('observer',e.observers),(TRAP,taps | doors),(WALL,e.memory_walls | posts),(BULB,{b for b,o in e.rec.values()})]:
        expect({p for p,v in e.kinds.items() if v==kind}==valid,'RAM.ORPHAN',None,'unrecognized '+kind)
    expect(set(e.locks)==set(e.qpins)|set(e.sample_pins) and e.locks,'RAM.LOCK',None,'every stored bit needs exactly one side lock')
    expect(all(k in {'repeater','lever','redstone_lamp',TIE,'observer',TRAP,BULB,WALL,'comparator'}|TORCH or p not in deps and
               (k.endswith(('_concrete','_terracotta','_wool','_glass')) or k in ('glass','smooth_quartz','polished_deepslate'))
               for p,k in e.kinds.items()),'RAM.DEVICE',None,'unsupported memory primitive')
    states={};samples={}
    for p,name in (e.qpins|e.sample_pins).items():
        expect(len(deps[p])==1 and e.delay[p]==1,'RAM.CELL',p,'1 RT single-data repeater required')
        target=samples if p in e.sample_pins else states
        target[name]=dict(q=p,d=deps[p][0],slave=p,lock=e.locks[p])
        deps[p]=()
    try:order=tuple(TopologicalSorter(deps).static_order())
    except CycleError as err:raise RuleError('RAM.LOOP',err.args[1][0],'unrecognized feedback') from err

    # Discover the first clock reconvergence. A legal one-shot has two
    # disjoint, unary chains. The short arm must be inverting. The long
    # arm must be positive. Low and high stable levels both yield zero.
    pulses={}; origins={}
    arms={clk:(1,0)}
    rel={};inactive={};pred={};arr={};clocked=set()
    data_from_q=set()
    dependencies=defaultdict(list)
    for p in order:
        fan=deps[p]
        inv=e.kind(p) in TORCH
        pol=-1 if inv else 1
        for q in fan:dependencies[q].append(p)
        parent=max(fan,key=arr.get,default=None)
        pred[p]=parent
        arr[p]=arr.get(parent,0)+e.delay.get(p,0)
        if p in e.qpins or any(v in data_from_q for v in fan):data_from_q.add(p)
        raw=[q for q in fan if q in arms]
        tail=[q for q in fan if q in rel]
        if raw:
            expect(len(raw)==len(fan),'RAM.MIX',p,'raw clock mixed into data')
            if len(raw)==1:
                s,t=arms[raw[0]]
                arms[p]=pol*s,t+e.delay[p]
            else:
                expect(len(raw)==2 and inv,'RAM.PULSE',p,'bad pulse former')
                neg,pos=sorted(arms[q] for q in raw)
                expect((neg[0],pos[0])==(-1,1),'RAM.EDGE',p,'pulse polarity')
                width=pos[1]-neg[1]
                expect(width>=4,'RAM.WIDTH',p,'missing or too short positive aperture')
                pulses[p]=width; origins[p]=p
                start=neg[1]+e.delay[p]
                rel[p]=start
                inactive[p]=False
        if tail:
            expect(len(tail)==1,'RAM.SHORT',p,'shared clocks or reconvergence')
            v=tail[0]
            origins[p]=origins[v]
            expect(e.delay[p]<pulses[origins[p]],'RAM.WIDTH',p,'word driver filters the pulse')
            rel[p]=rel[v]+e.delay[p]
            # Three-valued proof of isolation for arbitrary data and address
            # when pulse=0. A high source dominates any OR, including the
            # mounting block of a torch. No assumption of one-hot decoding.
            b=inactive[v] if len(fan)==1 or inactive[v] else None
            inactive[p]=(not b if inv else b) if b is not None else None
        if p in arms or p in rel:clocked.add(p)
    expect(pulses,'RAM.PULSE',clk,'no physical rising-edge generator')
    count=e.layout.get('memories',{}).get('banks',1)+int(bool(ctrl))+int(bool(samples))
    expect(len(pulses)==count,'RAM.PULSE_COUNT',clk,'wrong number of physical bank clocks')
    sinks=set(e.locks.values())
    for p in clocked:
        if p in sinks:
            expect(p in rel and inactive[p] is True and not dependencies[p],
                   'RAM.ISOLATE',p,'word line is not closed throughout idle')
        else:
            expect(dependencies[p] and set(dependencies[p])<=clocked,
                   'RAM.LEAK',p,'clock drives a non-word load')
    expect(sinks<=clocked,'RAM.LOCK',None,'unclocked lock driver')
    for p in e.outputs.values():expect(p not in clocked,'RAM.OUT',p,'clock reaches a lamp')
    for r in [*states.values(),*samples.values()]:
        expect(r['d'] not in clocked,'RAM.DATA',r['d'],'clock drives a data input')
        r['open_rt']=rel[r['lock']]
        r['close_rt']=rel[r['lock']]+pulses[origins[r['lock']]]
    if branches_only:
        commit={origins[r["lock"]] for r in states.values()}
        return deps,[dict(position=k,open_rt=rel[k]) for k in pulses if k in commit]
    # A word from one bank may feed a second bank. Its earliest possible
    # transition must arrive strictly after that second write gate closes,
    # so a simultaneous write uses pre-edge Q, regardless of its value.
    earliest={}
    margins=[]
    for p in order:
        if p in e.qpins:earliest[p]=states[e.qpins[p]]['open_rt']+1
        elif p in data_from_q:
            earliest[p]=min(earliest[q] for q in deps[p] if q in earliest)+e.delay.get(p,0)
    info={}
    if samples:
        from .. import feedback
        order,info=feedback.check(e,states,samples,order,origins,arms,pulses,rel)
    for r in [*states.values(),*samples.values()]:
        paths=[earliest[v] for v in (r['d'],r['lock']) if v in earliest]
        if paths:
            slack=min(paths)-r['close_rt']
            r['hold_rt']=slack
            margins.append((slack,r['q']))
    if margins:
        margin,where=min(margins)
        expect(margin>=3,'RAM.HOLD',where,f'inter-bank margin {margin} RT, need at least 3 RT')

    # Q values are cut at the actual storage repeaters. Evaluate the lock
    # cone at pulse=1. New Q = (lock and Q) or (!lock and D).
    nodes={};positions={};ids={}
    def alloc(pos,op,*pins):
        j=len(nodes)+1
        nodes[j]=[op,list(pins)]
        positions[j]=pos
        return j
    for p in order:
        if p in arms:continue
        if p in pulses:
            ids[p]=alloc(p,'TRUE')
            continue
        args=[ids[v] for v in deps[p]]
        if p in e.qpins:op='STATE'
        elif p in e.inputs:op='IN'
        elif e.kind(p)==TIE:op='FALSE'
        elif e.kind(p) in TORCH:op='NOT'
        else:op='OR' if len(args)>1 else 'BUF'
        if op=='NOT' and len(args)>1:
            args=[alloc(shift(p,e.dirs[p]),'OR',*args)]
        ids[p]=alloc(p,op,*args)
    nex={}
    for name,r in states.items():
        p=r['q'];no_write=ids[r['lock']]
        hold_n=alloc(p,'NOT',ids[p]); data_n=alloc(p,'NOT',ids[r['d']])
        write=alloc(p,'NOT',no_write)
        hold=alloc(p,'NOT',alloc(p,'OR',write,hold_n))
        update=alloc(p,'NOT',alloc(p,'OR',no_write,data_n))
        nex[name]=alloc(p,'OR',hold,update)
    graph=dict(nodes=nodes,positions=positions,clock=e.clock,
        inputs={n:ids[p] for p,n in e.inputs.items() if p!=clk},
        outputs={n:ids[p] for n,p in e.outputs.items()},
        state={n:ids[r['q']] for n,r in states.items()},next=nex)
    # Propagate conservative closure time to the read lamps too. A test may
    # change data/address only after full word closure, never in the aperture.
    for p in order:
        if p in e.qpins:arr[p]=states[e.qpins[p]]['close_rt']+1;pred[p]=e.locks[p]
        elif p in e.sample_pins:arr[p]=samples[e.sample_pins[p]]['close_rt']+1;pred[p]=e.locks[p]
        elif deps[p]:
            pred[p]=max(deps[p],key=arr.get)
            arr[p]=arr[pred[p]]+e.delay.get(p,0)
    end=max(arr,key=arr.get)
    crit=[]
    while end is not None:
        crit.append([*end,e.kind(end)])
        end=pred[end]
    delays=[r['open_rt'] for r in states.values()]
    rt=max(arr.values())
    root_latency=arms[tuple(e.oscillator['root'])][1] if e.oscillator else 0
    timings=dict(sinks=len(states)+len(samples),devices=len(clocked),insertion_rt=max(delays)-root_latency,
        skew_rt=max(delays)-min(delays),pulse_width_rt=min(pulses.values()),pulse_source=next(iter(pulses)),
        last_close_rt=max(r['close_rt'] for r in states.values()),banks=len(pulses),
        manual_to_root_rt=root_latency,source=e.osc_stats,
        pulse_sources=[dict(position=k,open_rt=rel[k]-root_latency,width_rt=v) for k,v in pulses.items()],
        bank_skew_rt=max(rel[p] for p in pulses)-min(rel[p] for p in pulses),
        min_interbank_hold_rt=min(margins)[0] if margins else None,**info)
    stats=dict(devices=len(order),materials=dict(Counter(e.kinds.values())),blocks=len(e.b),
        delay_rt=rt,critical_path=crit[::-1],settle_gt=rt*2+4,max_dust=0,
        clocked_bits=len(states),edge_receivers=len(e.rec),rail_blocks=0,clock_paths=states,
        cts=timings,clock_skew_rt=timings['skew_rt'])
    if samples:stats['capture_paths']=samples
    return Result(graph,stats,tuple(nodes),deps,ids)
