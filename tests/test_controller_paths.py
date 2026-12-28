"""Independent tests for clock-first tuning, legal cuts and wall receivers."""
from __future__ import annotations

import itertools
import json
from pathlib import Path
import random
import shutil

import pytest

from rededa import assembly, arrayinfer, feedback, formal, lvs, macrogen, macrocheck, photo, weave, wordcells

ROOT = Path(__file__).resolve().parents[1]
PDK = weave.load_process(weave.PDK)


def _backward(order, hard, terms):
    """Brute-force definition, independent of the bitset DP and grouping."""
    pos={v:i for i,v in enumerate(order)}
    n=len(order)
    for i,rule in enumerate(hard):
        if any(((rule>>j)&1) and pos[j]>=pos[i] for j in range(n)):
            return None
    return sum(any(pos[j]>=pos[i] for j in range(n) if (suppliers>>j)&1
                   for i in range(n) if (sinks>>i)&1) for suppliers,sinks in terms)


@pytest.mark.parametrize("n",range(1,7))
def test_distinct_sampler_cost_is_optimal_for_small_banks(n):
    rng=random.Random(44+n)
    # Includes repeated signals, fan-out and overlapping multi-source cones.
    for _ in range(10):
        hard=[rng.randrange(1<<i) for i in range(n)]
        nets=[(rng.randrange(1,1<<n),rng.randrange(1,1<<n)) for _ in range(9)]
        target=min((cost,order) for order in itertools.permutations(range(n))
                   if (cost:=_backward(order,hard,nets)) is not None)
        result=feedback._order(hard,nets)
        assert (_backward(result,hard,nets),result)==target


def test_bounded_large_arrays_honor_every_read_dependency():
    hard=[0 if i==0 else 1<<(i-1) for i in range(63)]
    assert feedback._order(hard,[(1<<62,1)])==tuple(range(63))
    hard[0]=1<<62
    with pytest.raises(ValueError,match="address feedback"):feedback._order(hard,[])
    with pytest.raises(ValueError,match="address feedback"):feedback._order([2,1],[])


def _load(name):
    src=ROOT/"examples/macros/rtl"/f"{name}.sv"
    d=arrayinfer.split(src,name,allow_two_reads=True,allow_dual=True,allow_feedback=True)
    masters={i.path:macrogen.make(macrogen.Spec(i.kind,i.depth,i.width)) for i in d.instances}
    return src,d,masters


@pytest.fixture(scope="module")
def wall():
    _,d,masters=_load("regfile")
    return assembly.build(d,masters,PDK,mode="select-parity",base=74,half=210,return_path="wall")


def test_independent_wall_and_observer_cuts(wall,tmp_path):
    a,g=wall
    src,d,masters=_load("regfile")
    b,h=assembly.build(d,masters,PDK,mode="select-parity",base=74,half=230)
    assert len(a.events)==len(b.events)==12
    assert g.stats["materials"]["observer"]==12
    assert h.stats["materials"]["observer"]>50*12
    assert g.stats["delay_rt"]<h.stats["delay_rt"]
    assert not any("redstone_wire" in k for k in a.blocks.values())
    assert set(g.graph["state"])==set(h.graph["state"])==set(d.state_bits)
    for chip,graph in (wall,(b,h)):
        deps,sources=wordcells.clock_branches(vars(chip),chip.blocks)
        assert len(sources)==2 and len({v["open_rt"] for v in sources})==1
        assert graph.stats["cts"]["min_interbank_hold_rt"]>=3
        assert all(x["position"] in deps for x in sources)
        if shutil.which("yosys"):
            proof=formal.prove([src],d.top,graph.graph,tmp_path/chip.return_path)
            assert proof["status"]=="PROVED" and proof["checked_bits"]==52
    rng=random.Random(2604)
    for _ in range(16):
        state={q:rng.randrange(2) for q in d.state_bits}
        for reset in (0,1):
            assert g.values({"reset":reset},state)==h.values({"reset":reset},state)


@pytest.mark.parametrize("edit",["door","shaft","west","east","attachment","cover","neighbor","observer","receiver","sink"])
def test_physical_receiver_is_not_accepted_from_labels(wall,edit):
    chip,_=wall
    blocks=chip.blocks.copy()
    event=chip.events[2]
    x,y,z=event["receiver"]
    last=event["source"][1]
    if edit=="door":blocks[event["source"]]="iron_trapdoor[half=bottom,facing=south]"
    if edit=="shaft":del blocks[x,y+5,z]
    if edit=="west":del blocks[x-1,y+4,z]
    if edit=="east":del blocks[x+1,last,z]
    if edit=="attachment":blocks[x,y+3,z]="deepslate_brick_wall[east=low,up=false]"
    if edit=="cover":blocks[x,last+1,z]="glass"
    if edit=="neighbor":blocks[x,y+5,z+1]="yellow_concrete"
    if edit=="observer":blocks[x,y+1,z]="observer[facing=down]"
    if edit=="receiver":blocks[event["receiver"]]="white_concrete"
    if edit=="sink":del blocks[x,y,z-2]
    with pytest.raises(lvs.RuleError):lvs.extract(vars(chip),blocks)


def test_sampled_data_wall_has_correct_margins():
    _,d,masters=_load("sweep")
    p,g=assembly.build(d,masters,PDK,mode="cut3",half=400,return_path="wall")
    cts=g.stats["cts"]
    assert cts["min_commit_setup_rt"]>=6 and cts["commit_skew_rt"]==0
    assert cts["min_interbank_hold_rt"]>=3 and len(p.captures)==4
    assert {k["state"] for k in p.events if k["kind"]=="wall"}>=p.captures.keys()
    assert set(p.captures).isdisjoint(g.graph["state"])


def test_fresh_probe_of_accepted_wall_world_when_available():
    from rededa import anvil
    z=ROOT/"build/v2/behavioral_cpu"
    c=z/"closure.json"
    if not c.exists() or json.loads(c.read_text(encoding="utf8"))["status"]!="CLOSED":
        pytest.skip("no released behavioral CPU")
    layout=json.loads((z/"layout.json").read_text(encoding="utf8"))
    assert all(e["kind"]=="wall" for e in layout["events"])
    assert macrocheck.verify(z,layout)["storage_bits"]==128
    assert anvil.audit(z/"behavioral_cpu.zip",layout)["status"]=="PASS"


def test_photo_replay_obeys_vector_boundaries():
    program="wait 8\nin 0 0 1\nout 1 0 1\ntest 0 1\ntest 1 0\n"
    for n in (0,3,-1):
        with pytest.raises(ValueError):photo.prefix(program,n)
    program1,expected=photo.prefix(program,1)
    assert program1.endswith("test 0 1\n") and expected==["test","0","1"]
    assert photo.prefix(program,2)[0]==program
    with pytest.raises(ValueError):photo.prefix(program+"clock 0 0 0\n",1)
