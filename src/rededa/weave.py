"""CLI orchestration for the Weave process. Each stage has a persisted boundary."""
from __future__ import annotations
import argparse, json, sys, re, time, uuid, shutil
from pathlib import Path
from dataclasses import asdict, fields
from . import rtl,optimize,formal,patterns,emission,qualify,lvs,inspector
from .export import dump

from minechip.paths import ROOT, PROCESS as PDK


def load_process(path):
    process=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if (process['pitch']!=2 or process['layer_height']!=4 or not 2<=process['fanin']<=8
        or process['rail_max']!=9 or process['clock_guard_gt']<12):
        raise ValueError('geometry is incompatible with the two-block-pitch Java process')
    return process


def compile_chip(paths,top,out,opts=None,*,process=PDK,parameters=None,include_dirs=(),defines=(),
                 adder='auto',case_style='priority',limit=512,trace=None,cycles=None,
                 display=True,timeout_ms=60000,world_name=None,auto_edges=24,auto_inputs=None,macro='auto',power_on=False,
                 libraries=(),bank_limit=None,return_path='auto',wall_budget=None):
    opts=opts or optimize.Options()
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',top):raise ValueError('invalid top name')
    if not 2<=limit<=65536 or (cycles is not None and not 1<=cycles<=65536):
        raise ValueError('invalid sample bounds')
    if opts.padding<0 or opts.iters<1 or opts.radius<1:raise ValueError('invalid routing bounds')
    files=[Path(paths)] if isinstance(paths,(str,Path)) else list(map(Path,paths))
    out=Path(out);out.mkdir(exist_ok=True,parents=True)
    if (out/'report.json').is_file():raise ValueError('choose a fresh --out directory to preserve previous evidence')
    t=time.perf_counter()
    tech=load_process(process)
    opts_kw=dict(parameters=parameters or {},include_dirs=include_dirs,defines=defines)
    if macro not in ('auto','logic','sram','rom','chip','inferred'):raise ValueError('unknown macro')
    if bank_limit is not None and bank_limit<1:raise ValueError('at least one bank per tier is required')
    if return_path not in ('auto','column','wall','critical'):raise ValueError('unknown controller return path')
    replay={}
    if opts.floorplan:
        from .checkpoint import settings
        replay=settings(opts.floorplan)
        if return_path=='auto':
            return_path=replay.get('return_path','auto')
            if wall_budget is None:wall_budget=replay.get('wall_budget')
    if wall_budget is not None and return_path!='critical':raise ValueError('use --wall-budget with --return-path critical')
    src='\n'.join(f.read_text(encoding='utf-8-sig') for f in files)
    clean=re.sub(r'/\*.*?\*/|//[^\n]*',' ',src,flags=re.S)
    if macro in ('auto','chip') and not libraries:
        from .masterbook import bindings
        libraries=bindings(clean)
    if macro=='chip' or (macro=='auto' and (libraries or re.search(r'\b(?:minechip|rededa)_(sram|sram_1r1w|sram_2r1w|rom)\b',clean))):
        if return_path=='critical':raise ValueError('critical returns require a folded register grid, use auto or wall for memory assemblies')
        from . import hierarchy
        return hierarchy.build_rtl(files,top,out,opts,tech,libraries=libraries,bank_limit=bank_limit,return_path=return_path,
             display=display,timeout_ms=timeout_ms,world_name=world_name,trace=trace,limit=limit,cycles=cycles,
             auto_edges=auto_edges,auto_inputs=auto_inputs,**opts_kw)
    if macro=='auto' and not trace and not opts.grid and not re.search(r'\b(posedge|negedge)\b',clean) and (
            re.search(r'\$readmem[hb]\s*\(',clean) or
            (re.search(r'\bcase\s*\(',clean) and re.search(r'\bfunction\b',clean) and
             re.search(r'[/\%]\s*\d+',clean))):
        macro='rom'
    if macro=='rom':
        if return_path=='critical':raise ValueError('critical returns require a folded register grid, ROM uses a dedicated matrix')
        from . import rom
        if trace is not None or opts.grid or opts.clock_source=='ring':
            raise ValueError('ROM uses its own matrix and exhaustive address verification')
        return rom.build_rtl(files,top,out,base=opts.base,display=display,timeout_ms=timeout_ms,
                             world_name=world_name,**opts_kw)
    inferred=None
    def assemble_inferred():
        if return_path=='critical':raise ValueError('critical returns require a folded register grid, use auto or wall for memory assemblies')
        from . import hierarchy
        return hierarchy.build_rtl(files,top,out,opts,tech,design=inferred,bank_limit=bank_limit,return_path=return_path,
             display=display,timeout_ms=timeout_ms,world_name=world_name,trace=trace,limit=limit,cycles=cycles,
             auto_edges=auto_edges,auto_inputs=auto_inputs,**opts_kw)
    if macro=='inferred' or (macro=='auto' and opts.io=='pads' and not opts.grid and
             ('`include' in clean or re.search(r'\]\s*<=|\+\s*:|\bcase\s*\(|\b(?:localparam|parameter)\s+[^;]*\[',clean))):
        from . import arrayinfer
        inferred=arrayinfer.split(files,top,allow_feedback=True,allow_dual=True,allow_two_reads=True,allow_rom=True,**opts_kw)
        if macro=='inferred' and inferred is None:
            raise ValueError('cannot prove a supported synchronous SRAM interface for this array')
        # Prefer the dedicated, exhaustive word sweep for a whole-chip RAM.
        if inferred and (macro=='inferred' or inferred.registers or len(inferred.instances)>1 or
                         any(i.kind in ('sram_1r1w','sram_2r1w') for i in inferred.instances) or trace or opts.clock_source=='ring'):
            return assemble_inferred()
    g=rtl.read_design(files,top,adder=adder,case_style=case_style,**opts_kw)
    if macro in ('auto','sram'):
        from . import sram
        if macro=='sram' or (sram.dimensions(g) and not trace and not opts.grid and opts.clock_source!='ring'):
            if return_path=='critical':raise ValueError('critical returns require a folded register grid, SRAM uses a dedicated matrix')
            if trace is not None or opts.grid or opts.clock_source=='ring':
                raise ValueError('SRAM uses an externally clocked array and its own read/write workload')
            return sram.build_rtl(files,top,out,base=max(76,opts.base),display=display,timeout_ms=timeout_ms,
                                  world_name=world_name,g=g,process=tech,**opts_kw)
    if inferred:return assemble_inferred()
    dump(out/'process.json',tech)
    dump(out/'recipe.json',dict(top=top,files=[f.name for f in files],parameters=parameters or {},defines=defines,
        adder=adder,case_style=case_style,limit=limit,cycles=cycles,display=display,
        trace=Path(trace).name if trace else None,auto_edges=auto_edges,auto_inputs=auto_inputs,
        power_on=power_on,physical={**asdict(opts),'return_path':return_path,'wall_budget':wall_budget}))
    (out/'input.sv').write_bytes(b'\n'.join(f.read_bytes() for f in files))
    print(f'{top} | {len(g.nodes)} RTL nodes | {len(g.inputs)} data inputs | {len(g.state_bits)} state bits | {len(g.outputs)} outputs',flush=True)
    rows=[]
    try:
        row,chip,physical=optimize.search(g,tech,opts,rows,workdir=out/'abcmap',return_path=return_path,wall_budget=wall_budget)
    finally:dump(out/'candidates.json',rows)
    c=chip.plan.c
    stats=physical.stats
    dump(out/'netlist.json',c.as_dict())
    if chip.packed:
        from .checkpoint import encode
        route=encode(chip.pack,row['mapper'],row['schedule'],row['padding'])
        if row['mapper'].startswith(('refine-','select-')):
            route['mapping_objective']=replay.get('mapping_objective',opts.objective)
        if chip.clock:
            policy=row.get('vertical_policy',return_path)
            route['return_path']='column' if policy=='auto' else policy
            if policy=='critical' and wall_budget is not None:
                route['wall_budget']=wall_budget
        dump(out/'route.json',route)
    dump(out/'physical.json',physical.graph)
    if chip.pads:dump(out/'pin-map.json',chip.pad_result)
    proof=formal.prove(files,top,physical.graph,out/'formal',timeout_ms=timeout_ms,**opts_kw)
    period=max(64,2*stats['delay_rt']+tech['clock_guard_gt']+4)
    report=dict(**stats,top=top,engine='abc' if row['mapper'].startswith('abc-') else 'native',format='weave/2',stages=chip.depth,area=chip.area,
        volume=chip.volume,size=chip.size,vias=len(chip.vias),registers=len(c.state),core=row,
        objective=opts.objective,period_gt=period,formal=proof,drc_errors=0,
        timing_scope='stable binary levels, inputs held to quiescence',game={'status':'NOT_RUN'})
    dump(out/'report.json',report)
    if proof['status']!='PROVED':
        raise ValueError(f"equivalence {proof['status']}: {proof.get('reason','see counterexample.json')} ({out/'formal'})")
    oracle=patterns.Oracle(out,top,c)
    prog=oracle.generate(limit,trace,cycles)
    if not prog.vectors or any(len(a)!=len(chip.inputs) or len(b)!=len(chip.outputs) for a,b in prog.vectors):
        raise ValueError('empty or malformed test program')
    report.update(vectors=len(prog.vectors),coverage=prog.coverage,clock_edges=prog.edges,
                  trace=prog.label,return_to_zero=prog.restore,transitions=prog.exhaustive if chip.clock else 0,
                  clock=chip.clock)
    if chip.pads:report['pads']={k:v for k,v in chip.pad_result.items() if k!='pins'}
    if chip.die:report['pre_breakout']=chip.die
    if trace and Path(trace).is_file():shutil.copyfile(trace,out/'trace.csv')
    dump(out/'vectors.json',prog.vectors)
    dump(out/'states.json',prog.states)
    data=emission.chip_files(chip,top,out,prog.vectors,period,program=prog,display=display)
    initial=oracle.step('0'*len(c.inputs),'0'*len(c.state))[0]
    data['idle_outputs']=dict(zip(c.outputs,map(int,initial),strict=True))
    if world_name:data['world_name']=world_name
    if chip.oscillator:
        generate_clock_test(out,data,oracle,auto_edges,auto_inputs,power_on)
        report['autonomous']=dict(status='NOT_RUN',period_gt=chip.oscillator['period_gt'])
    data['blocks']=data.pop('blocks')
    dump(out/'layout.json',data)
    if display:report['display']=data['display']
    cfg=dict(fast=True,dynamic=True,forceChunks=True,keepChunks=True,
             maxTicks=max(period*2,512),settleTicks=max(period*3,1024),quietTicks=14,minTicks=16,
             failFast=True,heapMB=2700 if chip.area>10000 else 2200,timeoutSeconds=1800)
    dump(out/'lab.json',cfg)
    report['elapsed_s']=round(time.perf_counter()-t,3)
    dump(out/'report.json',report)
    print(f"{row['mapper']} / {row['topology']} | {chip.size} | {len(chip.blocks):,} blocks | area {chip.area:,} | volume {chip.volume:,} | {stats['delay_rt']} RT | {proof['status']} | {len(prog.vectors)} samples",flush=True)
    return report


