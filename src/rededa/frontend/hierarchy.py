"""Top-level synthesis around hard memories, packaging and closure."""
from __future__ import annotations
from pathlib import Path
import hashlib
import json
import random
import shutil
import time

from .. import (macro_rtl,macrogen,assembly,die,emission,patterns,formal,qualify,
               optimize,macro_view,retention)
from ..export import dump

GENERIC_ROM="""module rededa_rom #(
    parameter integer DEPTH=16, WIDTH=8,
    parameter [DEPTH*WIDTH-1:0] INIT=0
) (
    input wire [$clog2(DEPTH)-1:0] addr,
    output reg [WIDTH-1:0] data
);
    integer r;
    always @* begin
        data = {WIDTH{1'b0}};
        for (r=0; r<DEPTH; r=r+1)
            if (addr == r) data = INIT[r*WIDTH +: WIDTH];
    end
endmodule
"""


def catalog(sources):
    """Accept a generator spec, a master directory, or a full macro library."""
    specs={};refs={}
    def register(s,src=None):
        if s.name in specs and specs[s.name]!=s:raise ValueError('conflicting master definitions: '+s.name)
        specs[s.name]=s
        if src:refs[s.name]=src
    for path in map(Path,sources):
        if path.is_dir():path=path/('library.json' if (path/'library.json').exists() else 'manifest.json')
        data=qualify.read(path)
        if isinstance(data,list):
            for entry in data:register(macrogen.from_dict(entry,path.parent))
        elif data.get('format')=='rededa/catalog-1':
            for entry in data['masters']:
                folder=(path.parent/entry['path']).resolve()
                if not folder.is_relative_to(path.parent.resolve()):raise ValueError('invalid master path')
                if macrogen.digest(folder/'manifest.json')!=entry['manifest_sha256']:
                    raise ValueError('corrupt macro manifest')
                a=macrogen.load(folder);register(a.spec,folder)
        elif data.get('format')=='rededa/library-1':
            a=macrogen.load(path.parent);register(a.spec,path.parent.resolve())
        else:register(macrogen.from_dict(data,path.parent))
    return specs,refs


def reference_models(design, specs):
    """Behavioral definitions used by both the reference proof and response pipelines."""
    from ..pnr import dualport, multiport
    generic = dict(sram=macrogen.GENERIC_RAM, rom=GENERIC_ROM,
                   sram_1r1w=dualport.GENERIC, sram_2r1w=multiport.GENERIC)
    models = {}
    for inst in design.instances:
        if getattr(inst, "inferred", False):
            continue
        if inst.module in macro_rtl._GENERIC:
            model = generic[inst.kind]
            if inst.module.startswith("minechip_"):
                model = model.replace("module rededa_", "module minechip_", 1)
        else:
            model = specs[inst.module].model
        models[inst.module] = model
    return models


