"""The input schedule, regenerated carry chain, strobes and negative contacts."""

from copy import deepcopy
from pathlib import Path
from random import Random

import pytest

from tools.audit_generality import scan
from tools.hybrid4 import proof, workload as wl
from tools.hybrid4.alu import Alu
from tools.hybrid4.extract import Extracted


def test_hybrid_general_methods():
    root=Path(__file__).resolve().parents[1]/"tools/hybrid4"
    failures=[error for p in sorted(root.rglob("*.py"))
              for error in scan(p.relative_to(root).as_posix(),p.read_text(encoding="utf-8-sig"))]
    assert not failures, failures


@pytest.mark.parametrize("width",(8,32))
def test_limb_coverage_flags_and_three_phase_cold_parks(width):
    corpus=wl.schedule(width)
    assert len(set(corpus))==len(corpus)==1024
    assert wl.coverage(width,corpus)==[1024]*(width//4)
    assert wl.schedule(width,wl.SEED+1)!=corpus
    mask=(1<<width)-1
    assert wl.oracle(width,mask,0,0,1)=="0"*width+"1100"
    assert wl.oracle(width,0,0,1,1)=="1"*width+"1010"
    assert wl.oracle(width,mask//2,0,0,1)=="0"*(width-1)+"1"+"0011"
    assert wl.oracle(width,1<<(width-1),1,1,0)=="1"*(width-1)+"0"+"0001"
    stages=wl.cold_stages(width)
    assert len(stages)==4 and all(a[-1]==b[0] for a,b in zip(stages,stages[1:]))
    assert len({s[-1][1] for s in stages})==4
    rows=wl.vectors(width)
    assert len(rows)==wl.GROUP*(wl.SCORED+wl.WARMUP+1)
    assert rows[0][1]=="0"*(width+4)
    for j,(drive,outputs) in enumerate(rows):
        assert (drive[-1]=="1") == (j%3==1)
        if j and j%3!=1:
            assert outputs==rows[j-1][1]


@pytest.mark.parametrize("width",(8,32))
def test_independent_physical_probes_and_stable_mask_endpoints(width):
    board=Alu(width).build()
    e=Extracted(board)
    assert e.capture_rt==11
    assert e.delay<=(104 if width==8 else 140)
    pins,expected=proof.probes(board)
    assert len(pins)==2*(width+4)
    rng=Random(419)
    samples=wl.vectors(width)
    for drive,held in rng.sample(samples,18):
        states,signals=e.image(drive,held)
        assert states.keys()==board.blocks.keys()
        assert set(signals)=={p for p,b in board.blocks.items() if b.startswith("comparator")}
        levels=e.levels(drive,held)
        assert "".join(format(levels[p],"x") for p in pins)==expected(drive,held)
        assert all((levels[e.probes[j,"raw"]]==0 or levels[e.probes[j,"complement"]]==0)
                   for j in range(width//4))


@pytest.mark.parametrize("block",["iron_trapdoor","deepslate_brick_wall","observer",
                                    "waxed_copper_bulb"])
def test_lost_or_reversed_strobe_is_not_a_combinational_alias(block):
    board=deepcopy(Alu(8).build())
    q=next(p for p,s in board.blocks.items() if s.partition("[")[0]==block)
    board.blocks[q]="observer[facing=west]" if block=="observer" else "air"
    with pytest.raises(ValueError):
        Extracted(board)
