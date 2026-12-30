"""Physical tests use real voxel geometry, observable errors and no labels."""
import copy
import itertools
import json
import shutil
from pathlib import Path

import pytest

from rededa.pnr import weave3
from rededa import (
    checkpoint, fabric, forest, lvs, memrtl, optimize,
    padcheck, patterns, rtl, sram, weave,
)
from rededa.voxel import Chip

ROOT = Path(__file__).resolve().parents[1]
PDK = weave.load_process(weave.PDK)
native = pytest.mark.skipif(
    not any(shutil.which(x) for x in ["g++","clang++","wsl.exe"]),
    reason="folded grids require the native routing helper"
)


def design(tmp_path,body):
    src=tmp_path/'dut.sv'
    src.write_text(body,encoding='utf8')
    return rtl.read_design(src,'dut',adder='auto')


def binary_result(p,inputs,state=None):
    return lvs.extract(vars(p),p.blocks).values(inputs,state)


def test_bad_assignment_reports_source(tmp_path):
    with pytest.raises(ValueError,match='expected expression'):
        design(tmp_path,'module dut(output b); assign b=; endmodule')


@pytest.mark.parametrize('mapper',['binary','parity','factor','cut2','cut3','cut4d'])
def test_no_implicit_negation_of_zero_or_shared_physical_output(tmp_path,mapper):
    src='''module dut(input wire a,b,output wire [6:0] y);
           assign y={1'b1,~(a&1'b0),1'b0,a,b,a,b};endmodule'''
    g=design(tmp_path,src)
    c=fabric.cover(g,mapper)
    p=Chip(weave3.edge_route(fabric.plan(c)),PDK,'pads',68)
    phy=lvs.extract(vars(p),p.blocks)
    assert len(set(p.outputs.values()))==7
    assert padcheck.verify(vars(p),phy)['contacts']==9
    for a,b in itertools.product((0,1),repeat=2):
        bits=phy.values({'a':a,'b':b})['outputs']
        assert list(bits.values())==[b,a,b,a,0,1,1]


@pytest.mark.parametrize('n,m',[(2,1),(2,2),(4,1)])
def test_all_storage_cells_all_states(n,m):
    a=sram.make(n,m)
    phy=lvs.extract(vars(a),a.blocks)
    assert len(phy.graph['state'])==n*m
    assert phy.stats['cts']['pulse_width_rt']==8
    assert phy.stats['materials'].get('redstone_wire',0)==0
    assert len(a.registers)==sum(r['slave']==r['q'] for r in a.registers.values())
    for old,addr,we,din in itertools.product(range(1<<(n*m)),range(n),range(2),range(1<<m)):
        q=dict(zip(a.registers,map(int,patterns.word(old,n*m)),strict=True))
        d=patterns.word(addr,n.bit_length()-1)+patterns.word(din,m)
        pins=dict(zip(phy.graph['inputs'],[we,*map(int,d)],strict=True))
        out=phy.values(pins,q)
        assert ''.join(map(str,out['outputs'].values()))==patterns.word(old>>(addr*m)&((1<<m)-1),m)
        mask=((1<<m)-1)<<(m*addr)
        new=(old&~mask)|(din<<(m*addr)) if we else old
        assert list(out['next'].values())==list(map(int,patterns.word(new,n*m)))


@pytest.mark.parametrize('n,m',[(4,4),(8,8),(16,8),(32,8)])
def test_array_geometry_and_traffic(n,m):
    p=sram.make(n,m)
    phy=lvs.extract(vars(p),p.blocks)
    assert p.size[1]==15
    assert len(p.blocks)<n*m*70
    assert not padcheck.verify(vars(p),phy)['nc']
    state=dict.fromkeys(p.registers,0)
    for row in memrtl.observations(n,m,profile='smoke'):
        inputs=dict(zip(phy.graph['inputs'],map(int,row.drive[:-1]),strict=True))
        if row.rising:state=phy.values(inputs,state)['next']
        assert list(state.values())==list(map(int,row.expected_q))
        assert list(phy.values(inputs,state)['outputs'].values())==list(map(int,row.expected))


def test_memory_lock_removed():
    p=sram.make(4,2)
    r=next(iter(p.registers.values()))
    p.blocks.pop(r['lock'])
    with pytest.raises(lvs.RuleError,match='RAM.LOCK'):
        lvs.extract(vars(p),p.blocks)


def test_pulse_filter_fault():
    p=sram.make(4,2)
    for z in (-7,-6):
        loc=-4,p.base-9,z
        p.blocks[loc]=p.blocks[loc].replace('delay=4','delay=1')
    with pytest.raises(lvs.RuleError,match='RAM.WIDTH'):
        lvs.extract(vars(p),p.blocks)


def test_wrong_row_produces_semantic_failure():
    p=sram.make(4,2)
    x=-14;y=p.base-6
    p.blocks[x+2,y,0]=p.blocks.pop((x,y,0))
    q=dict.fromkeys(p.registers,0)
    sel={'we':1,'addr[0]':0,'addr[1]':0,'din[0]':1,'din[1]':0}
    assert not binary_result(p,sel,q)['next']['mem[0][0]']