def realize(design,specs,refs,out,timeout_ms,proof_engine='redproof-native'):
    used={};links={};copies={};models=reference_models(design,specs)
    for inst in design.instances:
        if inst.module in macro_rtl._GENERIC:
            words=tuple(getattr(inst,'words',()))
            suffix='_'+hashlib.sha256(json.dumps(words).encode()).hexdigest()[:10] if words else ''
            spec=macrogen.Spec(inst.kind,inst.depth,inst.width,
                 f'mc_{inst.kind}_{inst.depth}x{inst.width}'+suffix,words)
        else:
            spec=specs[inst.module]
        name=spec.name
        if name not in used:
            folder=out/'masters'/name
            if name in refs and refs[name].resolve()!=folder.resolve():
                if folder.exists():raise ValueError('existing imported master folder')
                # Copy only known data views from a verified local master.
                src_root=refs[name].resolve()
                manifest=qualify.read(src_root/'manifest.json')
                formal.engine_for(qualify.read(src_root/'formal/equivalence.json'),proof_engine)
                for rel in [*manifest['files'],'manifest.json']:
                    if ('\\' in rel or ':' in rel or any(k in ('','.','..') for k in rel.split('/'))
                            or rel=='manifest.json' and rel in manifest['files']):
                        raise ValueError('invalid library view path')
                    src=src_root/rel
                    if src.resolve()!=src or not src.is_file():
                        raise ValueError('invalid library file')
                    if rel!='manifest.json' and macrogen.digest(src)!=manifest['files'][rel]:
                        raise ValueError('changed memory view: '+rel)
                    dest=folder/rel
                    if dest.exists() or dest.resolve()!=dest.absolute() or not dest.resolve().is_relative_to(out.resolve()):
                        raise ValueError('invalid view path')
                    dest.parent.mkdir(exist_ok=True,parents=True)
                    shutil.copyfile(src,dest)
                status='imported'
            elif (folder/'manifest.json').exists():status='cached'
            else:
                macrogen.generate(spec,folder,timeout_ms=timeout_ms,proof_engine=proof_engine)
                status='generated'
            master=macrogen.load(folder)
            if master.spec!=spec:raise ValueError('mismatched macro variant')
            used[name]=master
            copies[name]=dict(**spec.descriptor,source=status,path='masters/'+name,
                     manifest_sha256=macrogen.digest(folder/'manifest.json'),size=master.size)
        if used[name].spec!=spec:raise ValueError('ambiguous cell name')
        links[inst.path]=used[name]
    dump(out/'library.json',dict(format='rededa/catalog-1',masters=list(copies.values())))
    if not models:return links,None
    model=out/'memory-models.v'
    model.write_text('\n'.join(models.values()),encoding='utf8')
    return links,model


