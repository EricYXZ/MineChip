"""Compute-side factoring keeps the ROM and memory read buses unrestricted."""

from copy import deepcopy

import pytest

from rededa import fabric, redproof, rtl
from rededa.frontend.logic import Logic
from rededa.synth import cluster_logic, compact_logic


def _bus(invert=False):
    g = rtl.Graph()
    g.clock = "clk"
    g.inputs = {f"s[{i}]": g.make("IN", f"s[{i}]") for i in range(4)}
    g.state_bits = {f"q[{i}]": g.make("IN", f"q[{i}]") for i in range(8)}
    g.initial_state = {"q[1]": 1}
    g.outputs = dict(g.state_bits)
    logic = Logic(g, "auto")
    a, b, c, d = g.inputs.values()
    q = list(g.state_bits.values())
    for i, name in enumerate(g.state_bits):
        # The held bit occurs in three priority arms. Both the repeated
        # selector and its complement are legal in arbitrary combinations.
        value = logic.mux(a, q[(i + 1) % 8], q[i])
        value = logic.mux(b, -q[(i - 1) % 8], value)
        value = logic.mux(-a, q[i], value)
        value = logic.mux(c, q[(i + 2) % 8], value)
        value = logic.mux(d, q[i], value)
        g.next_bits[name] = -value if invert else value
        g.net_names[f"core.data[{i}]"] = value
    return g


