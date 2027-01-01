"""CLI orchestration for the Weave process. Each stage has a persisted boundary."""
from __future__ import annotations
import argparse, json, sys, re, time, uuid, shutil
from pathlib import Path
from dataclasses import asdict, fields, replace
from math import prod
from .. import rtl,optimize,formal,patterns,emission,qualify,lvs,inspector,constraints
from ..export import dump

from minechip.paths import ROOT, PROCESS as PDK, desktop_mode


def load_process(path):
    process=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    return constraints.validate_process(process)


def compile_chip(paths,top,out,opts=None,*,process=PDK,parameters=None,include_dirs=(),defines=(),
                 adder='auto',case_style='parallel',limit=512,trace=None,cycles=None,
                 display=True,timeout_ms=60000,world_name=None,auto_edges=24,auto_inputs=None,macro='auto',power_on=False,
                 libraries=(),reuse_macros=None,cell=None,bank_limit=None,return_path='auto',wall_budget=None,proof_engine=None,frontend='native'):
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
    if frontend not in ('slang','native'):
        raise ValueError('unknown HDL frontend')
    if proof_engine is None:
        proof_engine='redproof-native' if frontend=='native' else 'yosys-z3'
    if frontend=='native':
        if opts.mapper=='portfolio' or opts.mapper.startswith('abc-'):
            raise ValueError('native HDL flow requires a native mapper')
        if macro=='rom' and proof_engine!='redproof-native':
            raise ValueError('native ROM recognition requires the native reference model')
    if proof_engine not in formal.PROOF_ENGINES:
        raise ValueError('unknown proof engine')
    if type(opts.wall_phases) is not int or not 1<=opts.wall_phases<=4:
        raise ValueError('wall phase count must be 1..4')
    if opts.wall_phases>1 and (not opts.activity_edges or return_path!='critical' or opts.clock_source!='ring'):
        raise ValueError('staggered walls need --activity-edges, --return-path critical and --clock-source ring')
    if opts.activity_wall_peak and not opts.activity_edges:
        raise ValueError('profiled walls require --activity-edges')
    if opts.activity_edges:
        if macro not in ('logic','auto') or not 1<=opts.activity_edges<=65536:
            raise ValueError('activity profiling requires a logic grid and 1..65536 edges')
        opts=replace(opts,activity_inputs=auto_inputs)
        macro='logic'
    if macro not in ('auto','logic','sram','rom','chip','inferred'):raise ValueError('unknown macro')
    if getattr(opts,'lamp_panel',None) is not None:
        opts=replace(opts,panel_deck=display)
        if opts.lamp_panel not in ('4x6','8x16','16x16'):raise ValueError('unrecognized lamp panel size')
        if macro not in ('auto','logic'):raise ValueError('lamp panel requires --macro auto or logic')
        macro='logic'
    if bank_limit is not None and bank_limit<1:raise ValueError('at least one bank per tier is required')
    if return_path not in ('auto','column','wall','critical'):raise ValueError('unknown controller return path')
    replay={}
    if opts.floorplan:
        from ..pnr.checkpoint import clock_options,settings
        replay=settings(opts.floorplan)
        opts=clock_options(opts,replay)
        if replay.get('schedule')=='clustered' and replay.get('distributed_io'):
            macro='logic'
            power_on=True
            timeout_ms=max(timeout_ms, 600_000)
        if frontend=='native' and replay.get('mapper','').startswith('abc-'):
            raise ValueError('cannot replay an ABC mapping with the native HDL flow')
        if return_path=='auto':
            return_path=replay.get('return_path','auto')
            if wall_budget is None:wall_budget=replay.get('wall_budget')
    if wall_budget is not None and return_path!='critical':raise ValueError('use --wall-budget with --return-path critical')
    if ((opts.schedule=='clustered' or replay.get('schedule')=='clustered')
            and opts.lamp_panel is None):
        display=False
        opts=replace(opts,panel_deck=False)
    # Infer a mixed compute/storage cut before the standalone memory
    # dispatcher. A source-level interface proof is still required after
    # placement. The original graph remains the closed reference.
    native_graph = opened = None
    if "hybrid_receiver" in replay:
        # A channel checkpoint contains no HDL or parked image. Recreate
        # the independent socket from this source before checking the
        # schedule fingerprint. Ordinary pre-hybrid routes are unchanged.
        if (frontend != "native" or proof_engine != "redproof-native" or
                macro not in ("auto", "logic") or libraries or cell or reuse_macros):
            raise ValueError("voltage checkpoint requires the native logic flow")
        from . import near_flow, hybrid_domains
        from ..pnr import near_rom
        native_graph = rtl.read_design(files, top, frontend="native", adder=adder,
                                       case_style=case_style, **opts_kw)
        opened = near_rom.open_design(native_graph, files, top, adder=adder,
                                      case_style=case_style, **opts_kw)
        if opened is None:
            raise ValueError("no compatible registered table for voltage checkpoint")
        macro = "logic"
        if replay["schedule"] == "clustered" or hybrid_domains.partition(opened)["state"]:
            opts = near_flow.defaults(opts, opened)
            display = False
            power_on = True
            timeout_ms = max(timeout_ms, 600_000)
        if replay["schedule"] == "weave3":
            opts = replace(opts, schedule="weave3", topology="grid", clock_source="ring",
                           cts="htree", base=max(opts.base, 88))
    if (frontend == 'native' and proof_engine == 'redproof-native'
            and macro in ('auto', 'logic') and not libraries and not reuse_macros and not cell
            and opts.schedule in ('auto', 'clustered') and opts.mapper in ('auto', 'compact')
            and not opts.lamp_panel and not opts.clock_gating and not replay
            and not opts.grid and not opts.input_span and not opts.clock_span):
        from . import near_flow
        native_graph, opened = near_flow.infer(
            files, top, prefer_socket=macro == "auto" and opts.schedule == "auto",
            adder=adder, case_style=case_style, **opts_kw)
        if opened is not None:
            opts = near_flow.defaults(opts, opened)
            macro, display = 'logic', False
            timeout_ms = max(timeout_ms, 600_000)
            power_on = True
        elif (native_graph and len(native_graph.state_bits) >= 512 and not parameters
              and not include_dirs and not (out/'phase').exists() and not trace
              and macro == 'auto' and opts.schedule == 'auto'):
            # A replicated table can dominate the area of a wide controller.
            # Discover the phase length from the ternary machine and retain a
            # reduced design only after checking the original and projection.
            from ..pnr import phase_reduce
            from ..verify import phase_proof
            import tempfile

            original = rtl.read_design(files, top, frontend="native", adder="prefix",
                                       case_style="parallel", defines=defines)
            hint = phase_reduce.discover(original)
            if hint:
                cert = phase_reduce.cover(original, **hint)
                reduced = phase_reduce.specialize(original, cert)
                if 0 < len(reduced.nodes) * 2 < len(original.nodes):
                    timeout_ms = max(timeout_ms, 600_000)
                    print(f"Inductive state cut | {len(original.state_bits)} → "
                          f"{len(reduced.state_bits)} Q | {hint['phases']} phases | "
                          f"loop {hint['loop']}", flush=True)
                    with tempfile.TemporaryDirectory(dir=out) as work:
                        phase_proof.certify(files, top, work, defines=defines, **hint,
                                            timeout_ms=timeout_ms)
                        source, _ = phase_proof.stage(files, top, work, out, defines=defines,
                                                      **hint, timeout_ms=timeout_ms)
                    files, defines, native_graph = [source], (), None
                    opts_kw['defines'] = ()
                    power_on, macro = True, 'logic'
    # A registered read-only table needs no write bank. Bind the same
    # all-image socket, reserve its physical port and keep the source graph
    # intact for independent closed and open induction.
    if (macro == 'auto' and opened is None and native_graph and native_graph.clock
            and opts.io == 'pads' and opts.clock_source in ('auto', 'ring')
            and opts.cts in ('auto', 'htree') and opts.topology in ('auto', 'grid')
            and not (out / 'phase').exists() and not replay and not opts.grid):
        from ..pnr import near_rom
        opened = near_rom.open_design(native_graph, files, top, adder=adder,
                                      case_style=case_style, **opts_kw)
        if opened is not None:
            macro = 'logic'
            from . import hybrid_domains
            if hybrid_domains.partition(opened)["state"]:
                # A program-dependent write cone cannot cross the storage
                # partition. Retain its actual state and fold the entire
                # synchronous machine beside the independently opened table.
                opts = near_flow.defaults(opts, opened)
                display = False
                power_on = True
                timeout_ms = max(timeout_ms, 600_000)
            opts = replace(opts, schedule='weave3', topology='grid', clock_source='ring',
                           cts='htree', base=max(opts.base, 88))
    request=constraints.prepare(out,top,tech,opts)
    def finish(report):
        from . import wallclock
        wallclock.bind(out,report,opts)
        return constraints.finish(out,report,request)
    src='\n'.join(f.read_text(encoding='utf-8-sig') for f in files)
    clean=re.sub(r'/\*.*?\*/|//[^\n]*',' ',src,flags=re.S)
    if cell is not None:
        from ..verify import community
        if opts.mapper not in ('auto','compound') or opts.floorplan:
            raise ValueError('--cell requires auto or compound mapping without a route checkpoint')
        if frontend!='native' or proof_engine!='redproof-native':
            raise ValueError('community cells require native HDL and RedProof')
        opts=replace(opts,mapper='compound')
        opts.submitted_cell=community.read(cell)
        community.characterize(opts.submitted_cell,tech)
    if opts.input_span is not None or opts.clock_span is not None or opts.clock_line is not None:
        if macro not in ('auto','logic') or libraries or reuse_macros or cell:
            raise ValueError('input span and clock span require standalone logic or registers')
        macro='logic'
    if opts.clock_gating and opts.mapper not in ('auto','bulb'):
        raise ValueError('clock gating requires automatic or bulb mapping')
    if opts.mapper=='bulb' or opts.clock_gating:
        if macro not in ('auto','logic') or reuse_macros or libraries or cell:
            raise ValueError('bulb mapping requires a single logic register')
        macro='logic'
    if opts.mapper=='compound':
        if macro not in ('auto','logic') or reuse_macros or libraries:
            raise ValueError('compound cells require a standalone logic module')
        macro='logic'
    if reuse_macros:
        if macro=='auto':macro='chip'
        if macro not in ('chip','inferred'):
            raise ValueError('--reuse-macros requires a chip or inferred memory assembly')
    if macro in ('auto','chip') and not libraries:
        from ..export.masterbook import bindings,bundled_bindings
        libraries=(bundled_bindings if frontend=='native' else bindings)(clean)
    if macro=='chip' or (macro=='auto' and (libraries or re.search(r'\b(?:minechip|rededa)_(sram|sram_1r1w|sram_2r1w|rom)\b',clean))):
        if return_path=='critical':raise ValueError('critical returns require a folded register grid, use auto or wall for memory assemblies')
        from .. import hierarchy
        return finish(hierarchy.build_rtl(files,top,out,opts,tech,libraries=libraries,bank_limit=bank_limit,return_path=return_path,
             display=display,timeout_ms=timeout_ms,world_name=world_name,trace=trace,limit=limit,cycles=cycles,
             auto_edges=auto_edges,auto_inputs=auto_inputs,proof_engine=proof_engine,frontend=frontend,reuse_macros=reuse_macros,**opts_kw))
    if (macro == 'auto' and not trace and not opts.grid and opts.clock_source != 'ring'
            and not re.search(r'\b(posedge|negedge)\b', clean)
            and re.search(r'\$readmem[hb]\s*\(|\bcase[xz]?\s*\(|\+\s*:|-\s*:', clean)):
        from ..pnr import rom
        if rom.candidate(files, top, **opts_kw):
            macro = 'rom'
    if macro=='rom':
        if return_path=='critical':raise ValueError('critical returns require a folded register grid, ROM uses a dedicated matrix')
        from .. import rom
        if trace is not None or opts.grid or opts.clock_source=='ring':
            raise ValueError('ROM uses its own matrix and exhaustive address verification')
        return finish(rom.build_rtl(files,top,out,base=opts.base,display=display,timeout_ms=timeout_ms,
                             world_name=world_name,process=tech,proof_engine=proof_engine,**opts_kw))
    if (frontend=='native' and macro=='auto' and not trace and not opts.grid and
            opts.clock_source!='ring' and 'posedge' in clean and '[' in clean):
        from .. import sram_bind
        if sram_bind.probe(files,top,**opts_kw) is not None:
            macro='sram'
    inferred=None
    def assemble_inferred():
        if return_path=='critical':raise ValueError('critical returns require a folded register grid, use auto or wall for memory assemblies')
        from .. import hierarchy
        return finish(hierarchy.build_rtl(files,top,out,opts,tech,design=inferred,bank_limit=bank_limit,return_path=return_path,
             display=display,timeout_ms=timeout_ms,world_name=world_name,trace=trace,limit=limit,cycles=cycles,
             auto_edges=auto_edges,auto_inputs=auto_inputs,proof_engine=proof_engine,frontend=frontend,reuse_macros=reuse_macros,**opts_kw))
    # An unused sequential cone can disappear completely during elaboration.
    # A syntactic array cut may resurrect its address flops, creating state
    # that has no live counterpart in the independent RTL reference.
    dead_clock = (native_graph is not None and not native_graph.state_bits
                  and re.search(r'\b(?:posedge|negedge)\b', clean))
    if macro=='inferred' or (macro=='auto' and not dead_clock and opts.io=='pads' and not opts.grid and
             ('`include' in clean or re.search(r'\]\s*<=|\+\s*:|\bcase\s*\(|\b(?:localparam|parameter)\s+[^;]*\[',clean))):
        from .. import arrayinfer
        inferred=arrayinfer.split(files,top,allow_feedback=True,allow_dual=True,allow_two_reads=True,allow_rom=True,frontend=frontend,**opts_kw)
        if macro=='inferred' and inferred is None:
            raise ValueError('cannot prove a supported synchronous SRAM interface for this array')
        # Prefer the dedicated, exhaustive word sweep for a whole-chip RAM.
        if inferred and (frontend=='native' or macro=='inferred' or inferred.registers or len(inferred.instances)>1 or
                         any(i.kind in ('sram_1r1w','sram_2r1w') for i in inferred.instances) or trace or opts.clock_source=='ring'):
            return assemble_inferred()
    g=None if frontend=='native' and macro=='sram' else native_graph or rtl.read_design(
        files,top,adder=adder,case_style=case_style,frontend=frontend,**opts_kw)
    if macro in ('auto','sram'):
        from .. import sram
        if macro=='sram' or (sram.dimensions(g) and not trace and not opts.grid and opts.clock_source!='ring'):
            if return_path=='critical':raise ValueError('critical returns require a folded register grid, SRAM uses a dedicated matrix')
            if trace is not None or opts.grid or opts.clock_source=='ring':
                raise ValueError('SRAM uses an externally clocked array and its own read/write workload')
            return finish(sram.build_rtl(files,top,out,base=max(76,opts.base),display=display,timeout_ms=timeout_ms,
                                  world_name=world_name,g=g,process=tech,proof_engine=proof_engine,frontend=frontend,**opts_kw))
    if inferred:return assemble_inferred()
    dump(out/'process.json',tech)
    recipe_physical=asdict(opts)
    if cell is not None:
        recipe_physical['cell']='submitted-cell.json'
        dump(out/'submitted-cell.json',opts.submitted_cell)
    if opts.floorplan:
        # The validated route is re-exported with the project. Keep the
        # machine-local input path out of the portable build recipe.
        recipe_physical['floorplan']='route.json'
    dump(out/'recipe.json',dict(top=top,files=[f.name for f in files],parameters=parameters or {},defines=defines,
        adder=adder,case_style=case_style,limit=limit,cycles=cycles,display=display,
        trace=Path(trace).name if trace else None,auto_edges=auto_edges,auto_inputs=auto_inputs,
        power_on=power_on,frontend=frontend,proof_engine=proof_engine,physical={**recipe_physical,'return_path':return_path,'wall_budget':wall_budget}))
    (out/'input.sv').write_bytes(b'\n'.join(f.read_bytes() for f in files))
    binding=out/'phase'/'binding.json'
    phase=json.loads(binding.read_text(encoding='utf-8')) if binding.is_file() else {}
    if phase.get('rom') or phase.get('socket'):
        if (macro!='logic' or frontend!='native' or proof_engine!='redproof-native'
                or (opts.lamp_panel is not None and prod(map(int,opts.lamp_panel.split('x'))) != len(g.outputs))
                or opts.mapper not in (('cut4','cut4d') if phase.get('socket') else ('cut4d',))):
            raise ValueError('physical instruction port requires the certified native core and folded grid')
        if phase.get('socket'):
            from .. import open_program, socket_proof
            _,rom=socket_proof.factory(out,phase)
            g=open_program.read_core(out/'phase',top)
        else:
            from .. import program_cut
            if (out/'input.sv').read_bytes()!=(out/'phase'/'projected.sv').read_bytes():
                raise ValueError('physical instruction port differs from its certified implementation')
            g=program_cut.read_core(out/'phase',top)
            rom=phase['rom']
        g.program_rom=rom
    placement_graph=opened or g
    if opts.schedule=='clustered' or replay.get('schedule')=='clustered':
        if phase or frontend!='native' or proof_engine!='redproof-native':
            raise ValueError('clustered storage needs the original native design and RedProof')
        from ..pnr import near_rom
        placement_graph=opened or near_rom.open_design(g,files,top,adder=adder,case_style=case_style,**opts_kw) or g
    domains = None
    if (frontend == "native" and proof_engine == "redproof-native" and not phase
            and (not replay or "hybrid_receiver" in replay)):
        from . import hybrid_domains
        domains = hybrid_domains.partition(placement_graph)
        if domains["mode"] == "mixed":
            placement_graph.program_rom["hex"] = True
            if replay.get("hybrid_receiver", "balanced") != "compact":
                placement_graph.program_rom["balanced"] = True
            if replay.get("hybrid_receiver") == "balanced22":
                placement_graph.program_rom["folded"] = True
        elif "hybrid_receiver" in replay:
            raise ValueError("the registered table no longer qualifies for a voltage domain")
        dump(out / "domains.json", domains)
    print(f'{top} | {len(g.nodes)} RTL nodes | {len(g.inputs)} data inputs | {len(g.state_bits)} state bits | {len(g.outputs)} outputs',flush=True)
    rows=[]
    try:
        row,chip,physical=optimize.search(placement_graph,tech,opts,rows,workdir=out/'abcmap',return_path=return_path,wall_budget=wall_budget)
    finally:dump(out/'candidates.json',rows)
    if getattr(g,'initial_state',None) and row['mapper']!='bulb':
        from ..pnr.presets import apply
        physical=apply(chip,g.initial_state)
    if chip.clock and getattr(getattr(chip, 'pack', None), 'edge_contacts', False):
        from ..pnr.presets import prime_inputs
        physical=prime_inputs(chip)
    if 'clock_line' in row:
        # Publish the resolved physical technology as well as the search intent.
        recipe=qualify.read(out/'recipe.json')
        recipe['physical']['clock_line']=row['clock_line']
        recipe['clock_line_search']=['pads','rail']
        dump(out/'recipe.json',recipe)
    c=chip.plan.c
    if getattr(chip,'near_banks',None):
        from . import near_flow
        c=near_flow.interface(chip,physical)
    stats=physical.stats
    dump(out/'netlist.json',c.as_dict())
    if chip.packed:
        from ..pnr.checkpoint import encode
        route=encode(chip.pack,row['mapper'],row['schedule'],row['padding'])
        if getattr(chip, "routing_frame", None):
            route["frame"] = chip.routing_frame
        if row['mapper'].startswith(('refine-','select-')):
            route['mapping_objective']=replay.get('mapping_objective',opts.objective)
        if chip.clock:
            if chip.clock_link:
                route['clock_link']=dict(**chip.clock_link,cycle=opts.cycle)
            policy=row.get('vertical_policy',return_path)
            route['return_path']='column' if policy=='auto' else policy
            if policy=='critical' and wall_budget is not None:
                route['wall_budget']=wall_budget
        dump(out/'route.json',route)
    dump(out/'physical.json',physical.graph)
    if chip.pads:dump(out/'pin-map.json',chip.pad_result)
    from ..verify import debug_map
    debug_map.write(out,g,physical,chip,files)
    proof=formal.prove(files,top,physical.graph,out/'formal',timeout_ms=timeout_ms,
                       proof_engine=proof_engine,cut_lemmas=formal.compact_cuts(row,len(c.state)),
                       **opts_kw)
    if phase.get('socket'):
        socket_proof.prove(out,top,physical,chip.program_rom,phase['socket'],timeout_ms)
    settle=max(stats['delay_rt'],row.get('socket_timing',{}).get('delay_rt',0))
    period=max(64,2*settle+tech['clock_guard_gt']+4)
    report=dict(**stats,top=top,engine='abc' if row['mapper'].startswith('abc-') else 'native',format='weave/3',stages=chip.depth,area=chip.area,
        volume=chip.volume,size=chip.size,vias=len(chip.vias),registers=len(c.state),core=row,
        objective=opts.objective,period_gt=period,formal=proof,drc_errors=0,
        timing_scope='stable binary levels, inputs held to quiescence',game={'status':'NOT_RUN'})
    if row.get('local_routes', {}).get('topology') == 'mesh':
        report['interconnect'] = physical.interconnect
    dump(out/'report.json',report)
    if proof['status']!='PROVED':
        if proof['status']=='COUNTEREXAMPLE':debug_map.failed_layout(out,top,chip)
        raise ValueError(f"equivalence {proof['status']}: {proof.get('reason','see counterexample.json')} ({out/'formal'})")
    if getattr(chip,'near_banks',None):
        from ..pnr import near_rom
        print('physical board proved, verifying array contacts and open firmware socket',flush=True)
        report['storage_boundaries']=near_flow.prove(out,chip,physical,timeout_ms)
    if getattr(chip,'program_rom',{}).get('direct'):
        from ..pnr import near_rom
        near_rom.prove(out,top,physical,chip.program_rom,files=files,timeout_ms=timeout_ms)
        if "hex" in chip.program_rom:
            from ..verify import hybrid_rom
            report["strength_proof"] = hybrid_rom.certify(
                vars(chip), out / "firmware" / "strength", blocks=chip.blocks)
    if domains is not None:
        report["domains"] = domains
    oracle=patterns.Oracle(out,top,c)
    prog=oracle.generate(limit,trace,cycles)
    if not prog.vectors or any(len(a)!=len(chip.inputs) or len(b)!=len(chip.outputs) for a,b in prog.vectors):
        raise ValueError('empty or malformed test program')
    report.update(vectors=len(prog.vectors),coverage=prog.coverage,clock_edges=prog.edges,
                  trace=prog.label,return_to_zero=prog.restore,transitions=prog.exhaustive if chip.clock else 0,
                  clock=chip.clock)
    if getattr(chip,'initial_state',None):
        report.update(return_to_initial=prog.restore,return_to_zero=prog.restore and '1' not in oracle.initial)
    if chip.pads:report['pads']={k:v for k,v in chip.pad_result.items() if k!='pins'}
    if chip.die:report['pre_breakout']=chip.die
    if trace and Path(trace).is_file():shutil.copyfile(trace,out/'trace.csv')
    dump(out/'vectors.json',prog.vectors)
    dump(out/'states.json',prog.states)
    data=emission.chip_files(chip,top,out,prog.vectors,period,program=prog,display=display)
    initial=oracle.step('0'*len(c.inputs),oracle.initial)[0]
    data['idle_outputs']=dict(zip(c.outputs,map(int,initial),strict=True))
    if world_name:data['world_name']=world_name
    if chip.oscillator:
        generate_clock_test(out,data,oracle,auto_edges,auto_inputs,power_on)
        activity = qualify.read(out/'osc.json')
        recipe = qualify.read(out/'recipe.json')
        recipe.update(auto_inputs=activity['inputs'][:-1],
                      reset_input=next((k for k, pin in data['inputs'].items()
                                        if list(pin)==activity.get('reset')), None))
        dump(out/'recipe.json',recipe)
        report['autonomous']=dict(status='NOT_RUN',period_gt=chip.oscillator['period_gt'])
    data['blocks']=data.pop('blocks')
    dump(out/'layout.json',data)
    if display:report['display']=data['display']
    cfg=dict(fast=True,dynamic=True,forceChunks=True,keepChunks=True,
             maxTicks=max(period*2,512),settleTicks=max(period*3,1024),quietTicks=14,minTicks=16,
             failFast=True,heapMB=2700 if chip.area>10000 else 2200,timeoutSeconds=1800)
    # A folded table with a shared write deck is qualified in the same
    # low-impact Java profile as the clustered implementation it competes
    # with. Renderer distance, JVM CPU count, heap and ticket batches
    # must not change merely because a different storage cut was selected.
    low_impact_socket = (data.get("program_rom", {}).get("direct")
                         and opts.objective == "wallclock" and "chunk_fit" in row)
    if opts.lamp_panel or data.get('distributed_io') or low_impact_socket:
        cfg.update(lowImpact=True,heapMB=1536,chunksPerTick=6,blocksPerTick=4096,timeoutSeconds=7200)
        from ..verify.evidence_audit import required_chunks
        actual=len(required_chunks((out/'place.mcfunction').read_text(encoding='utf8').splitlines()))
        if actual!=row['chunk_fit']['after']:raise ValueError('construction footprint differs from chunk plan')
    dump(out/'lab.json',cfg)
    report['elapsed_s']=round(time.perf_counter()-t,3)
    dump(out/'report.json',report)
    print(f"{row['mapper']} / {row['topology']} | {chip.size} | {len(chip.blocks):,} blocks | area {chip.area:,} | volume {chip.volume:,} | {stats['delay_rt']} RT | {proof['status']} | {len(prog.vectors)} samples",flush=True)
    return finish(report)


