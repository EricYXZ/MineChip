"""Small anonymous arithmetic graphs with real M1 contact extraction."""

from __future__ import annotations

import pytest

from rededa.verify.gold import Reference
from tools.hybrid4 import arithmetic_boundary as trial, arithmetic_boundary_cell as cell
from tools.hybrid4 import arithmetic_boundary_proof as proof, arithmetic_boundary_topology as topo
from tools.hybrid4 import domain_search_graph as graph
from tools.hybrid4.alu import Alu
from tools.hybrid4.extract import Extracted


def _fixture(width, *, style="direct", mismatch=False, divided=False):
    # Neither the names nor original numbers have significance for recognition.
    raw = iter(range(802, 100000, 13))
    gates = []

    def gate(kind, *pins):
        p = next(raw)
        gates.append((p, kind, pins))
        return p

    a = tuple(next(raw) for _ in range(width))
    b = tuple(next(raw) for _ in range(width))
    selector, q = next(raw), next(raw)
    inputs = {f"pin_{j}": v for j, v in enumerate((*a, *b, selector))}

    def chain(subtract):
        carry = "1" if subtract else "0"
        bits, propagate = [], []
        for i in range(width):
            y = b[i ^ int(subtract and mismatch)]
            if subtract:
                y = gate("NOT", y)
            p = gate("XOR", a[i], y)
            propagate.append(p)
            z = gate("XOR", p, carry) if i else gate("NOT", p) if subtract else p
            bits.append(z)
            carry = gate("MUX", a[i], carry, p)
        return bits, propagate, carry

    pos, shared, _ = chain(False)
    neg, _, borrow = chain(True)
    result = []
    for i, (p, m) in enumerate(zip(pos, neg, strict=True)):
        s = q if divided and i == 2 else selector
        if style == "direct":
            chosen = gate("MUX", p, m, s)
        elif style == "reverse":
            chosen = gate("MUX", m, p, gate("NOT", s))
        else:
            chosen = gate("OR", gate("AND", p, gate("NOT", s)), gate("AND", m, s))
        result.append(chosen)
    compare = shared[0]
    for v in shared[1:]:
        compare = gate("OR", compare, v)
    outputs = {f"read_{j}": gate("BUF", v) for j, v in enumerate(result)}
    outputs["other"] = gate("AND", compare, gate("NOT", borrow))
    outputs["independent"] = gate("XOR", q, "z")
    return Reference(inputs=inputs, state={"old": q}, next_state={"old": gate("XOR", result[0], "x")},
                     outputs=outputs, clock="sample", gates=gates, source_digest="", tool="synthetic",
                     alias_matches={})


def _cut(width, **kwargs):
    source = _fixture(width, **kwargs)
    ref = graph.renumber(source)
    g = graph.anonymous(ref)
    choices, _ = topo.discover(g, width)
    cut, = choices
    return source, ref, g, cut


@pytest.mark.parametrize("style", ["direct", "reverse", "factored"])
def test_signed_incidence_recovery_has_no_name_or_number_dependency(style):
    source, ref, g, cut = _cut(8, style=style)
    assert cut.a == g.inputs[:8] and cut.b == g.inputs[8:16]
    assert cut.select == g.inputs[-1] and len(cut.roots) == 8
    assert set(cut.addition.propagated) <= set(cut.retained)
    assert cut.subtraction.carries[-1] in cut.retained
    assert not set(cut.retained) & set(cut.replaced)
    assert {abs(topo.external_pin(g, e)) for e in cut.external} <= set(cut.retained)
    info, other = topo.permute(source, cut.width)
    assert info["graph_sha256"] == g.digest() and other == ref and len(g.unknown) == 2
    if style == "direct":
        assert trial._crosscheck(g, cut)["shared_selector_match"]


@pytest.mark.parametrize("options,reason", [
    ({"mismatch": True}, "different_operands"),
    ({"divided": True}, "no_common_mutually_exclusive_selector"),
])
def test_unrelated_operands_and_partial_selection_do_not_create_a_macro(options, reason):
    g = graph.anonymous(graph.renumber(_fixture(8, **options)))
    cuts, diagnostic = topo.discover(g, 8)
    assert not cuts and diagnostic["rejected"][reason] > 0


def test_width_must_bind_the_actual_receiver():
    _, ref, g, cut = _cut(8)
    choices, report = topo.discover(g, 4)
    assert not choices and report["rejected"]["other_add_width"]
    with pytest.raises(ValueError, match="incomplete physical limb"):
        topo.discover(g, 7)
    with pytest.raises(ValueError, match="width mismatch"):
        proof.Composition(ref, g, cut, type("Small", (), {"width": 4})())


def test_real_legs_and_receivers_are_bound_across_limb_boundaries():
    _, ref, g, cut = _cut(8)
    e = Extracted(Alu(8).build())
    c = proof.Composition(ref, g, cut, e)
    pins = cell.pins(e, cut)
    assert len(pins["masks"]) == 4 and len(pins["carry"]) == 2
    assert [p["root"] for p in pins["outputs"]] == [*cut.roots, None, None, None, None]
    assert [p["literal"] for p in pins["inputs"]][-3:] == [cut.select, -1, None]
    assert len(c.signature()["splices"]) == 8
    assert len(c.cpu) == len(g.inputs) + len(g.state) + len(g.unknown)
    swap = e.probes[0, "raw"]
    kind, parents, n, delay = e.eq[swap]
    e.eq[swap] = (kind, tuple(reversed(parents)), n, delay)
    with pytest.raises(ValueError, match="mask control"):
        cell.contacts(e)


def test_whole_open_miter_rejects_a_physical_mask_defect_only_at_the_unmasked_contact(tmp_path):
    _, ref, g, cut = _cut(4)
    c = proof.Composition(ref, g, cut, Extracted(Alu(4).build()))
    reports = proof.prove(c, tmp_path, direct=True)
    assert reports == proof.prove(c, tmp_path, direct=True, replay=True)
    for key in ("original", "physical", "shell", "direct", "omitted-input"):
        assert reports[key]["status"] == "PROVED"
    assert reports["original"]["checked"] == reports["shell"]["checked"] == len(c.outer)
    assert reports["physical"]["checked"] == reports["omitted-input"]["checked"] + 1
    assert reports["direct"]["checked"] == len(c.joined["outputs"])
    assert reports["direct"]["free"] == len(g.inputs) + len(g.unknown) + len(g.state) + 9
    for arm in cell.ARMS:
        assert reports["masked-" + arm]["mismatches"] == ["m_mask0_" + arm + "_main0"]
    assert "join0" in reports["inverted-splice"]["mismatches"]
    assert "load0" in reports["retained-branch"]["mismatches"]
    # A real donor permutation must not disappear on the free cut.
    x, y = map(abs, cut.roots[:2])
    table = c.joined["nodes"]
    table[x], table[y] = table[y], table[x]
    bad = proof._obligation(tmp_path / "swap", c.cpu_oracle(split=True), c.shell(), replay=False,
                            timeout_ms=30_000, mismatch="join0")
    assert "join1" in bad["mismatches"]
    table[x], table[y] = table[y], table[x]
    path = tmp_path / "masked-raw" / "counterexample.json"
    path.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError):
        proof.prove(c, tmp_path, direct=True, replay=True)
