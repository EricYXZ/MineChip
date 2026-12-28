"""Production sample/commit path of a small in-place SRAM counter."""
from pathlib import Path
from itertools import product
import shutil
import pytest
from rededa import assembly,macro_rtl,macrogen,lvs,weave,padcheck,formal,arrayinfer

ROOT=Path(__file__).resolve().parents[1]
RTL=ROOT/"examples/macros/rtl"


def ram_controller(tmp_path,we="en",d="value + 2'd1"):
    path=tmp_path/"read_write.sv"
    path.write_text(f"""
module read_write(input wire clk,en, input wire [1:0] a,output wire [1:0] value);
rededa_sram #(.DEPTH(3),.WIDTH(2)) store(.clk(clk),.addr(a),.we({we}),.din({d}),.dout(value));
endmodule
""")
    design=macro_rtl.split([path],"read_write",[],allow_registers=True)
    links={'store':macrogen.make(macrogen.Spec("sram",3,2))}
    return path,design,links


@pytest.mark.parametrize("gated",[False,True])
def test_every_state_and_edge(tmp_path,gated):
    src,design,masters=ram_controller(tmp_path,"en & (value != 2'd3)" if gated else "en")
    chip,graph=assembly.build(design,masters,weave.load_process(weave.PDK))
    assert len(chip.captures)==2+gated
    assert len(graph.graph["state"])==6
    assert len(graph.graph["next"])==6
    assert graph.stats["cts"]["min_commit_setup_rt"]>=6
    assert graph.stats["cts"]["first_commit_rt"]>graph.stats["cts"]["last_sample_close_rt"]
    assert not padcheck.verify(vars(chip),graph)["nc"]
    for q,en,addr in product(range(64),range(2),range(4)):
        state={name:(q>>i)&1 for i,name in enumerate(chip.registers)}
        v=graph.values({"en":en,"a[0]":addr&1,"a[1]":addr>>1},state)
        val=(q>>(2*addr))&3
        expected=q
        if en and addr<3 and not(gated and val==3):
            expected=(q & ~(3<<(2*addr))) | (((val+1)%4)<<(2*addr))
        assert sum(v["next"][k]<<i for i,k in enumerate(chip.registers))==expected
        assert sum(v["outputs"][k]<<i for i,k in enumerate(chip.outputs))==val
    if shutil.which("yosys"):
        model=tmp_path/'ram.v'
        model.write_text(macrogen.GENERIC_RAM)
        report=formal.prove([src,model],"read_write",graph.graph,tmp_path/'formal')
        assert report["status"]=="PROVED" and report["checked_bits"]==8


def test_early_writeback_clock_is_rejected(tmp_path):
    _,design,masters=ram_controller(tmp_path)
    p=assembly.Assembly(design,masters,weave.load_process(weave.PDK),commit_delay=12)
    with pytest.raises(lvs.RuleError) as exc:lvs.extract(vars(p),p.blocks)
    assert exc.value.info['rule']=="RAM.PRELOAD"


def test_repair_does_not_trust_timing_tags(tmp_path):
    _,design,masters=ram_controller(tmp_path)
    p,g=assembly.build(design,masters,weave.load_process(weave.PDK))
    actual=dict(p.blocks)
    for q,label in p.tags.items():
        if label=="CLK.COMMIT" and p.blocks[q].startswith("repeater"):
            actual[q]=actual[q].replace('delay=4','delay=1')
    with pytest.raises(lvs.RuleError) as exc:lvs.extract(vars(p),actual)
    assert exc.value.info["rule"]=="RAM.PRELOAD"
    with pytest.raises(lvs.RuleError):lvs.extract({**vars(p),"captures":{}},p.blocks)
    with pytest.raises(lvs.RuleError):lvs.extract({**vars(p),"captures":dict.fromkeys(p.captures,next(iter(p.registers.values())))},p.blocks)


def test_two_real_domains_and_one_temporary_clock():
    d=arrayinfer.split([RTL/'sweep.sv'],'sweep',allow_feedback=True)
    links={'histogram':macrogen.make(macrogen.Spec('sram',5,4))}
    p,g=assembly.build(d,links,weave.load_process(weave.PDK),mode="cut3",half=370)
    t=g.stats['cts']
    assert t["banks"]==3 and t["commit_skew_rt"]==0
    assert t["min_commit_setup_rt"]>=6 and t["min_interbank_hold_rt"]>=3
    assert t["sinks"]==31 and len(g.graph["state"])==27
    assert len(p.captures)==4 and len(p.events)==11
    assert set(p.registers).isdisjoint(p.captures)
    assert not any("redstone_wire" in k for k in p.blocks.values())
    assert p.oscillator["period_gt"]==1480