def test_rail_range_and_held_levels(tmp_path):
    from rededa import negotiated

    c=fabric.cover(design(tmp_path,'module dut(input a,b,output y);assign y=a^b;endmodule'))
    plan=weave3.schedule(c,perimeter=True)
    placed=weave3.edge_route(plan)
    assert isinstance(placed,negotiated.Packed) and placed.edge_contacts
    assert all(placed.left[0,v]==0 for v in c.inputs.values())
    assert len({placed.coord[0,v] for v in c.inputs.values()})==len(c.inputs)
    with pytest.raises(ValueError,match='west-edge source rows'):
        weave3.edge_route(plan,source_rows=dict.fromkeys(c.inputs.values(),0))
    p=Chip(placed,PDK,'rail',68)
    phy=lvs.extract(vars(p),p.blocks)
    assert phy.stats['materials']['powered_rail']==18
    assert padcheck.verify(vars(p),phy)['connected_inputs']==2
    for i,j in itertools.product((0,1),repeat=2):
        assert phy.values({'a':i,'b':j})['outputs']['y']==(i^j)
    p.blocks.pop(next(k for k,b in p.blocks.items() if b.startswith('powered_rail')))
    with pytest.raises(lvs.RuleError):lvs.extract(vars(p),p.blocks)


@pytest.mark.parametrize('pitch',[4,6,8,10])
@pytest.mark.parametrize('count',[1,2,3,5,7,8,9,11,12,13,16,17,21,32])
def test_forks_balance_odd_populations(count,pitch):
    pts=[pitch*i+1 for i in range(count)]
    tree=forest.plan(pts)
    def walk(node,t):
        if not node.height:
            assert t==tree.cost
            return [node.location]
        found=[]
        for sub,cost in node.routes:
            repeaters=abs(node.location-sub.location)//2
            assert repeaters<=cost<=4*repeaters
            found+=walk(sub,t+cost)
        return found
    assert sorted(walk(tree,0))==pts


@native
@pytest.mark.parametrize('columns',[1,2,3,4])
def test_board_tree_and_manual(columns):
    g=rtl.read_design(ROOT/'examples/clocked/shift_lights.sv','shift_lights')
    opt=optimize.Options(mapper='cut4d',grid=(16,18,columns),schedule='late',cycle='capture',iters=600)
    row,p,phy=optimize.search(g,PDK,opt,[])
    tree=phy.stats['cts']
    assert p.oscillator and tree['sinks']==16 and tree['skew_rt']==0
    assert tree['setup_slack_rt']>=12
    assert len(p.pads)==11 and p.pad_result['connected_inputs']==1
    assert phy.values({'reset':0},dict.fromkeys(p.registers,0))['next']['q[0]']==1
    assert phy.values({'reset':1},dict.fromkeys(p.registers,1))['next']['q[0]']==0
    fault=copy.deepcopy(p.blocks)
    ref=tuple(p.oscillator['root'])
    fault[ref]=fault[ref].replace('delay=1','delay=2')
    path=next(iter(p.registers.values()))
    x,y,z=path['master']
    fault[x,y,z+1]=fault[x,y,z+1].replace('delay=4','delay=1')
    with pytest.raises(lvs.RuleError,match='HOLD_FALL|CLK.SKEW'):lvs.extract(vars(p),fault)


@native
def test_register_checkpoint_identity(tmp_path):
    g=rtl.read_design(ROOT/'examples/clocked/bcd_counter.sv','bcd_counter')
    opt=optimize.Options(mapper='cut4d',grid=(9,9,1),schedule='late')
    row,p,phy=optimize.search(g,PDK,opt,[])
    raw=checkpoint.encode(p.pack,row['mapper'],row['schedule'],1)
    dst=tmp_path/'route.json'
    dst.write_text(json.dumps(raw))
    options=optimize.Options(floorplan=str(dst))
    _,clone,result=optimize.search(g,PDK,options,[])
    assert clone.blocks==p.blocks and result.graph==phy.graph
    for mode in ('binding','coordinates','order','polarity'):
        bad=copy.deepcopy(raw)
        if mode=='binding':bad['binding']='000'
        if mode=='coordinates':bad['keys'][0][2]=-1
        if mode=='order':bad['keys'][0],bad['keys'][1]=bad['keys'][1],bad['keys'][0]
        if mode=='polarity':bad['keys'][0][-1]=1
        dst.write_text(json.dumps(bad))
        with pytest.raises(ValueError):optimize.search(g,PDK,options,[])


@native
def test_interleaved_clock_network(tmp_path):
    # Use a sufficiently deep circuit to hide the outer Z levels.
    g=rtl.read_design(ROOT/'examples/reference/serial_stack.sv','serial_stack')
    opts=optimize.Options(mapper='cut4d',grid=(20,24,4),schedule='balanced',cts='buried',spread=True,iters=600)
    _,p,phy=optimize.search(g,PDK,opts,[])
    assert p.bank_top==p.top+4
    assert phy.stats['cts']['skew_rt']==0
    assert any(k[1]<p.top and k[2]>0 and v.startswith('CLK.Z.') for k,v in p.tags.items())
    q=dict.fromkeys(p.registers,0)
    data=dict.fromkeys(p.plan.c.inputs,0)
    data['push']=1;data['literal']=1
    v=phy.values(data,q)
    assert v['next']['q[1]']==1
    assert not any(v['outputs'].values())


def test_adaptive_fanout_bound():
    # Levelized fanout is bounded by a row, even with long-lived buses.
    c=fabric.Circuit(inputs={'a':2,'b':3},state={},clock=None)
    for i in range(4,26):c.gates[i]=fabric.Gate((2,i-1),True)
    c.outputs={'y':25}
    p=fabric.plan(c)
    assert next(optimize.grids(p,optimize.Options()))[0]<12
