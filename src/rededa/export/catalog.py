"""Build a portable project browser from verified artifacts. No web server."""
from __future__ import annotations
import base64
import json
import hashlib
import zipfile
from pathlib import Path
from .. import studio
from ..export import dump


def _check_cameras(folder, prefix, photos, name):
    """Only export validated relative URLs from the registered camera list."""
    capture = studio.read_json(folder / "photo-capture.json")
    digest_map = capture.get("images")
    if capture:
        status = capture.get("status") or {}
        if len(photos) != status.get("total_views") or status.get("status") != "PASS":
            raise ValueError("incomplete photo archive: " + name)
    for camera in photos:
        filename = camera["id"] + ".png"
        camera["url"] = prefix + filename
        if digest_map is not None:
            with (folder / filename).open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != digest_map.get(filename):
                    raise ValueError("photo differs from capture: " + name + "/" + filename)


def _peers(root, templates):
    """Index the other verified library by *top*, never by a guessed folder id."""
    work = studio.Workspace(root)
    if not templates:
        work.v2 = work.stock
    peers = {}
    for p in work.listing()["projects"]:
        if p["origin"] not in ("v2", "v3") or p["status"] != "verified" or not p["hasZip"]:
            continue
        key = p["top"]
        # Multiple runs with the same top are ambiguous. Never choose by mtime.
        peers[key] = p["id"] if key not in peers else None
    return work, peers


def _snapshot(work, pid, source):
    """Keep only the fields shown by the offline two-world comparison."""
    other = work.project(pid, detail=True)
    p = other["project"]
    seal = other["signoff"]
    folder = work.locate(pid)
    archive = folder / (p["top"] + ".zip")
    with archive.open("rb") as data:
        digest = hashlib.file_digest(data, "sha256").hexdigest()
    if not studio.closed(seal, p["top"]) or digest != seal["archive_sha256"]:
        raise ValueError("companion archive changed: " + p["top"])
    prefix = folder.relative_to(work.root).as_posix() + "/"
    _check_cameras(folder, prefix, other["photos"], p["top"])
    code = other["source"].rstrip("\n")
    fields = ("top", "area", "blocks", "delay_rt", "volume", "size")
    return dict(
        **{k: p[k] for k in fields},
        period_gt=(seal.get("clock") or {}).get("period_gt"),
        archive=digest,
        photos=other["photos"],
        frame=other["photoFrame"],
        sameText=bool(code) and source.rstrip("\n") == code,
    )