def search(design,masters,tech,opt,rows,bank_limit=None,*,workdir=None,return_path="auto",anchors=None):
    from itertools import product
    if opt.io!='pads':raise ValueError('memory assemblies require accessible package pads')
    if opt.clock_source=='ring' and not design.clock:raise ValueError('no clocked logic to drive')
    automatic=opt.clock_source=='ring' or (opt.clock_source=='auto' and bool(design.registers))
    mode_list=[opt.mapper] if opt.mapper not in ('auto','refine') else (
        ['factor'] if opt.effort=='fast' else ['factor','cut4d','cut3'] if opt.effort=='normal'
        else ['factor','cut4d','cut3','sop','parity'])
    n=len(design.instances)
    candidates={}
    if opt.mapper=='select' or (opt.mapper in ('auto','refine') and opt.effort!='fast' and design.registers):
        from .. import selection
        candidates=selection.candidates(design.graph,tech['fanin'],
                    limit=1 if opt.effort=='fast' else 3 if opt.effort=='normal' else 5,objective=opt.objective)
        mode_list=list(candidates)+([] if opt.mapper=='select' else mode_list)
    elif opt.mapper.startswith('abc-'):
        from .. import abcmap
        candidates[opt.mapper]=abcmap.cover(design.graph,opt.mapper,tech['fanin'])
    if opt.mapper=='refine':
        from .. import native_refine
        extra=native_refine.candidates(design.graph,tech['fanin'],limit=1 if opt.effort=='fast' else 2,objective=opt.objective)
        candidates.update(extra)
        mode_list.extend(extra)
    elif opt.mapper.startswith('refine-'):
        from .. import native_refine
        candidates[opt.mapper]=native_refine.cover(design.graph,opt.mapper,tech['fanin'],objective=opt.objective)
    if opt.mapper=='portfolio':
        from ..synth.selection import estimate
        candidates=optimize.portfolio(design.graph,tech['fanin'],opt,workdir=workdir)
        ranked=sorted(candidates,key=lambda k:estimate(candidates[k],opt.objective))
        keep={'fast':1,'normal':3,'high':9}[opt.effort]
        mode_list=[k for prefix in ('select-','abc-') for k in
                   [m for m in ranked if m.startswith(prefix)][:keep]]+['factor','cut4d']
    if bank_limit is None:
        limits=[0] if opt.effort=='fast' or n<2 else [0,1] if n<4 else [0,2,1]
    else:limits=[bank_limit]
    mirrors=['pair'] if opt.effort=='fast' or n==1 else ['pair','normal']
    orders=['normal','reverse'] if opt.effort=='high' and n>1 else ['normal']
    # A strictly serial address chain cannot be mirrored as pairs or
    # separated into more tiers. Avoid re-routing identical arrangements.
    parallel=max((len(t.reads) for t in design.islands),default=0)
    single_file=parallel<=1
    if not single_file and bank_limit is None and 0 in limits:
        limits=[k for k in limits if k<parallel]
    if single_file:
        mirrors=['normal'];orders=['normal'];limits=limits[:1]
    paths=[return_path] if return_path!='auto' else ['column']
    if return_path=='auto' and design.clock and (design.registers or any(t.level>0 for t in design.islands)) and opt.router!='classic':
        paths=['wall','column'] if opt.effort!='fast' else ['column']
    best=None;best_rank=None
    for limit in limits:
        for order in orders:
            for mirror in mirrors:
                if limit==1 and mirror=='normal' and 'pair' in mirrors:continue
                for mode,path in product(mode_list,paths):
                    r=dict(mapper=mode,topology='macro-assembly',orientation=mirror,
                           bank_limit=limit,order=order,return_path=path)
                    rows.append(r)
                    try:
                        def make(half,*,dense=True):
                            return assembly.build(design,masters,tech,mode=mode,mirror=mirror,
                                base=max(74 if automatic else 66,opt.base),max_banks=limit,order=order,half=half,dense=dense,
                                mapped=candidates.get(mode),return_path=path,anchors=anchors)
                        dense=opt.router!='classic'
                        try:
                            chip,phy=make(150 if automatic else 0,dense=dense)
                        except ValueError as first:
                            if not dense:raise
                            dense=False
                            r['fallback']=str(first)
                            chip,phy=make(150 if automatic else 0,dense=False)
                        r['channels']='packed' if dense else 'classic'
                        if automatic:
                            tree=phy.stats['cts']
                            minimum=max(18,tree['last_close_rt']+8,(phy.stats['delay_rt']+19)//2)
                            if opt.half_rt and opt.half_rt<minimum:raise ValueError('oscillator too fast for the memory array')
                            chip,phy=make(opt.half_rt or minimum,dense=dense)
                            r['period_gt']=chip.oscillator['period_gt']
                        if anchors:
                            from ..pnr.incremental import check_positions
                            check_positions(anchors,chip.instances)
                        s=phy.stats
                        r['pulse_skew_rt']=s['cts'].get('commit_skew_rt',s['cts'].get('bank_skew_rt',0))
                        row=dict(area=chip.area,volume=chip.volume,size=chip.size,blocks=len(chip.blocks),
                            active=s['devices'],stages=chip.depth,delay_rt=s['delay_rt'],gates=len(chip.c.gates),
                            hold_buffers_rt=chip.delay,vias=len(chip.vias),captures=len(chip.captures))
                        r.update(row)
                        from ..synth.constraints import check_candidate
                        from ..synth import wallclock
                        wallclock.candidate(r,chip,phy,opt,tech,memory=True)
                        check_candidate(r,opt)
                        r['score']=optimize.score(r,opt.objective)
                        rank=optimize.rank(r,opt.objective)
                        if best is None or rank<best_rank:
                            best=r,chip,phy
                            best_rank=rank
                    except ValueError as e:r['rejected']=str(e)
    if not best:raise ValueError('no legal chip assembly: '+'; '.join(dict.fromkeys(r.get('rejected','') for r in rows)))
    optimize.pareto(rows)
    best[0]['selected']=True
    return best


def vectors(out,oracle,trace,limit,cycles):
    """Generated and supplied workloads share an independently evaluated oracle."""
    from .. import coverage
    p=coverage.generate(out,oracle,limit=limit,cycles=cycles,trace=trace) or oracle.generate(limit,trace,cycles)
    if trace and Path(trace).suffix=='.csv':
        raw=retention._csv(Path(trace))[:cycles]
        if raw and 'drive' in raw[0]:
            for i,row in enumerate(raw):
                if (row.get('expected') and row['expected']!=p.vectors[i][1] or
                    row.get('expected_q') and row['expected_q']!=p.states[i]):
                    raise ValueError(f'independent workload disagrees with RTL at sample {i}')
        shutil.copyfile(trace,out/'trace.csv')
    if not oracle.clock:return p
    zero='0'*(1+oracle.n)
    if p.vectors[-1][0]!=zero:
        p.vectors.append((zero,oracle.step(zero[:-1],p.states[-1])[0]))
        p.states.append(p.states[-1])
    p.restore=False
    state=p.states[-1]
    extra=Path(trace).with_suffix('.readback.csv') if trace and Path(trace).suffix=='.csv' and cycles is None else None
    if extra and extra.exists():
        rows=retention._csv(extra)
        if any(r['expected_q']!=state for r in rows):raise ValueError('readback changes Q')
        data=[r['drive'] for r in rows]
        gold=[r['expected'] for r in rows]
    else:
        # No clock toggles. Probe the same external pins after cold reload.
        rng=random.Random(2604)
        data=[zero]
        data.extend(patterns.word(rng.getrandbits(oracle.n),oracle.n)+'0' for _ in range(min(32,limit)))
        data.append(zero)
        gold=None
    if not data or data[0]!=zero or data[-1]!=zero:raise ValueError('readback must park the package')
    samples=[]
    for i,a in enumerate(data):
        if len(a)!=len(zero) or not a.endswith('0') or set(a)-set('01'):
            raise ValueError('reload may not open the write clock')
        y=oracle.step(a[:-1],state)[0]
        if gold and y!=gold[i]:raise ValueError('readback conflicts with RTL')
        samples.append([a,y,state])
    dump(out/'cold-program.json',dict(final_q=state,samples=samples))
    return p


def build_rtl(files,top,out,opt,tech,*,libraries=(),bank_limit=None,parameters=None,include_dirs=(),return_path="auto",
              defines=(),timeout_ms=60000,limit=512,trace=None,cycles=None,display=True,world_name=None,
              auto_edges=48,auto_inputs=None,design=None,proof_engine='redproof-native',frontend='native',reuse_macros=None):
    start=time.perf_counter()
    out=Path(out)
    out.mkdir(exist_ok=True,parents=True)
    kw=dict(parameters=parameters or {},include_dirs=include_dirs,defines=defines)
    from ..pnr import incremental
    if reuse_macros:
        parent=incremental.prepare(reuse_macros,out,tech)
        libraries=[*libraries,parent]
    specs,refs=catalog(libraries)
    d=design or macro_rtl.split(files,top,[s.descriptor for s in specs.values()],allow_registers=True,frontend=frontend,**kw)
    if not d.instances:raise ValueError('no memory instances found in the selected top')
    print(f'{top} | {len(d.instances)} memory instances | {len(d.state_bits)} state bits | {len(d.inputs)} data inputs',flush=True)
    masters,model=realize(d,specs,refs,out,timeout_ms,proof_engine)
    fixed=incremental.anchors(out,masters) if reuse_macros else {}
    source=list(map(Path,files))
    if model is not None:source.append(model)
    (out/'input.sv').write_bytes(b'\n'.join(p.read_bytes() for p in source))
    dump(out/'recipe.json',dict(top=top,files=[p.name for p in source],parameters=kw['parameters'],
         defines=defines,display=display,proof_engine=proof_engine,frontend=frontend,physical=dict(macro=('inferred' if design else 'chip'),base=opt.base,bank_limit=bank_limit,
                mapper=opt.mapper,effort=opt.effort,objective=opt.objective,clock_source=opt.clock_source,
                half_rt=opt.half_rt,router=opt.router,return_path=return_path),trace=Path(trace).name if trace else None,
         limit=limit,cycles=cycles,auto_edges=auto_edges,auto_inputs=auto_inputs,**({'reuse':'reuse'} if fixed else {})))
    dump(out/'process.json',tech)
    rows=[]
    try:row,p,phy=search(d,masters,tech,opt,rows,bank_limit,workdir=out/'abcmap',return_path=return_path,anchors=fixed)
    finally:dump(out/'candidates.json',rows)
    net=p.c.as_dict()
    net['instances']=p.instances
    dump(out/'netlist.json',net)
    dump(out/'physical.json',phy.graph)
    dump(out/'pin-map.json',p.pad_result)
    proof=formal.prove(source,top,phy.graph,out/'formal',timeout_ms=timeout_ms,proof_engine=proof_engine,**kw)
    if proof['status']!='PROVED':
        raise ValueError(f"top-level equivalence {proof['status']}, see {out/'formal'}")
    oracle=patterns.Oracle(out,top,p.plan.c)
    program=vectors(out,oracle,trace,limit,cycles)
    period=2*phy.stats['delay_rt']+tech['clock_guard_gt']+4
    dump(out/'vectors.json',program.vectors);dump(out/'states.json',program.states)
    data=emission.chip_files(p,top,out,program.vectors,period,program=program,display=display)
    initial=oracle.step('0'*len(d.inputs),'0'*len(d.state_bits))[0]
    data.update(idle_outputs=dict(zip(d.outputs,map(int,initial),strict=True)))
    if world_name:data['world_name']=world_name
    data['blocks']=data.pop('blocks')
    dump(out/'layout.json',data)
    floor=die.manifest(data)
    floor['timing']=dict(period_rt=(period+1)//2,read_rt=phy.stats['delay_rt'])
    dump(out/'floorplan.json',floor)
    from .. import macrocheck
    dump(out/'macro-lvs.json',macrocheck.verify(out))
    macrogen.bundle(out)
    from minechip.paths import desktop_mode
    if not desktop_mode():
        macro_view.render(out)
    dump(out/'lab.json',dict(fast=True,dynamic=True,forceChunks=True,keepChunks=True,failFast=True,
            maxTicks=max(2*period,512),settleTicks=max(3*period,1024),quietTicks=14,minTicks=16,
            heapMB=2350,timeoutSeconds=3600))
    report=dict(**phy.stats,format='weave/2',top=top,engine='abc' if row['mapper'].startswith('abc-') else 'native',stages=p.depth,size=p.size,
        area=p.area,volume=p.volume,vias=len(p.vias),registers=len(p.registers),core=row,
        die=data['die'],core_box=data['core'],macro_instances=len(p.instances),
        masters=len(set(i['master'] for i in p.instances)),objective=opt.objective,period_gt=period,
        formal=proof,drc_errors=0,pads={k:v for k,v in p.pad_result.items() if k!='pins'},
        timing_scope='stable package inputs through write closure and read propagation',
        game={'status':'NOT_RUN'},clock=d.clock,vectors=len(program.vectors),coverage=program.coverage,
        clock_edges=program.edges,trace=program.label,return_to_zero=program.restore,transitions=0,
        elapsed_s=round(time.perf_counter()-start,3))
    if fixed:
        report['incremental']=incremental.record(out,data)
        print(f"Reused {len(fixed)} frozen instances | {report['incremental']['reused_blocks']:,} blocks",flush=True)
    if display:report['display']=data['display']
    if p.oscillator:
        automatic_test(out,data,oracle,auto_edges,auto_inputs,phy.stats['cts'])
        report['autonomous']=dict(status='NOT_RUN',period_gt=p.oscillator['period_gt'],mode='aperture')
    dump(out/'report.json',report)
    print(f"{row['mapper']} | {p.size} | {len(p.blocks):,} blocks | {p.area} area | {row['delay_rt']} RT | PROVED | {len(program.vectors)} vectors",flush=True)
    return report


def cold_reload(out,world,key):
    """Reload the actual written game, clock parked, without installation."""
    from .. import anvil
    program=qualify.read(out/'cold-program.json')
    layout=qualify.read(out/'layout.json')
    stage=out/'cold'/key
    stage.mkdir(parents=True,exist_ok=False)
    q=program['final_q'];samples=program['samples']
    final=[s.split()[1:] for s in (out/'test.txt').read_text().splitlines() if s.startswith('test ')][-1]
    if not samples or final!=samples[0] or samples[-1]!=samples[0] or set(final[0])!={'0'}:
        raise ValueError('reload boundary must match the last quiescent vector')
    if any(state!=q or not word.endswith('0') for word,_,state in samples):
        raise ValueError('cold admission requires a stable state and low clock')
    inputs=dict.fromkeys(layout['inputs'],0)
    state=dict(zip(layout['registers'],map(int,q),strict=True))
    lamps=dict(zip(layout['outputs'],map(int,final[1]),strict=True))
    def audit(source,name):
        result=anvil.audit(source,{**layout,'idle_state':state,'idle_outputs':lamps})
        dump(stage/(name+'.json'),result)
        if (result['status']!='PASS' or result['idle']['inputs']!=inputs or
            result['idle']['registers']!=state or result['idle']['outputs']!=lamps or
            result['idle']['pending_ticks']!=0):raise ValueError('macro assembly state was not retained '+name)
        return result['snapshot_sha256']
    before=audit(world,'before')
    cfg=qualify.read(out/'lab.json');cfg.update(requireZero=False,failFast=True)
    dump(stage/'lab.json',cfg)
    head=[s for s in (out/'test.txt').read_text().splitlines() if not s.startswith('test ')]
    (stage/'test.txt').write_text('\n'.join(head+['test '+' '.join(t) for t in samples])+'\n',encoding='ascii')
    shutil.copyfile(out/'place.mcfunction',stage/'place.mcfunction')
    trial=qualify.run_lab(stage,'cold_'+key,reload=world)
    for fname in ('samples.csv','timing.csv','states.csv','activity.csv','events.csv','initial.csv','status.json','readback.txt'):
        dest='retained.csv' if fname=='samples.csv' else 'retained_'+fname
        shutil.copyfile(trial/fname,stage/dest)
    count=retention._verify_evidence(stage,samples)
    after=audit(trial/'saves/chip','after')
    if before!=after:raise ValueError('cold sweep changed the persisted logic or state')
    result=dict(status='PASS',vectors=count,final_q=q,set_bits=q.count('1'),before_sha256=before,after_sha256=after,
            identical_snapshots=True,evidence='cold/'+key,writes=0,clock_edges=0,
            source_take=world.parent.parent.name,reload_take=trial.name)
    dump(stage/'summary.json',result)
    return result



def automatic_test(out,layout,oracle,edges,auto_inputs,tree):
    """The fixture only operates RUN. It never creates a timed clock train."""
    if not 4<=edges<=65536:raise ValueError('automatic testing needs 4..65536 active edges')
    data=auto_inputs if auto_inputs is not None else '0'*oracle.n
    if len(data)!=oracle.n or set(data)-set('01'):raise ValueError('bad automatic data input vector')
    q='0'*oracle.m
    expected=[]
    for i in range(edges):
        q=oracle.step(data,q)[1]
        expected.append(dict(q=q,out=oracle.step(data,q)[0]))
    spec=dict(layout['oscillator'])
    period=spec['period_gt']
    pulses=[dict(name=f'P{i}',pos=p['position'],delay_gt=2*p['open_rt'],width_gt=2*p['width_rt'])
            for i,p in enumerate(tree['pulse_sources'])]
    spec.update(mode='aperture',pulses=pulses,inputs=data+'0',expected=expected,
              minPeriod=period,maxPeriod=period,sampleDelay=period-8,
              pauseAfter=edges//2,pauseTicks=period)
    dump(out/'osc.json',spec)