def generate_clock_test(out,data,oracle,edges,auto_inputs=None,power_on=False):
    if edges<4:raise ValueError('automatic clock qualification needs at least four edges')
    signal=dict(data['oscillator'])
    period=signal['period_gt']
    controls=list(oracle.c.inputs)
    front=''.join('1' if k.lower() in ('run','en','enable','ce') else '0' for k in controls)
    if auto_inputs is not None:
        if len(auto_inputs)!=len(controls) or set(auto_inputs)-set('01'):
            raise ValueError(f'--auto-inputs expects bits in this order: {controls}')
        front=auto_inputs
    q='0'*oracle.m
    resets=[k for k in controls if k.lower() in ('reset','rst','i_rst')]
    if resets and not power_on:
        pin=resets[0]
        reset=list(front);reset[controls.index(pin)]='1'
        q=oracle.step(''.join(reset),q)[1]
        signal.update(reset=data['inputs'][pin],resetQ=q)
    locks=[dict(name=k,master=r['master'],slave=r['slave']) for k,r in data['registers'].items()]
    expected=[]
    for j in range(edges):
        q=oracle.step(front,q)[1]
        lamps=oracle.step(front,q)[0]
        expected.append(dict(q=q,out=lamps))
    signal.update(registers=locks,minPeriod=period,maxPeriod=period,sampleDelay=period-8,
                  pauseAfter=edges//2,pauseTicks=period,maxSkew=0,inputs=front+'0',expected=expected)
    dump(out/'osc.json',signal)


def release(out,install=True,runs=2):
    from . import closure
    r=qualify.read(out/'report.json')
    if r.get('formal',{}).get('status')!='PROVED':raise ValueError('proof gate is not green')
    if r['game']['status']=='PASS':raise ValueError('already qualified, preserve the trace and use a fresh output directory')
    contract=closure.gate(out,derive=True)
    if not contract.get('pads') or contract['pads'].get('status')!='PASS':
        raise ValueError('A released chip needs verified perimeter IO pads. Recompile with --io pads')
    r['game']={'status':'RUNNING'}
    dump(out/'report.json',r)
    closure.publish(out,contract)
    try:
        r['game'],r['activity']=qualify.run(out,install=False,stress=runs)
        if r['game'].get('autonomous'):r['autonomous']=r['game']['autonomous']
        dump(out/'report.json',r)
        status=closure.certify(out)
        if status.get("status")!="CLOSED" or not status.get("archive_sha256"):
            raise ValueError("archive did not pass the complete signoff gate")
        print(status['status'],'|',out/'closure.json',flush=True)
        if install:
            sha=status['archive_sha256']
            r['game']['save']=qualify.install_archive(out,r,sha)
    except BaseException as e:
        r['game']={'status':'FAILED','error':str(e)}
        dump(out/'report.json',r)
        closure.publish(out,contract)
        raise
    finally:
        dump(out/'report.json',r)
        inspector.render(out)
    print('PASS |',r['game']['save'] or out/(r['top']+'.zip'))
    return r


def build(paths,*,top=None,out=None,physical=None,offline=False,install=True,runs=2,**kwargs):
    """Single API for trusted local RTL, proof, game acceptance and delivery.

    Each implicit output directory is unique. A failed signoff never invokes
    the installer. The return value names the exact artifact directory.
    """
    from . import closure
    files=[Path(paths)] if isinstance(paths,(str,Path)) else list(map(Path,paths))
    if not files:raise ValueError('provide one or more RTL files')
    top=top or files[0].stem
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',top):raise ValueError('invalid top name')
    if type(runs) is not int or not 1<=runs<=20:raise ValueError('expected 1..20 independent runs')
    options=optimize.Options(**(physical or {})) if isinstance(physical,(dict,type(None))) else physical
    path=(Path(out) if out is not None else ROOT/'build/v2'/top).resolve()
    if out is None and path.exists():path=path.with_name(top+'-'+uuid.uuid4().hex[:8])
    r=compile_chip(files,top,path,options,**kwargs)
    # Dedicated word-array backends also obey explicit budgets.
    for attr in ('area','volume','delay'):
        limit=getattr(options,'max_'+attr)
        if limit is not None and r['delay_rt' if attr=='delay' else attr]>limit:
            raise ValueError(f'{attr} budget exceeded: {limit}')
    closure.publish(path,closure.gate(path))
    inspector.render(path)
    print(path/'index.html',flush=True)
    if not offline:r=release(path,install,runs)
    return dict(directory=path,report=r,closure=qualify.read(path/'closure.json'))


def _parameter(arg):
    name,eq,val=arg.partition('=')
    if not eq or not re.fullmatch(r'[a-zA-Z_]\w*',name):raise argparse.ArgumentTypeError('use NAME=VALUE')
    try:return name,int(val,0)
    except ValueError as e:raise argparse.ArgumentTypeError('integer parameter expected') from e


def _grid(arg):
    try:vals=tuple(map(int,re.split('[x,]',arg)))
    except ValueError:vals=()
    if len(vals)==2:vals=(*vals,0)
    if len(vals)!=3 or min(vals[:2])<2 or vals[2]<0:raise argparse.ArgumentTypeError('grid is XxZ or XxZxBANK_COLUMNS')
    return vals


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ('doctor','prepare'):
        from .runtime import main as runtime_cli
        raise SystemExit(runtime_cli(args))
    if args and args[0]=='catalog':
        from .catalog import package
        parser=argparse.ArgumentParser(prog='minechip catalog',description='Refresh the offline browser for CLOSED build/v2 projects')
        parser.parse_args(args[1:])
        root=ROOT
        items=package(root)
        print(len(items),'verified projects |',root/'index.html')
        return
    if args and args[0]=='cells':
        from .cellbook import main as cells
        return cells(args[1:])
    if args and args[0]=='masterbook':
        from .masterbook import main as memory_catalogue
        return memory_catalogue(args[1:])
    if args and args[0]=='macro':
        from .macrogen import main as macros
        return macros(args[1:])
    if args and args[0] in ('release','view','audit','check','signoff'):
        name=args.pop(0)
        a=argparse.ArgumentParser(prog='minechip '+name)
        a.add_argument('directory',type=Path)
        if name=='release':
            a.add_argument('--no-install',action='store_true')
            a.add_argument('--runs',type=int,default=2,choices=range(1,21))
        if name=='audit':a.add_argument('world',type=Path)
        if name=='signoff':
            a.add_argument('--installed',action='store_true')
            a.add_argument('--reprove',action='store_true')
        if name=='check':
            a.add_argument('rtl',type=Path,nargs='+')
            a.add_argument('--layout',type=Path)
            a.add_argument('--out',type=Path)
        opt=a.parse_args(args);out=opt.directory.resolve()
        if name=='view':inspector.render(out);print(out/'index.html')
        if name=='release':release(out,not opt.no_install,opt.runs)
        if name=='signoff':
            from . import closure
            status=closure.certify(out,installed=opt.installed,reprove=opt.reprove)
            print(status['status'],'|',out/'closure.json')
            if status['status']=='FAILED':raise ValueError('game verification failed')
        if name=='audit':
            dest=out/('audit-'+uuid.uuid4().hex[:8]);dest.mkdir()
            result=qualify.audit_world(out,opt.world,dest=dest)
            print('PASS |',result['blocks_checked'],'|',dest)
        if name=='check':
            dest=opt.out or out/('check-'+uuid.uuid4().hex[:8]);dest.mkdir(parents=True,exist_ok=False)
            layout=qualify.read(opt.layout or out/'layout.json')
            recipe=qualify.read(out/'recipe.json')
            try:
                result=lvs.extract(layout)
            except lvs.RuleError as e:
                dump(dest/'drc.json',dict(status='FAIL',**e.info));raise
            dump(dest/'physical.json',result.graph)
            proof=formal.prove(opt.rtl,recipe['top'],result.graph,dest,
                parameters=recipe.get('parameters'),defines=recipe.get('defines'))
            print(proof['status'],dest)
            if proof['status']!='PROVED':raise ValueError('equivalence not established')
        return
    a=argparse.ArgumentParser(prog="minechip",description='MineChip · SystemVerilog → Weave → Java 26.4. Commands include studio, catalog, doctor, prepare, pdk, verify, cells, macro, masterbook, release, signoff, view, audit, photo and check.')
    a.add_argument('rtl',nargs='+',type=Path)
    a.add_argument('--top',help='default: first file stem')
    a.add_argument('-P','--parameter',type=_parameter,action='append',default=[])
    a.add_argument('-I','--include',type=Path,action='append',default=[])
    a.add_argument('-D','--define',action='append',default=[])
    a.add_argument('--engine',choices=['native'],default='native')
    a.add_argument('--macro',choices=['auto','logic','sram','rom','chip','inferred'],default='auto')
    a.add_argument('--library',type=Path,action='append',default=[],help='memory specification, master directory or compiled macro library')
    a.add_argument('--banks-per-tier',type=int,help='limit active macro instances on a single physical tier')
    a.add_argument('--wall-budget',type=int,help='maximum wall returns on a folded grid in critical mode')
    a.add_argument('--return-path',choices=['auto','column','wall','critical'],default='auto',help='vertical clocked feedback for macro assemblies and folded register grids')
    a.add_argument('--adder',choices=['auto','ripple','prefix','kogge-stone','brent-kung'],default='auto')
    a.add_argument('--case-style',choices=['priority','parallel'],default='priority')
    from .abcmap import MODES as abc_modes
    a.add_argument('--mapper',choices=['auto','select','refine','refine-1','refine-2','portfolio','binary','factor','sop','parity','cut2','cut3','cut4','cut4d',
            'select-parity','select-guard','select-outer','select-unate','select-kernel','select-kernel-care',
            'select-cut','select-binary','select-exclusive','select-sop','select-factor','select-dual',*abc_modes],default='auto')
    a.add_argument('--topology',choices=['auto','matrix','grid'],default='auto')
    a.add_argument('--objective',choices=optimize.WEIGHTS,default='balanced')
    a.add_argument('--io',choices=['pads','local','rail'],default='pads')
    a.add_argument('--effort',choices=['fast','normal','high'],default='normal')
    a.add_argument('--grid',type=_grid)
    a.add_argument('--floorplan',help='replay a saved route.json against the freshly synthesized RTL')
    a.add_argument('--router',choices=['adaptive','classic','continuation'],default='adaptive')
    a.add_argument('--shrink-passes',type=int,help='maximum number of progressive compaction passes')
    a.add_argument('--schedule',choices=['early','late','alap','balanced','auto'],default='auto')
    a.add_argument('--clock-source',choices=['auto','ring','external'],default='auto')
    a.add_argument('--cts',choices=['auto','tree','trunk','buried'],default='auto')
    a.add_argument('--cycle',choices=['settled','capture'],default='settled',
                   help='budget to full quiescence or next physical capture with static controls')
    a.add_argument('--auto-edges',type=int,default=24)
    a.add_argument('--auto-inputs',help='constant data switches during a free-running test, excluding CLK')
    a.add_argument('--power-on',action='store_true',help='start the oscillator with zero Q without a preliminary reset edge')
    a.add_argument('--console',action='store_true',help='route a small register bus and controls onto a north-facing board')
    a.add_argument('--console-depth',type=int,choices=[6,8,10],default=10,help='north console escape depth in blocks')
    a.add_argument('--half-rt',type=int,default=0)
    a.add_argument('--bank-order',choices=['normal','snake','vertical'],default='normal')
    a.add_argument('--repair',choices=['auto','sat','expand','none'],default='auto')
    a.add_argument('--spread',action='store_true')
    for k,n in [('base',68),('seed',17),('iters',350),('escape',0),('radius',2),('padding',1),
                ('limit',512),('max-area',None),('max-volume',None),('max-delay',None),('cycles',None),('timeout-ms',60000)]:
        a.add_argument('--'+k,type=int,default=n)
    a.add_argument('--out',type=Path)
    a.add_argument('--pdk',type=Path,default=PDK)
    a.add_argument('--trace',type=Path)
    a.add_argument('--offline',action='store_true')
    a.add_argument('--no-install',action='store_true')
    a.add_argument('--bare',action='store_true')
    a.add_argument('--runs',type=int,default=2,choices=range(1,21))
    opt=a.parse_args(args)
    top=opt.top or opt.rtl[0].stem
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',top):raise ValueError('invalid top name')
    if opt.grid:opt.topology='grid'
    opts=optimize.Options(**{f.name:getattr(opt,f.name) for f in fields(optimize.Options)})
    build(opt.rtl,top=top,out=opt.out,physical=opts,offline=opt.offline,install=not opt.no_install,runs=opt.runs,
                 process=opt.pdk,parameters=dict(opt.parameter),
                 include_dirs=opt.include,defines=opt.define,adder=opt.adder,case_style=opt.case_style,
                 limit=opt.limit,trace=opt.trace,cycles=opt.cycles,display=not opt.bare,timeout_ms=opt.timeout_ms,
                 auto_edges=opt.auto_edges,auto_inputs=opt.auto_inputs,macro=opt.macro,power_on=opt.power_on,
                 libraries=opt.library,bank_limit=opt.banks_per_tier,return_path=opt.return_path,wall_budget=opt.wall_budget)
