"""True single-copy topology and port-count controls for the isolated register file."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import replace

import pytest

from rededa import redproof
from tools.hybrid4 import byte_rf_ports as ports, byte_rf_lvs as lvs, byte_rf_tiles as tiles
from tools.hybrid4 import byte_rf_dual as dual, byte_rf_proof as proof, byte_rf_gt as gt
from tools.hybrid4 import banked_voltage_clock as clock, domain_search_graph as graph


def _family(reads, *, escape=False):
    # Anonymous gates. Three physically present rows, with a zero default
    # for the absent code. There is no string name or mapping hint.
    cells = {}
    next_id = 2

    def ids(n):
        nonlocal next_id
        out = tuple(range(next_id, next_id + n))
        next_id += n
        return out

    def add(kind, *args):
        (key,) = ids(1)
        cells[key] = (kind, args)
        return key

    def selectors(pins):
        return tuple(
            add("AND", *(pin if code >> i & 1 else -pin for i, pin in enumerate(pins)))
            for code in (1, 2, 3)
        )

    data = ids(4)
    wa = ids(2)
    ra = [ids(2) for _ in range(reads)]
    q = ids(12)
    write = selectors(wa)
    nxt = {p: add("MUX", p, data[i % 4], write[i // 4]) for i, p in enumerate(q)}
    out = []
    for pins in ra:
        selected = selectors(pins)
        for j in range(4):
            last = -1
            for r in range(3):
                last = add("MUX", last, q[4 * r + j], selected[r])
            out.append(last)
    if escape:
        out.append(q[0])
    users = defaultdict(list)
    for p, (_, args) in cells.items():
        for k, v in enumerate(args):
            users[abs(v)].append(("gate", p, k))
    for p, d in nxt.items():
        users[abs(d)].append(("D", p, 0))
    for j, o in enumerate(out):
        users[abs(o)].append(("out", j, 0))
    return graph.ReferenceGraph(
        cells,
        (*data, *wa, *(v for row in ra for v in row)),
        q,
        nxt,
        tuple(out),
        dict.fromkeys(q, 0),
        frozenset(),
        {p: tuple(values) for p, values in users.items()},
    )


def test_topological_count_is_neither_doubled_nor_shared():
    for n in (1, 2):
        profile = ports.classify(_family(n))["candidates"]
        assert len(profile) == 1
        row = profile[0]
        assert row["eligible"] and row["independent_read_ports"] == n
        assert row["logical_state_bits"] == 12 and row["retained_sites"] == 3
        assert row["decision"] == ("mirror_1r1w" if n == 1 else "concurrent_2r1w")
    g = _family(1, escape=True)
    blocked = ports.classify(g)["candidates"][0]
    assert not blocked["eligible"] and blocked["unclassified"]
    g = _family(1)
    q = g.state[0]
    changed = replace(g, initial={**g.initial, q: 1})
    assert not ports.classify(changed)["candidates"][0]["eligible"]


def test_planar_obstruction_is_conditional_on_real_independent_reads():
    codes = tuple(range(1, 32))
    one = ports.Specification(32, 5, codes, (5,), (codes,))
    two = ports.Specification(32, 5, codes, (5, 5), (codes, codes))
    assert one.rings == two.rings == 248 and one.state_bits == two.state_bits == 992
    assert not ports.planar_bound(one)["applies"]
    assert ports.planar_bound(one)["if_only_data_tree_separated"]["minimum_four_bit_dacs"] == 8
    assert ports.planar_bound(two)["if_only_data_tree_separated"]["minimum_four_bit_dacs"] == 128
    with pytest.raises(ValueError):
        tiles.build(two)
    with pytest.raises(ValueError):
        ports.Specification(32, 5, codes, (5,), (codes[:-1],))


@pytest.fixture(scope="module", params=(6, 8))
def short(request):
    s = ports.Specification(4, 2, (3, 1, 2), (2,), ((1, 3, 0),))
    raw = tiles.build(s, pitch=request.param)
    return s, raw, lvs.Bank(raw)


def test_arbitrary_permutation_and_real_missing_word(short):
    s, raw, e = short
    assert len(e.cells) == len(set(e.sample.values())) == 3
    assert tiles.footprint(raw)["dacs"] == tiles.footprint(raw)["adcs"] == 1
    assert e.control()["read"]["patterns"] == 4
    assert e.conversion()["levels_per_contact"] == 16
    for a in range(4):
        for b in range(4):
            for we in (0, 1):
                e.levels((a * 5 + b) & 15, a, b, we, 1, (1, 7, 12))
    clocked = tiles.attach(raw)
    assert tiles.footprint(clocked)["blocks"] > len(raw.blocks)
    assert clock.sweep(clocked, clock.validate(clocked, [e]))["width_rt"] == 4
    assert len(proof.read_merges(e)) == s.depth - 1
    bad = deepcopy(raw)
    bad.blocks[e.sample[0, 0]] = "repeater[delay=1,facing=west]"
    with pytest.raises(ValueError):
        lvs.Bank(bad)


def test_free_q_proof_and_two_actual_gt_orders(short, tmp_path):
    s, raw, e = short
    result = proof.certify(e, tmp_path / "proof")
    assert result == proof.certify(e, tmp_path / "proof", replay=True)
    assert result["state_bits"] == s.state_bits and result["ring_count"] == s.rings
    b = tiles.attach(raw)
    for k in (0, 1):
        path = tmp_path / f"trace-{k}.bin.gz"
        report = gt.sweep(e, b, path, reverse=bool(k), replay=False)
        assert report["status"] == "SCREENED", report["first"]
        assert report == gt.sweep(e, b, path, reverse=bool(k), replay=True)


def test_simultaneous_reads_are_not_replaced_by_write_data(tmp_path):
    b = dual.build()
    e = dual.Cell(b)
    for previous, din in ((1, 8), (14, 1), (3, 9)):
        for we, sel, left, right in (
            (0, 1, 0, 0),
            (1, 0, 0, 0),
            (1, 1, 0, 1),
            (1, 1, 1, 0),
            (1, 1, 0, 0),
        ):
            values = e.levels(din, previous, sel, we, 1, left, right)
            want = din if sel and we else previous
            assert tuple(values[p] for p in b.outputs) == (
                0 if left else want,
                0 if right else want,
            )
    ref, physical, n = dual.miter(e)
    status = redproof.prove(ref, physical, tmp_path, timeout_ms=20_000, lemmas=True)
    assert status["status"] == "PROVED"
    assert redproof.replay(ref, physical, tmp_path)["checked_bits"] == n
    assert len(physical["state"]) == 4
    bad = deepcopy(b)
    bad.inputs[-1] = bad.inputs[-2]
    with pytest.raises(ValueError):
        dual.Cell(bad)


def test_crossed_independent_reads_must_have_a_replayable_counterexample(tmp_path):
    from tools.hybrid4 import byte_rf_negative

    folder = tmp_path / "grant-fault"
    result = byte_rf_negative._grant_swap(folder, False)
    assert result["status"] == "REJECT"
    assert result["native_result"] == "COUNTEREXAMPLE"
    assert byte_rf_negative._grant_swap(folder, True) == result
    evidence = folder / "redproof.trace"
    evidence.write_bytes(evidence.read_bytes() + b"x")
    with pytest.raises(ValueError):
        byte_rf_negative._grant_swap(folder, True)


def test_mask_hold_and_timing_budget_are_physical(short):
    from tools.hybrid4 import byte_rf_quote

    _, raw, e = short
    rows = byte_rf_quote.launch_limits(e)
    assert rows["gate_insertion_rt"] == e.metrics["aperture_rt"][0] + 3
    assert rows["clock_to_read_rt"] == e.metrics["clock_to_read_rt"] + 3
    assert len(rows["requirements"]) == len(e.data) + len(e.wa) + 1
    assert len(tiles.attach(raw).inputs) == len(e.inputs)
    assert rows["ready_before_clk_rt"] + rows["gate_insertion_rt"] == rows["setup_before_open_rt"]


def test_quote_refuses_to_match_different_address_encodings():
    from tools.hybrid4 import byte_rf_quote

    bad = ports.Specification(32, 2, (1, 2, 3), (2,), ((2, 3, 1),))
    with pytest.raises(ValueError, match="unmatched"):
        byte_rf_quote.prepare_control(bad)
    two = ports.Specification(32, 2, (1, 2, 3), (2, 2), ((1, 2, 3), (1, 2, 3)))
    with pytest.raises(ValueError, match="unmatched"):
        byte_rf_quote.prepare_control(two)