def generate_clock_test(out,data,oracle,edges,auto_inputs=None,power_on=False):
    if edges<4:raise ValueError('automatic clock qualification needs at least four edges')
    signal=dict(data['oscillator'])
    period=signal['period_gt']
    controls=list(oracle.c.inputs)
    front=oracle.active_inputs() if auto_inputs is None else auto_inputs
    if auto_inputs is not None:
        if len(auto_inputs)!=len(controls) or set(auto_inputs)-set('01'):
            raise ValueError(f'--auto-inputs expects bits in this order: {controls}')
        front=auto_inputs
    q=oracle.initial
    resets=[] if power_on else oracle.reset_inputs()
    resets=[k for k in resets if front[controls.index(k)]=='0']
    if resets and not power_on:
        pin=resets[0]
        reset=list(front);reset[controls.index(pin)]='1'
        q=oracle.step(''.join(reset),q)[1]
        signal.update(reset=data['inputs'][pin],reset_input=pin,resetQ=q)
    if data.get('bank_clock'):
        from ..verify import mixed_clock
        signal.update(mixed_clock.probes(data))
    else:
        signal['registers']=[dict(name=k,master=r['master'],slave=r['slave']) for k,r in data['registers'].items()]
    expected=[]
    for j in range(edges):
        q=oracle.step(front,q)[1]
        lamps=oracle.step(front,q)[0]
        expected.append(dict(q=q,out=lamps))
    signal.update(minPeriod=period,maxPeriod=period,sampleDelay=period-8,
                  pauseAfter=edges//2,pauseTicks=period,maxSkew=0,inputs=front+'0',expected=expected)
    dump(out/'osc.json',signal)


def release(out,install=True,runs=2):
    from .. import closure
    r=qualify.read(out/'report.json')
    from ..verify.device_lab import backend
    device = backend(r.get("format"))
    if device is not None:
        return device.release(out,runs=runs,install=install)
    if r.get('formal',{}).get('status')!='PROVED':raise ValueError('proof gate is not green')
    if r['game']['status']=='PASS':raise ValueError('already qualified, preserve the trace and use a fresh output directory')
    contract=closure.gate(out,derive=True)
    if not contract.get('pads') or contract['pads'].get('status')!='PASS':
        raise ValueError('A released chip needs verified IO pads. Recompile with --io pads')
    r['game']={'status':'RUNNING'}
    dump(out/'report.json',r)
    closure.publish(out,contract)
    try:
        r['game'],r['activity']=qualify.run(out,install=False,stress=runs)
        if r['game'].get('autonomous'):r['autonomous']=r['game']['autonomous']
        from . import wallclock
        wallclock.record(out,r)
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
        if not desktop_mode() and not r.get('core',{}).get('distributed_io'):inspector.render(out)
    print('PASS |',r['game']['save'] or out/(r['top']+'.zip'))
    return r


def install_release(out):
    """Install a previously qualified ZIP, without recompiling or running a lab."""
    from minechip import verify as verification
    out=Path(out).resolve()
    report=qualify.read(out/'report.json')
    if qualify.read(out/'closure.json').get('status')!='CLOSED':
        raise ValueError('install needs a CLOSED release')
    checked=verification.verify(out,rtl=True)
    if checked['status']!='PASS' or checked.get('closure')!='CLOSED':
        raise ValueError('archive has not passed verification')
    dest=qualify.install_archive(out,report,checked['archive']['sha256'])
    from ..verify.device_lab import backend
    if backend(report.get("format")) is not None:
        return dest
    report['game']['save']=dest
    dump(out/'report.json',report)
    if not desktop_mode() and not report.get('core',{}).get('distributed_io'):inspector.render(out)
    return dest


def build(paths,*,top=None,out=None,physical=None,offline=True,install=False,runs=2,target_version='26.4',pipeline_stages=None,clock_periods=None,internal_span=None,reset_span=None,no_clock_gating=False,package=False,**kwargs):
    """Single API for trusted local RTL, proof, game acceptance and delivery.

    Each implicit output directory is unique. A failed signoff never invokes
    the installer. The return value names the exact artifact directory.
    """
    from .. import closure
    files=[Path(paths)] if isinstance(paths,(str,Path)) else list(map(Path,paths))
    from ..export.profiles import target, DEFAULT
    profile=target(target_version)
    if not offline and profile != DEFAULT:
        raise ValueError("world qualification is only available for Java 26.4. Use --offline for other targets")
    if not files:raise ValueError('provide one or more RTL files')
    if not top and kwargs.get("frontend", "native") == "native":
        from ..frontend.source_set import resolve
        try:
            files, top = resolve(files, include_dirs=kwargs.get("include_dirs", ()),
                                 defines=kwargs.get("defines", ()))
        except ValueError as exc:
            # Event syntax and standalone ROM initializers have their own
            # parsers. Only defer syntax errors for a single declared module.
            units = re.findall(r'\bmodule\s+([a-zA-Z_]\w*)', '\n'.join(
                f.read_text(encoding="utf-8-sig") for f in files))
            if len(units) != 1 or "ambiguous module" in str(exc):
                raise
            top = units[0]
    top=top or files[0].stem
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',top):raise ValueError('invalid top name')
    if type(runs) is not int or not 1<=runs<=20:raise ValueError('expected 1..20 independent runs')
    options=optimize.Options(**(physical or {})) if isinstance(physical,(dict,type(None))) else physical
    path=(Path(out) if out is not None else ROOT/'build/v3'/top).resolve()
    if out is None and path.exists():path=path.with_name(top+'-'+uuid.uuid4().hex[:8])
    if pipeline_stages is None:
        from ..frontend import event_flow
        routed=event_flow.route(files,top,path,options,kwargs,world=not offline,install=install,runs=runs,
                                version=target_version,periods=clock_periods,internal_span=internal_span,
                                reset_span=reset_span,no_gating=no_clock_gating)
        if routed is not None:return routed
    elif clock_periods or internal_span is not None or reset_span is not None or no_clock_gating:
        raise ValueError('explicit event routing cannot be combined with pipeline retiming')
    if pipeline_stages is not None:
        from ..synth import pipeline
        files,kwargs,design=pipeline.prepare(files,top,path,pipeline_stages,kwargs,options)
    r=compile_chip(files,top,path,options,**kwargs)
    if pipeline_stages is not None:
        pipeline.finish(path,r,design,kwargs.get("timeout_ms",60000))
    closure.publish(path,closure.gate(path))
    from .. import delivery
    artifacts=delivery.export(path,target_version=target_version)
    for file in delivery.paths(path,artifacts):
        print(file,flush=True)
    if not desktop_mode() and not r.get('core',{}).get('distributed_io'):
        inspector.render(path)
        print(path/'index.html',flush=True)
    result = dict(directory=path, implementation=artifacts)
    final = None
    if package and profile == DEFAULT:
        # Finish the independently signed bare project first. Its measured
        # envelope and proof are immutable inputs to post-route packaging.
        from . import package_flow
        packaged = result["packaging"] = package_flow.automatic(
            path, timeout_ms=max(600_000, kwargs.get("timeout_ms", 60_000)))
        if packaged["status"] == "UNSUPPORTED":
            print("I/O package unavailable |", packaged["reason"], flush=True)
        else:
            final = packaged["directory"]
            print("I/O package |", final, "|", packaged["closure"]["blocks"], "blocks", flush=True)
            for file in delivery.paths(final, packaged["implementation"]):
                print(file, flush=True)
    if not offline:
        r = release(path, install and final is None, runs)
        if final is not None:
            packaged["report"] = release(final, install, runs)
            packaged["closure"] = qualify.read(final / "closure.json")
            packaged["status"] = packaged["closure"]["status"]
    return dict(**result, report=r, closure=qualify.read(path / "closure.json"))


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
        from ..export.runtime import main as runtime_cli
        raise SystemExit(runtime_cli(args))
    if args and args[0]=='catalog':
        from ..export.catalog import package
        parser=argparse.ArgumentParser(prog='minechip catalog',description='Refresh the offline browser for CLOSED build/v3 projects')
        parser.parse_args(args[1:])
        root=ROOT
        items=package(root)
        print(len(items),'verified projects |',root/'index.html')
        return
    if args and args[0]=='cells':
        from ..export.cellbook import main as cells
        return cells(args[1:])
    if args and args[0]=='masterbook':
        from ..export.masterbook import main as memory_catalogue
        return memory_catalogue(args[1:])
    if args and args[0]=='macro':
        from ..pnr.macrogen import main as macros
        return macros(args[1:])
    if args and args[0] in ('release','install','view','audit','check','signoff'):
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
        if name in ('view','signoff') and (out/'design.json').is_file():
            from ..verify.device_lab import backend
            device = backend(qualify.read(out/'report.json').get('format'))
            if device is not None:
                if name=='view':
                    if device.FORMAT=="minechip/hex-board-1":device.render(out)
                    else:inspector.render(out)
                    print(out/'index.html')
                    return 0
                board,_,report=device.verify(out,published=opt.installed)
                if report["game"]["status"]=="PASS":
                    from minechip.verify import verify
                    verify(out,installed=opt.installed,reprove=opt.reprove,rtl=True)
                elif opt.reprove:
                    import tempfile
                    with tempfile.TemporaryDirectory(prefix="device-proof-") as work:
                        result=formal.prove(out/'input.sv', board.top, qualify.read(out/'physical.json'), Path(work))
                        if result['status']!='PROVED':raise ValueError('device reproof failed')
                print(qualify.read(out/'closure.json')['status'],'|',out/'closure.json')
                return 0
        if name=='view':inspector.render(out);print(out/'index.html')
        if name=='release':release(out,not opt.no_install,opt.runs)
        if name=='install':print('PASS |',install_release(out))
        if name=='signoff':
            from .. import closure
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
                parameters=recipe.get('parameters'),defines=recipe.get('defines'),
                proof_engine=recipe.get('proof_engine','yosys-z3'))
            print(proof['status'],dest)
            if proof['status']!='PROVED':raise ValueError('equivalence not established')
        return
    a=argparse.ArgumentParser(prog="minechip",description='MineChip · SystemVerilog → Weave → Java 26.4. Default outputs: Litematica .litematic, structure .nbt. Commands include minecraft, desktop, events (--clock-domains), hex, link, export, simulate, compare, flash, play, studio, catalog, doctor, prepare, pdk, verify, cells, macro, masterbook, release, signoff, view, audit, photo and check.')
    from ..export.profiles import add_target_option
    add_target_option(a)
    a.add_argument('rtl',nargs='+',type=Path)
    a.add_argument('--top',help='default: unique uninstantiated module in the supplied RTL')
    a.add_argument('-P','--parameter',type=_parameter,action='append',default=[])
    a.add_argument('-I','--include',type=Path,action='append',default=[])
    a.add_argument('-D','--define',action='append',default=[])
    a.add_argument('--engine',choices=['native'],default='native')
    a.add_argument('--macro',choices=['auto','logic','sram','rom','chip','inferred'],default='auto')
    a.add_argument('--library',type=Path,action='append',default=[],help='memory specification, master directory or compiled macro library')
    gating=a.add_mutually_exclusive_group()
    gating.add_argument('--clock-gating',action='store_true',help='factor stable local write enables into physical register masks')
    gating.add_argument('--no-clock-gating',action='store_true',help='keep event enables on the data path')
    a.add_argument('--clock-period',type=_parameter,action='append',default=[],metavar='CLOCK=GT',help='set an independent on-board oscillator period')
    a.add_argument('--internal-span',type=int,help='registered feedback link distance in blocks (7..256)')
    a.add_argument('--reset-span',type=int,help='asynchronous reset broadcast distance in blocks (7..256)')
    a.add_argument('--pipeline-stages',metavar='N|auto|retime|retime+N',help='balance streams or retime feedback and memory interfaces with a temporal proof')
    a.add_argument('--cell',type=Path,help='use a checked fixed compound cell JSON footprint')
    a.add_argument('--reuse-macros',type=Path,help='reuse proven memory masters and pin their locations from a previous run')
    a.add_argument('--banks-per-tier',type=int,help='limit active macro instances on a single physical tier')
    a.add_argument('--wall-budget',type=int,help='maximum wall returns on a folded grid in critical mode')
    a.add_argument('--return-path',choices=['auto','column','wall','critical'],default='auto',help='vertical clocked feedback for macro assemblies and folded register grids')
    a.add_argument('--adder',choices=['auto','ripple','prefix','kogge-stone','brent-kung'],default='auto')
    a.add_argument('--case-style',choices=['priority','parallel'],default='parallel')
    from .abcmap import MODES as abc_modes
    a.add_argument('--mapper',choices=['auto','compact','compound','bulb','select','refine','refine-1','refine-2','portfolio','binary','factor','sop','parity','cut2','cut3','cut4','cut4d',
            'select-parity','select-guard','select-outer','select-unate','select-kernel','select-kernel-care',
            'select-cut','select-binary','select-exclusive','select-sop','select-factor','select-dual',*abc_modes],default='auto')
    a.add_argument('--topology',choices=['auto','grid'],default='auto')
    a.add_argument('--objective',choices=optimize.WEIGHTS,default=optimize.Options.objective)
    a.add_argument('--input-span',type=int,help='external data lever distance in blocks (7..256) with --io rail or pads')
    a.add_argument('--clock-span',type=int,help='external STEP or ring root distance to the clock tree in blocks (7..256)')
    a.add_argument('--clock-line',choices=['pads','rail'],help='clock trunk technology for --clock-span (wallclock compares both if omitted)')
    a.add_argument('--io',choices=['pads','local','rail'],default='pads')
    a.add_argument('--effort',choices=['fast','normal','high'],default='normal')
    a.add_argument('--grid',type=_grid)
    a.add_argument('--floorplan',help='replay a saved route.json against the freshly synthesized RTL')
    a.add_argument('--schedule',choices=['early','late','alap','balanced','banked','compact','clustered','auto'],default='auto')
    a.add_argument('--clock-source',choices=['auto','ring','external'],default='auto')
    a.add_argument('--cts',choices=['auto','tree','trunk','buried','htree'],default='auto')
    a.add_argument('--cycle',choices=['settled','capture'],default=optimize.Options.cycle,
                   help='budget to full quiescence or next physical capture with static controls')
    a.add_argument('--auto-edges',type=int,default=24)
    a.add_argument('--auto-inputs',help='constant data switches during a free-running test, excluding CLK')
    a.add_argument('--power-on',action='store_true',help='start the oscillator with power-on Q without a preliminary reset edge')
    a.add_argument('--console',action='store_true',help='route a small register bus and controls onto a north-facing board')
    a.add_argument('--frontend',choices=['native','slang'],default='native',help='MineChip HDL (default) or Slang for comparison')
    a.add_argument('--proof-engine',choices=formal.PROOF_ENGINES,help='defaults to redproof-native for --frontend native and yosys-z3 otherwise')
    a.add_argument('--activity-edges',type=int,default=0,help='profile settled transitions over this many rising edges and shorten high-activity grid routes')
    a.add_argument('--wall-phases',type=int,choices=range(1,5),default=1,help='share folded wall updates across post-slave repeater delays')
    a.add_argument('--activity-wall-peak',type=int,default=0,help='admit optional active walls only below this per-edge transition budget')
    a.add_argument('--lamp-panel',choices=['4x6','8x16','16x16'],help='attach a static redstone lamp matrix (uses the logic backend)')
    a.add_argument('--console-depth',type=int,choices=[6,8,10],default=10,help='north console escape depth in blocks')
    a.add_argument('--half-rt',type=int,default=0)
    a.add_argument('--bank-order',choices=['normal','rtl','snake','vertical'],default='normal')
    a.add_argument('--repair',choices=['auto','sat','expand','split','none'],default='auto')
    a.add_argument('--spread',action='store_true')
    a.add_argument('--max-blocks',type=int,help='maximum non-air circuit blocks including pins, excluding scenery')
    a.add_argument('--max-peak-per-gt',type=int,help='limit estimated block-state changes in any GT of the deterministic activity profile')
    a.add_argument('--max-period-gt',type=int,help='maximum actual on-board oscillator period in game ticks (requires a ring)')
    for k,n in [('base',68),('seed',17),('iters',350),('escape',0),('radius',2),('padding',1),
                ('limit',512),('max-area',None),('max-volume',None),('max-delay',None),('cycles',None),('timeout-ms',60000)]:
        a.add_argument('--'+k,type=int,default=n)
    a.add_argument('--out',type=Path)
    a.add_argument('--pdk',type=Path,default=PDK)
    a.add_argument('--trace',type=Path)
    mode=a.add_mutually_exclusive_group()
    mode.add_argument('--offline',action='store_true',help='only export the .litematic and structure .nbt (default)')
    mode.add_argument('--world',action='store_true',help='also qualify a Java 26.4 save ZIP, after the hardware exports')
    install=a.add_mutually_exclusive_group()
    install.add_argument('--install',action='store_true',help='also qualify and install a new single-player world')
    install.add_argument('--no-install',action='store_true',help='leave the save outside the game directory (default)')
    a.add_argument('--bare',action='store_true',help='omit the display and the separate post-route I/O package')
    a.add_argument('--runs',type=int,default=2,choices=range(1,21))
    opt=a.parse_args(args)
    top=opt.top
    if opt.grid:opt.topology='grid'
    opt.panel_deck=not opt.bare
    opt.activity_inputs=opt.auto_inputs if opt.activity_edges else None
    opts=optimize.Options(**{f.name:getattr(opt,f.name) for f in fields(optimize.Options)})
    if opt.offline and opt.install:a.error('--offline cannot install a world')
    build(opt.rtl,top=top,out=opt.out,target_version=opt.target_version,physical=opts,offline=not (opt.world or opt.install),install=opt.install,runs=opt.runs,
                 package=(not opt.bare and opt.macro == 'auto' and opt.mapper == 'auto'
                          and opt.cell is None and not opts.floorplan),
                 process=opt.pdk,parameters=dict(opt.parameter),pipeline_stages=opt.pipeline_stages,
                 clock_periods=dict(opt.clock_period),internal_span=opt.internal_span,reset_span=opt.reset_span,no_clock_gating=opt.no_clock_gating,
                 include_dirs=opt.include,defines=opt.define,adder=opt.adder,case_style=opt.case_style,
                 limit=opt.limit,trace=opt.trace,cycles=opt.cycles,display=not opt.bare,timeout_ms=opt.timeout_ms,
                 auto_edges=opt.auto_edges,auto_inputs=opt.auto_inputs,macro=opt.macro,power_on=opt.power_on,proof_engine=opt.proof_engine,frontend=opt.frontend,
                 libraries=opt.library,reuse_macros=opt.reuse_macros,cell=opt.cell,bank_limit=opt.banks_per_tier,return_path=opt.return_path,wall_budget=opt.wall_budget)
