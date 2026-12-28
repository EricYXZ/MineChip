"""Interchangeability and behavior across freshly generated memory variants."""
import shutil
import zipfile
import pytest
from rededa import macrogen, hierarchy, lvs, padcheck, laneplan


def word(k,w):return [(k>>i)&1 for i in range(w)]


def test_ordered_assignment_optimum():
    from itertools import combinations
    for target in [(0,6),(4,8,10),(5,7,11),(0,0,0,8)]:
        columns=[0,2,6,8,12,14]
        cost,where=laneplan.assign(list(zip(target,range(len(target)))),columns)
        best=min(sum(abs(a-b) for a,b in zip(t,target)) for t in combinations(columns,len(target)))
        assert cost==best
        assert sum(abs(where[i]-a) for i,a in enumerate(target))==best
        assert len(set(where.values()))==len(target)
    with pytest.raises(ValueError):laneplan.assign([(1,1),(2,2)],[1])


@pytest.mark.parametrize("depth,width",[(2,1),(3,2),(4,4),(5,3),(13,7),(16,3),(17,5),(33,1),(65,7)])
def test_content_independent_rom(depth,width):
    words=tuple((((r*3+5)^7)*19)%(1<<width) for r in range(depth))
    macro=macrogen.make(macrogen.Spec("rom",depth,width,words=words))
    mask=macrogen.make(macrogen.Spec("rom",depth,width,words=(0,)*depth))
    assert (macro.inputs,macro.outputs,macro.size)==(mask.inputs,mask.outputs,mask.size)
    assert all("lever" not in b and "lamp" not in b and "redstone_wire" not in b for b in macro.blocks.values())
    f=macrogen.fixture(macro)
    extracted=lvs.extract(vars(f),f.blocks)
    for row in range(1<<(depth-1).bit_length()):
        values=extracted.values(dict(zip(f.inputs,word(row,len(f.inputs)))))
        assert list(values['outputs'].values())==word(words[row] if row<depth else 0,width)


@pytest.mark.parametrize("depth,width",[(2,1),(3,1),(3,2),(6,3),(9,4),(13,7),(17,5),(32,1),(37,9)])
def test_sram_extract_and_address_selection(depth,width):
    m=macrogen.make(macrogen.Spec('sram',depth,width))
    assert not set(m.inputs.values())&set(m.outputs.values())
    assert len(m.registers)==width*depth
    assert set(m.inputs.values())<=set(m.blocks)
    assert all(q[2]==0 for q in m.inputs.values())
    assert all(q[2]==m.high[2] for q in m.outputs.values())
    f=macrogen.fixture(m)
    ext=lvs.extract(vars(f),f.blocks)
    assert padcheck.verify(vars(f),ext)['contacts']==len(m.inputs)+width
    names=list(f.registers)
    init=word(0x24924659*(1<<(width*depth//2))+271,width*depth)
    state=dict(zip(names,init))
    aw=(depth-1).bit_length()
    for addr in sorted({0,depth//2,depth-1,(1<<aw)-1}):
        for we in (0,1):
            data=word(addr+13,width)
            inp=dict(zip([k for k in f.inputs if k!='clk'],[we,*word(addr,aw),*data],strict=True))
            val=ext.values(inp,state)
            result=list(init)
            read=word(0,width) if addr>=depth else init[addr*width:(addr+1)*width]
            if we and addr<depth:result[addr*width:(addr+1)*width]=data
            assert [val["next"][n] for n in names]==result
            assert [val["outputs"][k] for k in f.outputs]==read


@pytest.mark.parametrize("case",[
    ("other",8,8),("sram",0,1),("sram",True,2),("sram",4,0),("sram",4097,1),("sram",129,512),
    ("sram",2,1,"../bad"),("sram",2,1,"rededa_sram_1r1w"),("rom",2,4,"one",(7,)),
    ("rom",2,1,"bad",(1,2)),("sram",4,1,"ram",(1,2,3,4)),("sram_1r1w",3,513),
])
def test_invalid_generator_specs(case):
    with pytest.raises(ValueError):macrogen.Spec(*case)


@pytest.mark.skipif(not shutil.which("yosys"),reason="independent reference missing")
def test_catalog_round_trip_and_corruption(tmp_path):
    dest=tmp_path/"cells"
    specs=[macrogen.Spec("sram",3,2), macrogen.Spec("rom",5,3,words=(1,2,3,4,7)),
           macrogen.Spec("sram_1r1w",6,3)]
    macrogen.library(specs,dest)
    a=macrogen.bundle(dest)
    assert a.is_file()
    with zipfile.ZipFile(a) as z:
        assert z.testzip() is None
        z.extractall(tmp_path/"copy")
    defs,paths=hierarchy.catalog([tmp_path/"copy"])
    assert defs=={s.name:s for s in specs}
    for s in specs:
        folder=paths[s.name]
        for suffix in [".lib",".sv",".lef",".blackbox.v",".svg"]:
            assert (folder/(s.name+suffix)).is_file()
        for item in ("macro.html","abstract.json","layout.json","physical.json","bom.csv"):
            assert (folder/item).is_file()
    cell=dest/specs[0].name
    f=cell/"layout.json"
    f.write_bytes(f.read_bytes()+b" ")
    with pytest.raises(ValueError):hierarchy.catalog([dest])
    with pytest.raises(ValueError):macrogen.bundle(dest)