def _all_assignments(g, c, fanin):
    leaves = [*g.inputs.values(), *g.state_bits.values()]
    mask = (1 << (1 << len(leaves))) - 1
    variables = {key: mask // ((1 << (1 << j)) + 1) for j, key in enumerate(leaves)}
    original = {1: mask, **variables}

    def read(x):
        return original[abs(x)] ^ (mask if x < 0 else 0)

    for n, (op, args) in g.nodes.items():
        if op == "XOR":
            original[n] = read(args[0]) ^ read(args[1])
        if op == "OR":
            original[n] = 0
            for pin in args:
                original[n] |= read(pin)
    assert c.clock == g.clock and c.inputs == g.inputs and c.state == g.state_bits
    assert c.initial_state == g.initial_state
    assert len(set(c.next.values())) == len(c.next) and set(c.next.values()).isdisjoint(
        c.outputs.values()
    )
    mapped = {**variables, **{k: mask if v else 0 for k, v in c.ties.items()}}
    for n, gate in c.gates.items():
        assert n not in mapped and 1 <= len(gate.args) <= fanin
        value = mask
        for pin in gate.args:
            value &= mapped[pin]
        mapped[n] = value ^ (mask if gate.inv else 0)
    for expected, actual in ((g.outputs, c.outputs), (g.next_bits, c.next)):
        assert list(actual) == list(expected)
        for key, lit in expected.items():
            assert read(lit) == mapped[actual[key]]
    for n, pins in c.boundary_nodes.items():
        assert pins and all(mapped[p] in (read(n), read(-n)) for p in pins)


@pytest.mark.parametrize("fanin", [2, 4, 6, 8])
@pytest.mark.parametrize("invert", [False, True])
def test_priority_muxes_and_repeated_holds_on_every_vector(fanin, invert):
    g = _bus(invert)
    prior = deepcopy(vars(g))
    c = cluster_logic.cover(g, fanin)
    _all_assignments(g, c, fanin)
    assert c.as_dict() == cluster_logic.cover(g, fanin).as_dict()
    assert vars(g) == prior


def test_redproof_replay_and_reject_a_corrupted_data_arm(tmp_path, monkeypatch):
    g = _bus(invert=True)
    c = cluster_logic.cover(g)
    trial = cluster_logic.certify(g, c, tmp_path)
    assert trial["checked_bits"] == 16 and trial["state_bits"] == 8
    with monkeypatch.context() as local:
        local.setattr(redproof, "prove", lambda *a, **kw: pytest.fail("unexpected new proof"))
        assert cluster_logic.certify(g, c, tmp_path, replay=True) == trial
    n = c.next["q[3]"]
    gate = c.gates[n]
    c.gates[n] = fabric.Gate(gate.args, not gate.inv)
    with pytest.raises(ValueError):
        cluster_logic.certify(g, c, tmp_path, replay=True)
    with pytest.raises(ValueError, match="COUNTEREXAMPLE"):
        cluster_logic.certify(g, c, tmp_path / "fault")


def test_data_dependent_guards_cannot_be_assumed_independent_or_one_hot(tmp_path):
    g = _bus()
    q, r, *_ = g.state_bits.values()
    selector = g.make("XOR", q, r)
    for name, value in tuple(g.next_bits.items()):
        g.next_bits[name] = Logic(g, "prefix").mux(selector, g.state_bits[name], -value)
    g.outputs.update(off=-1, on=1)
    c = cluster_logic.cover(g)
    _all_assignments(g, c, 6)
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == 18


def _arithmetic():
    g = rtl.Graph()
    g.clock = "clk"
    g.inputs = {f"left[{i}]": g.make("IN", f"left[{i}]") for i in range(8)}
    a = tuple(g.inputs.values())
    s = g.inputs["phase"] = g.make("IN", "phase")
    g.state_bits = {f"acc[{i}]": g.make("IN", f"acc[{i}]") for i in range(8)}
    g.initial_state = {"acc[2]": 1}
    b = tuple(g.state_bits.values())
    logic = Logic(g, "auto")
    plus, minus = logic.add(a, b), logic.add(a, b, sub=True)
    selected = logic.choose(-s, minus, plus)
    g.outputs = {f"result[{i}]": v for i, v in enumerate(selected)}
    g.next_bits = {k: -v for k, v in zip(g.state_bits, selected, strict=True)}
    return g, plus


def test_single_prefix_matches_all_conditional_carry_and_borrow_patterns(tmp_path):
    g, _ = _arithmetic()
    original = deepcopy(vars(g))
    ordinary = cluster_logic.cover(g)
    c = cluster_logic.cover(g, share_arithmetic=True)
    assert ordinary.shared_add_sub_words == 0 and c.shared_add_sub_words == 1
    assert len(c.gates) < len(ordinary.gates)
    _all_assignments(g, c, 6)
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == 16
    assert vars(g) == original


@pytest.mark.parametrize("extra_use", [True, False])
def test_pair_needs_a_full_structural_match_and_private_sum_bits(extra_use):
    g, plus = _arithmetic()
    if extra_use:
        g.outputs["unconditional"] = plus[5]
    else:
        g.outputs["result[7]"] = plus[7]
    c = cluster_logic.cover(g, share_arithmetic=True)
    assert c.shared_add_sub_words == 0
    _all_assignments(g, c, 6)


def _operands():
    g = rtl.Graph()
    g.clock = "clock"
    g.inputs = {f"x[{i}]": g.make("IN", f"x[{i}]") for i in range(8)}
    x = tuple(g.inputs.values())
    s = g.inputs["sel"] = g.make("IN", "sel")
    g.state_bits = {f"q[{i}]": g.make("IN", f"q[{i}]") for i in range(8)}
    g.initial_state = {"q[1]": 1}
    g.next_bits = g.state_bits.copy()
    return g, Logic(g, "prefix"), x, tuple(g.state_bits.values()), s


@pytest.mark.parametrize("observation", ["exclusive", "overlap", "bypass"])
def test_addition_sharing_requires_guards_across_every_use(observation, tmp_path):
    g, logic, x, y, s = _operands()
    z = x[::-1]
    g.net_names.update({f"third[{i}]": v for i, v in enumerate(z)})
    first, second = logic.add(x, y), logic.add(y, z)
    left = g.make("AND", s, x[0])
    right = g.make("OR" if observation == "overlap" else "AND", -s, x[2])
    for i, (a, b) in enumerate(zip(first, second, strict=True)):
        g.outputs[f"a[{i}]"] = g.make("AND", left, a)
        g.outputs[f"b[{i}]"] = g.make("AND", right, b)
    if observation == "bypass":
        g.outputs["observe"] = first[5]
    original = deepcopy(vars(g))
    c = cluster_logic.cover(g, share_addends=True)
    assert c.shared_addend_pairs == int(observation == "exclusive")
    if c.shared_addend_pairs:
        assert c.boundary_nodes.keys().isdisjoint(first + second)
    _all_assignments(g, c, 6)
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == len(g.outputs) + 8
    assert vars(g) == original


@pytest.mark.parametrize("modified", [True, False])
def test_selection_between_offset_and_variable_stride_checks_every_bit(modified):
    g, logic, x, y, s = _operands()
    stride = (-1, -1, -x[1], x[1], -1, -1, -1, 1 if modified else -1)
    chosen = logic.choose(-s, logic.add(x, y), logic.add(x, stride))
    g.outputs = {f"z[{i}]": v for i, v in enumerate(chosen)}
    c = cluster_logic.cover(g, share_addends=True)
    assert c.shared_addend_pairs == int(not modified)
    _all_assignments(g, c, 6)


@pytest.mark.parametrize("overlap", [False, True])
def test_grouped_bypass_of_three_sums_needs_two_independent_guard_proofs(overlap, tmp_path):
    g, logic, x, y, s = _operands()
    z = x[::-1]
    base = tuple(g.make("OR", x[i], y[(i + 1) % 8]) for i in range(8))
    offset = y[2:] + y[:2]
    for name, word in (("third", z), ("base", base), ("offset", offset)):
        g.net_names.update({f"{name}[{i}]": v for i, v in enumerate(word)})
    stride = (-1, x[6], -x[6], -1, -1, -1, -1, -1)
    step = logic.choose(x[3], logic.add(base, offset), logic.add(base, stride))
    first, second = logic.add(x, y), logic.add(y, z)
    select = x[2]
    final = g.make("OR", select, x[0]) if overlap else select
    for i in range(8):
        g.outputs[f"one[{i}]"] = g.make("AND", -select, s, first[i])
        g.outputs[f"two[{i}]"] = g.make("AND", -select, -s, second[i])
        g.outputs[f"three[{i}]"] = g.make("AND", final, step[i])
    c = cluster_logic.cover(g, share_groups=True)
    assert c.shared_addend_pairs == (2 if overlap else 3)
    _all_assignments(g, c, 6)
    assert cluster_logic.certify(g, c, tmp_path)["checked_bits"] == 32


@pytest.mark.parametrize("fanin", [2, 4, 6, 8])
def test_local_phase_sharing_preserves_deep_reconvergent_sums(fanin):
    g = _bus()
    old = list(g.next_bits.values())
    q = list(g.state_bits.values())
    v = old[0]
    for i in range(36):
        a = g.make("AND", v, old[(i + 1) % 8], -q[(i + 2) % 8])
        b = g.make("AND", a, q[i % 8])
        v = g.make("OR", b, old[(i + 4) % 8])
        if i % 4 == 0:
            g.outputs[f"other[{i}]"] = -a
    g.outputs["deep"] = v
    c = cluster_logic.cover(g, fanin, share_arithmetic=True, share_groups=True)
    _all_assignments(g, c, fanin)


def test_pico_compute_cut_reduces_collectors_contacts_and_padded_tracks():
    from examples.picorv32 import firmware, simulate
    from rededa.pnr import clustered, near_rom, negotiated
    from rededa.synth import storage_cut

    g = near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP)
    part = storage_cut.split(g)
    main = part.main
    assert len(main.inputs) >= 104 and len(main.outputs) == 24

    def measure(mapper, **options):
        c = mapper(main, 6, **options)
        assert c.inputs == main.inputs and c.state == main.state_bits
        assert list(c.outputs) == list(main.outputs) and list(c.next) == list(main.next_bits)
        if options:
            assert c.shared_add_sub_words == 1
        if options.get("share_addends"):
            assert c.shared_addend_pairs == (3 if options.get("share_groups") else 2)
        gate_count = len(c.gates)
        contacts = sum(len(gate.args) for gate in c.gates.values())
        plan = clustered.schedule(c)
        padded = negotiated.prepare_plan(plan, 1, "4x6")
        rows = list(map(len, padded.rows))
        return gate_count, contacts, sum(rows), max(rows)

    baseline = measure(compact_logic.cover)
    candidate = measure(cluster_logic.cover)
    assert all(a * 10 <= b * 9 for a, b in zip(candidate[:3], baseline[:3], strict=True))
    assert candidate[3] <= baseline[3]
    shared = measure(cluster_logic.cover, share_arithmetic=True)
    assert all(a <= b for a, b in zip(shared, candidate, strict=True))
    paired = measure(cluster_logic.cover, share_arithmetic=True, share_addends=True)
    assert all(a < b for a, b in zip(paired, shared, strict=True))
    grouped = measure(
        cluster_logic.cover, share_arithmetic=True, share_addends=True, share_groups=True
    )
    assert all(a < b for a, b in zip(grouped, paired, strict=True))
