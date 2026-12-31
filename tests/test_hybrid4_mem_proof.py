"""Physical memory proof coverage and negative controls. No Java world required."""
from copy import deepcopy
import json

import pytest

from tools.hybrid4 import mem_proof as proof, mem_verify_faults as defects, mem_workload, memory
from tools.hybrid4.mem_extract import Extracted, components
from tools.hybrid4.mem_verify import integer_check


def test_iterative_scc_classifies_self_loop_and_large_acyclic_depth():
    graph={i:(i-1,) for i in range(1,5000)}
    graph.update({0:(),5000:(5000,),5001:(5002,),5002:(5001,4999)})
    assert set(components(graph)) == {frozenset({5000}),frozenset({5001,5002})}


@pytest.mark.parametrize("reads,width,variant",[(1,8,1),(1,32,4),(2,16,1)])
def test_cuts_have_one_state_per_nibble_and_physical_observations(reads,width,variant):
    board=memory.build(16,width,reads,variant=variant)
    e=Extracted(board)
    assert len(e.cuts)==len(e.cells)==16*width//4
    assert len(e.banks)==2*reads*width//4
    assert min(e.handoff)==4
    assert bool(e.shared_taps)==(reads==2)
    assert all(e.deps[cell.feedback]==e.eq[cell.feedback][1][1:]
               and cell.retained not in e.deps[cell.feedback] for cell in e.cells.values())
    report=integer_check(e)
    assert report["address_control_cases"]==8*16**(reads+1)
    assert report["write_levels_per_cell"]==16
    pins,expect=proof.probes(board)
    render=proof.imager(board)
    assert len(set(pins))==2*len(board.outputs)
    for stage in mem_workload.cold(width,reads):
        frame=stage[-1]
        blocks,levels=render(frame.drive,frame.held,frame.words)
        assert blocks.keys()==board.blocks.keys() and levels.keys()==set(e.comparators)
        assert "".join(format(levels[p],"x") for p in pins)==expect(frame.drive,frame.held,frame.words)
        for j in range(width//4):
            assert {levels[e.cells[r,j].feedback] for r in range(16)}==set(range(16))


@pytest.mark.parametrize("effect",["leak","swapped","backfeed","bank","skew","late"])
def test_negative_programming_and_bus_mutations_are_not_silently_accepted(effect):
    board=memory.build(16,8,2,variant=1)
    if effect=="backfeed":
        with pytest.raises(ValueError,match="feedback"):
            Extracted(defects.backfeed(board))
    elif effect=="bank":
        with pytest.raises(ValueError,match="bank"):
            integer_check(Extracted(defects.masked_bank(board)))
    elif effect=="swapped":
        with pytest.raises(ValueError,match="feedback|write"):
            integer_check(Extracted(defects.swapped_address(board)))
    elif effect=="leak":
        with pytest.raises(ValueError,match="read"):
            integer_check(Extracted(defects.leaking_read(board)))
    else:
        e=Extracted(board)
        bad=deepcopy(board)
        if effect=="skew":
            side=next(iter(e.locks.values()))[1][1]
            current=e.eq[side][3]
            bad.blocks[side]=bad.blocks[side].replace(f"delay={current}",f"delay={current%4+1}")
        else:
            side=e.eq[e.cells[0,0].write][1][1]
            bad.blocks[side]=bad.blocks[side].replace("delay=4","delay=1")
        with pytest.raises(ValueError,match="skew|handoff"):
            Extracted(bad)


def test_mixed_memory_receipt_binds_all_geometry_and_storage_cuts(tmp_path):
    board=memory.build(16,8,1,variant=1)
    record=proof.certify(board,tmp_path)
    assert record["checked_bits"]==1144 and record["storage_loops"]==32
    assert proof.certify(proof.load_board(tmp_path),tmp_path,replay=True)==record
    part=tmp_path/"converters-only"
    whole=defects.adc_study(board,part,inject=False,basis=tmp_path)
    joined=whole["proofs"][0]
    assert joined["array_bits"]==1144 and joined["converter_bits"]==48
    assert joined["checked_bits"]==1192 and len(joined["free_bus_inputs"])==2
    assert defects.adc_study(board,part,inject=False,replay=True)==whole
    path=tmp_path/"cuts.json"
    changed=json.loads(path.read_bytes())
    changed[0]["retained"]=changed[1]["retained"]
    path.write_text(json.dumps(changed),encoding="utf8")
    with pytest.raises(ValueError,match="changed memory certificate"):
        proof.certify(board,tmp_path,replay=True)


@pytest.mark.parametrize("variant,mask",[(5,{0}),(6,{0,1}),(7,{0,1})])
def test_independent_write_and_capture_phases(variant,mask,tmp_path):
    from tools.hybrid4 import proof_strobe
    board=memory.build(16,8,2,variant=variant)
    e=Extracted(board)
    assert e.read_inhibited==mask and integer_check(e)["status"]=="PASS"
    certificate=proof_strobe.certify(board,tmp_path)
    assert proof_strobe.certify(board,tmp_path,replay=True)==certificate
    if len(e.walls)==2:
        assert [r["pin"] for r in certificate["columns"]]==[len(board.inputs)-3,len(board.inputs)-1]
        assert sum(r["checked_bits"] for r in certificate["columns"])==certificate["checked_bits"]
        changed=deepcopy(board)
        changed.inputs[-3],changed.inputs[-1]=changed.inputs[-1],changed.inputs[-3]
        with pytest.raises(ValueError,match="changed"):
            proof_strobe.certify(changed,tmp_path,replay=True)
    for we in (0,1):
        for capture in (0,1):
            drive="0"*(len(board.inputs)-3)+f"{we}0{capture}"
            words=(255,)*16
            q0=0 if we else 255
            q1=0 if we and 1 in mask else 255
            held=format(q0|(q1<<8),"016b")[::-1] if capture else "0"*16
            blocks,levels=e.image(drive,held,words)
            assert blocks.keys()==board.blocks.keys()
            for pin,spine in e.walls.items():
                phase=drive[board.inputs.index(pin)]=="1"
                assert all(levels[p]==15*phase for p in spine.readers)
                assert all(f"lit={str(phase).lower()}" in blocks[x,y,z+1] for x,y,z in spine.readers)
