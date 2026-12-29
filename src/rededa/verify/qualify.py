"""Fabrication, physical re-extraction, and publication of isolated 26.4 saves."""
from __future__ import annotations
import csv,hashlib,json,shutil,subprocess,uuid,zipfile
from pathlib import Path
import nbtlib as nbt
from .. import anvil,showcase,lvs,runtime
from ..export import dump
from minechip.paths import ROOT


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def audit_world(out,world,*,dest=None):
    """Require exact extracted logic and a complete material/state readback."""
    dest=dest or out
    layout=read(out/'layout.json')
    audit=anvil.audit(world,layout)
    dump(dest/'audit.json',audit)
    if audit['status']!='PASS':
        raise ValueError(f"Anvil audit failed: {audit['differences'][:3]}")
    if layout.get('initial_state') or any('mode=subtract' in row[3] for row in layout['blocks']):
        from ..delivery import check_parked
        check_parked(layout,world)
    src=anvil.read_blocks(world,tuple(layout['low']),tuple(layout['high']),margin=0)
    actual=lvs.extract(layout,src)
    expected=read(out/'physical.json')
    normalized=json.loads(json.dumps(actual.graph))
    if expected!=normalized:
        dump(dest/'actual-physical.json',actual.graph)
        raise ValueError('saved-world logic does not match the extracted proof target')
    # Verify that the netlist has not been exchanged since the miter was run.
    g=actual.graph
    bundle=[g[k] for k in ('inputs','outputs','state','next','clock','nodes')]
    digest=hashlib.sha256(json.dumps(bundle,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    proof=read(out/'formal'/'equivalence.json')
    if proof['status']!='PROVED' or digest!=proof['physical_graph_sha256']:
        raise ValueError('saved-world logic lacks a matching proof')
    audit['physical_graph_sha256']=digest
    audit['netlist_match']=True
    if layout.get('instances'):
        from .. import macrocheck
        macros=macrocheck.verify(out,layout,src)
        dump(dest/'macro-audit.json',macros)
        audit['macros']={k:v for k,v in macros.items() if k!='detail'}
    if layout.get('pads'):
        from .. import padcheck
        pins=padcheck.verify({**layout,'blocks':src},actual)
        dump(dest/'pin-audit.json',pins)
        audit['pads']={k:v for k,v in pins.items() if k!='pins'}
    if 'display' in layout:
        scene=showcase.design(layout)
        result=showcase.audit(world,scene)
        dump(dest/'frame-audit.json',result)
        if result['status']!='PASS':raise ValueError(f"exhibit differs from the plan: {result['differences'][:3]}")
        audit['display_verified']=True
    dump(dest/'audit.json',audit)
    return audit


def measure(path):
    with path.open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
    if not rows:raise ValueError('no activity samples')
    result={k:sum(int(r[k]) for r in rows) for k in rows[0] if k not in ('vector','until_last_change_gt','max_changes_per_gt')}
    result.update(tests=len(rows),peak=max(int(r['max_changes_per_gt']) for r in rows),
                  last_change_gt=max(int(r['until_last_change_gt']) for r in rows))
    return result


def run_lab(out,take,*,build_only=False,reload=None,osc=False,_retry=True):
    args=[*runtime.lab_command(),'-Take',take,'-Build',str(out.resolve()),'-WaitForExit']
    if build_only:args.append('-BuildOnly')
    if osc:args.append('-Osc')
    if reload:args.extend(['-Reload',str(reload.resolve())])
    target=ROOT/'build/lab'/take
    print(f'Java 26.4 | {take} | {target}',flush=True)
    lab=read(out/'lab.json')
    wait_for_memory=min(900,lab['timeoutSeconds']/4) if lab.get('lowImpact') else 0
    status=subprocess.run(args,cwd=ROOT,timeout=lab['timeoutSeconds']+120+wait_for_memory,check=False)
    if _retry and (target/'teardown-stall.txt').exists():
        return run_lab(out,take+'_retry',build_only=build_only,reload=reload,osc=osc,_retry=False)
    evidence=target/'status.json'
    if status.returncode or not evidence.exists() or read(evidence)['status']!='PASS':
        raise ValueError('in-game verification failed, see '+str(target))
    return target


def verify_trace(out,name):
    tests=[v.split()[1:] for v in (out/'test.txt').read_text().splitlines() if v.startswith('test ')]
    with (out/f'{name}.csv').open(newline='',encoding='utf-8-sig') as f: samples=list(csv.DictReader(f))
    def rows(suffix):
        with (out/f'{name}_{suffix}.csv').open(newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))
    timing=rows('timing')
    states=rows('states')
    if len(samples)!=len(tests) or not tests:raise ValueError(f'{name}: incomplete test trace')
    for i,(sample,test,t) in enumerate(zip(samples,tests,timing,strict=True)):
        drive,expected=test[:2]
        if (sample['inputs'],sample['observed'],sample['expected'],sample['status'])!=(
            drive if drive!='-' else '',expected,expected,'PASS'):
            raise ValueError(f'{name}: mismatch on sample {i}')
        if int(t['pending_ticks'])!=0 or t['status']!='PASS' or int(t['vector'])!=i:
            raise ValueError(f'{name}: incomplete timing window {i}')
        if len(test)>2:
            if (states[i]['observed_q'],states[i]['expected_q'],states[i]['status'])!=(test[2],test[2],'PASS'):
                raise ValueError(f'{name}: bad register sample {i}')
    return len(tests)


def publish(out,top,key,source,install):
    route=runtime.saves()
    if install and not route.is_dir():raise ValueError('Java 26.4 game instance missing')
    name=('MineChip-' if read(out/'layout.json').get('brand')=='MineChip' else 'RedstoneEDA-II-')+top
    if (route/name).exists():name+='-'+key
    archive=out/(top+'.zip')
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for p in sorted(source.rglob('*')):
            if p.is_file():z.write(p,name+'/'+p.relative_to(source).as_posix())
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None:raise ValueError('save archive CRC failure')
    if install:
        shutil.copytree(source,route/name)
        return str(route/name)
    return None


def install_archive(out,report,verified_sha256):
    """Expose the independently verified archive as a new save, atomically.
    No writes to existing player worlds. The archive is held open from
    the last checksum to extraction so a path swap cannot change the bytes.
    """
    from tempfile import TemporaryDirectory
    route=runtime.saves()
    if not route.is_dir():raise ValueError('Java 26.4 game instance missing')
    top=report['top']
    brand=read(out/'layout.json').get('brand') if (out/'layout.json').is_file() else None
    base=('MineChip-' if brand=='MineChip' else 'RedstoneEDA-II-')+top
    with (out/(top+'.zip')).open('rb') as raw:
        if hashlib.file_digest(raw,'sha256').hexdigest()!=verified_sha256:
            raise ValueError('world file changed during qualification')
        raw.seek(0)
        with zipfile.ZipFile(raw) as z, TemporaryDirectory(prefix='rededa-',dir=route.parent) as temp:
            for entry in z.infolist():
                parts=entry.filename.split('/')
                if (len(parts)<2 or any(p in ('','.','..') or ':' in p or '\\' in p for p in parts)
                    or parts[0] not in (base,base+'-'+report['game']['lab'])):
                    raise ValueError('unrecognized save entry')
                z.extract(entry,temp)
            folders=list(Path(temp).iterdir())
            if len(folders)!=1 or not (folders[0]/'level.dat').is_file():
                raise ValueError('incomplete save')
            target=route/folders[0].name
            if target.exists():raise ValueError('save already exists, preserved: '+str(target))
            folders[0].rename(target)
    return str(target)


def clean_save(dest):
    """Prepare a vanilla copy of an isolated, never-driven lab world."""
    source=dest/'saves/chip'
    clean=dest/'release'
    shutil.copytree(source,clean,ignore=shutil.ignore_patterns('players','session.lock','level.dat_old'))
    f=nbt.load(clean/'level.dat')
    f['Data'].pop('singleplayer_uuid',None)
    f['Data']['DataPacks']['Enabled']=nbt.List[nbt.String]([nbt.String('vanilla')])
    f.save()
    return clean


def run(out,*,install=True,stress=2):
    """Release the clean pre-test state. A non-resettable machine may end
    its run at any Q; no internal reset or rewrite occurs during a test."""
    report=read(out/'report.json')
    top=report['top'];key=uuid.uuid4().hex[:10]
    dest=run_lab(out,'fab_'+key,build_only=True)
    clean=clean_save(dest)
    for a in ['readback.txt','initial.csv','status.json']:
        shutil.copyfile(dest/a,out/('fab_status.json' if a=='status.json' else a))
    audit=audit_world(out,clean)
    print('Anvil PASS |',audit['blocks_checked'],'blocks | physical netlist matched',flush=True)
    runs=[]
    if not 1<=stress<=20:raise ValueError('invalid number of independent test runs')
    autonomous=None
    if (out/'osc.json').exists():
        auto=run_lab(out,'osc_'+key,reload=clean,osc=True)
        spec=read(out/'osc.json')
        aperture=spec.get('mode')=='aperture'
        if spec.get('clock_link'):
            shutil.copyfile(auto/'events.csv',out/'osc-events.csv')
        logs=['bank-pulses.csv' if aperture else 'clock-skew.csv','run-trace.csv','clock-hold.csv']
        if spec.get('mode')=='mixed':
            logs.extend(['bank-pulses.csv','gated-windows.csv'])
        for f in logs:
            shutil.copyfile(auto/f,out/f)
        if (out/'program-rom.json').is_file():
            shutil.copyfile(auto/'rom-reads.csv',out/'rom-reads.csv')
        # Preserve aggregate activity at both sides of the physical RUN
        # pause, independently of the manual lever workload. Older releases
        # remain comparable through their original isolated lab records.
        if (auto/'activity.csv').is_file():
            shutil.copyfile(auto/'activity.csv',out/'osc-activity.csv')
        from ..synth.wallclock import preserve
        preserve(auto,out/'osc-wallclock.csv')
        s=read(auto/'status.json')
        dump(out/'osc-status.json',s)
        from .. import bankaudit, clockaudit
        autonomous=(bankaudit if aperture else clockaudit).verify(out)
        dump(out/'clock-audit.json',autonomous)
    for j in range(stress):
        name='reloaded' if j+1==stress else 'placed' if j==0 else 'repeat_'+str(j)
        run=run_lab(out,name+'_'+key,reload=clean)
        shutil.copyfile(run/'samples.csv',out/(name+'.csv'))
        for f in ['timing.csv','states.csv','activity.csv','events.csv','initial.csv','status.json']:
            shutil.copyfile(run/f,out/(name+'_'+f))
        if name=='reloaded':
            from ..synth.wallclock import preserve
            preserve(run,out/'reloaded_wallclock.csv')
        count=verify_trace(out,name)
        runs.append(name)
        print(name,'| PASS |',count,'settled samples',flush=True)
    retained=None
    if (out/'memory.json').exists():
        from .. import retention
        retained=retention.qualify(out,run/'saves/chip',key)
        print('SRAM retention PASS |',retained['readback'],'addresses |',retained['set_bits'],'stored ones',flush=True)
    cold=None
    if (out/'cold-program.json').exists():
        from .. import hierarchy
        cold=hierarchy.cold_reload(out,run/'saves/chip',key)
        print('Chip retention PASS |',cold['vectors'],'read-only samples |',cold['set_bits'],'stored ones',flush=True)
    save=publish(out,top,key,clean,install)
    return dict(status='PASS',save=save,game='Java 26.4',blocks_checked=audit['blocks_checked'],
        pretest_image=True,vectors_per_run=count,runs=runs,verification='independent loads of quiescent world',
        world_graph_match=True,lab=key,autonomous=autonomous,retention=retained,cold_reload=cold,pads=audit.get('pads')),measure(out/'reloaded_activity.csv')