def package(root, *, templates=False, paired=False):
    root=Path(root).resolve()
    tools=studio.web_assets(root)
    work=studio.Workspace(root)
    if templates:
        work.v2=root/'build/template-validation'
    peers, by_top = _peers(root, templates) if templates or paired else (None, {})
    items=[]; summary=[]
    for p in work.listing()['projects']:
        if p['origin'] not in ('v2','v3') or p['status']!='verified' or not p['hasZip']:continue
        pid=p['id'];folder=work.locate(pid)
        detail=work.project(pid,detail=True)
        r=detail['report']
        prefix=folder.relative_to(root).as_posix()+'/'
        name=r['top']
        seal=detail['signoff']
        archive=folder/(name+'.zip')
        with archive.open("rb") as stream:
            expected=hashlib.file_digest(stream,'sha256').hexdigest()
        if not studio.closed(seal,name) or seal["archive_sha256"]!=expected:
            raise ValueError("world differs from the published signoff: "+name)
        with zipfile.ZipFile(archive) as world:
            roots=[x.split('/')[0] for x in world.namelist() if x.endswith('/level.dat')]
        if len(roots)!=1 or not roots[0] or roots[0] in ('.','..') or '\\' in roots[0]:
            raise ValueError('archive has no unique world: '+name)
        trace=work.trace(pid)
        if not trace['points']:raise ValueError('missing game trace: '+name)
        detail['trace']=trace
        if p.get("hasManualTrace") and trace["kind"] == "clock":
            manual = work.trace(pid, manual=True)
            if manual["kind"] != "manual" or manual["outputs"] != trace["outputs"]:
                raise ValueError("missing or inconsistent manual trace: " + name)
            detail["manual"] = manual
        detail['pads']=work.pads(pid)
        if not detail['pads']['pads']:raise ValueError('missing contacts: '+name)
        fields=('top','format','clock','clock_edges','formal','core','materials','stages','period_gt',
                'drc_errors','delay_rt','settle_gt','macro','engine','activity','registers','game','pads','cts')
        detail['report']={k:r[k] for k in fields if k in r}
        g=detail['report']['game']
        # Redirect the archive, inspection view and real photos to their
        # relative locations. Never include server-local paths in the shell.
        g['save']=g['save'].replace('\\','/').rstrip('/').split('/')[-1] if g.get('save') else None
        if g['save'] and g['save']!=roots[0]:
            raise ValueError('archive and installed names disagree: '+name)
        p=detail['project']
        p.update(viewerUrl=prefix+'index.html',zipUrl=prefix+name+'.zip',
                 macroUrl=prefix+'macro.html' if p.get('macroUrl') else None,
                 libraryUrl=prefix+'exports/macros.zip' if p.get('libraryUrl') else None,
                 photoUrl=(prefix+'overview.png') if p.get('photoUrl') else None,canRelease=False)
        _check_cameras(folder, prefix, detail["photos"], name)
        if by_top.get(name):
            detail["counterpart"] = _snapshot(peers, by_top[name], detail["source"])
        items.append(detail)
        summary.append(dict(name=name,folder=prefix,world=roots[0],size=r['size'],area=r['area'],volume=r['volume'],
               photos=len(detail['photos']),comparison_rows=len((detail.get('search') or {}).get('rows',[])),
               blocks=r['blocks'],registers=r['registers'],contacts=len(detail['pads']['pads']),
               data_tests=g['vectors_per_run']*len(g['runs']),dust=r['materials'].get('redstone_wire',0),
               automatic_edges=(g.get('autonomous') or {}).get('edges',0),period_gt=(g.get('autonomous') or {}).get('period_gt'),
               skew_gt=(g.get('autonomous') or {}).get('skew_gt'),retained_words=(g.get('retention') or {}).get('readback',0),
               closure=p.get('closure'),macros=p.get('macroInstances',0),cold_samples=(g.get('cold_reload') or {}).get('vectors',0),
               formal=r['formal']['status'],game=g['status'],proof_bits=r['formal'].get('checked_bits'),
               clock_model=seal['timing']['clock_model'],nc=len(seal['pads']['nc']),
               commit_skew_gt=(seal.get('clock') or {}).get("commit_skew_gt"),
               capture_bits=seal['timing'].get('capture_bits',0),loads=seal['loads'],
               archive_sha256=expected))
    if not items:raise ValueError('no verified projects found')
    if templates:
        expected_names=sorted(Path(path).stem for path in studio.TEMPLATES)
        if sorted(row['name'] for row in summary)!=expected_names:
            raise ValueError('a complete, unique CLOSED project is required for every template')
    items.sort(key=lambda d:d['project']['top'])
    summary.sort(key=lambda d:d['name'])
    data=json.dumps(items,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    data=data.replace('&','\\u0026').replace('<','\\u003c').replace('>','\\u003e')
    page=(tools/'studio.html').read_text(encoding='utf8')
    font=base64.b64encode((tools/'Geist.woff2').read_bytes()).decode()
    def resource(name, mime):
        path = tools / name
        if path.is_relative_to(root):
            return path.relative_to(root).as_posix()
        return 'data:' + mime + ';base64,' + base64.b64encode(path.read_bytes()).decode('ascii')

    page=page.replace('/Geist-LICENSE.txt',resource('Geist-LICENSE.txt', 'text/plain;charset=utf-8'))
    page=page.replace('/Geist.woff2','data:font/woff2;base64,'+font)
    page=page.replace('/cells/index.html','build/pdk/cells/index.html')
    page=page.replace('/memory/index.html','build/memory-pdk/index.html')
    pixel=base64.b64encode((tools/'MineChip.woff2').read_bytes()).decode()
    page=page.replace('/MineChip.woff2','data:font/woff2;base64,'+pixel)
    page=page.replace('/MineChip-LICENSE.txt',resource('MineChip-LICENSE.txt', 'text/plain;charset=utf-8'))
    page=page.replace('/minechip-mark.svg',resource('minechip-mark.svg', 'image/svg+xml'))
    page=page.replace('__STUDIO_TOKEN__','').replace('const staticData=null;', 'const staticData='+data+';')
    page=page.replace('编辑 RTL','查看 RTL').replace('<title>本地设计台','<title>离线工程库')
    if 'const staticData=[' not in page:raise ValueError('studio template not found')
    if templates:
        page=page.replace('离线工程库','模板实测库')
        page=page.replace('const companionPage=null;', "const companionPage='index.html';")
    elif paired:
        if not studio.safe(root/'templates.html') or not work.published_templates():
            raise ValueError('publish the verified template gallery first')
        page=page.replace('const companionPage=null;', "const companionPage='templates.html';")
    target=root/('templates.html' if templates else 'index.html')
    target.write_text(page,encoding='utf8')
    folder = work.v2 if templates else work.v3
    folder.mkdir(exist_ok=True, parents=True)
    dump(folder/'catalog.json',summary)
    return summary

if __name__=='__main__':
    items=package(studio.ROOT)
    print(len(items),'verified projects')
