"""Independent finite oracles and certificate corruption for phase covers."""

from copy import deepcopy
from itertools import product

import pytest

from rededa.phase_check import check
from rededa.rtl import Graph


def machine():
    g = Graph()
    g.clock = "clk"
    g.inputs = {name: g.make("IN", name) for name in ("restart", "data")}
    g.state_bits = {name: g.make("IN", name) for name in ("q", "tie")}
    reset, data = g.inputs.values()
    q, tie = g.state_bits.values()
    g.next_bits = {"q": g.make("OR", reset, -q), "tie": -1}
    g.outputs = {
        "zero": g.make("AND", data, tie),
        "one": g.make("OR", data, -tie),
        "copy": g.make("OR", q, tie),
        "inverted": g.make("XOR", -q, tie),
        "reset_copy": g.make("OR", reset, tie),
        "free": g.make("OR", q, data),
    }
    g.outputs["free_copy"] = g.make("OR", g.outputs["free"], tie)
    g.outputs["copy2"] = g.make("OR", g.outputs["copy"], tie)
    c = {
        "format": "minechip/phase-cover-1",
        "reset": "restart",
        "phases": 3,
        "loop": 2,
        "state": {"q": ["5", "2"], "tie": ["7", "0"]},
        "constants": {str(tie): 0, str(abs(g.outputs["zero"])): 1, str(g.outputs["one"]): 1},
        "aliases": {
            str(g.outputs["copy"]): q,
            str(g.outputs["inverted"]): -q,
            str(g.outputs["reset_copy"]): reset,
            str(g.outputs["copy2"]): q,
        },
    }
    return g, c


def test_cover_with_internal_gates_and_signed_aliases_is_read_only():
    g, certificate = machine()
    old_graph, old_cover = deepcopy(vars(g)), deepcopy(certificate)
    assert check(g, certificate) is True
    assert vars(g) == old_graph and certificate == old_cover
    # Claims are optional. The checker still has to establish induction.
    assert check(g, {**certificate, "constants": {}, "aliases": {}}) is True


def test_unconstrained_data_is_still_free_during_reset():
    g, c = machine()
    reset, data = g.inputs.values()
    # Reset low holds the zero invariant. Only a high external data input
    # during a reset edge writes a one into the supposedly low register.
    g.next_bits["tie"] = g.make("AND", reset, data)
    with pytest.raises(ValueError, match="tie.*restart=1"):
        check(g, c)


def test_reset_from_every_phase_and_final_loop_destination():
    g, c = machine()
    with pytest.raises(ValueError, match="phase 2.*restart=0"):
        check(g, {**c, "loop": 1})
    # The ordinary three-phase sequence remains exactly correct. A reset
    # at phase 1 now falls into the wrong cube, even though phase 0 resets.
    g.next_bits["q"] = -g.state_bits["q"]
    with pytest.raises(ValueError, match="phase 1.*restart=1"):
        check(g, c)


def test_initial_state_inclusion_and_closed_supersets():
    g, c = machine()
    c.update(aliases={}, constants={})
    c["state"] = {"q": ["7", "7"], "tie": ["7", "7"]}
    assert check(g, c) is True
    # No transition goes to phase zero. This is an inductive set which
    # nevertheless excludes the actual power-on state.
    c["state"]["q"] = ["6", "7"]
    with pytest.raises(ValueError, match="initial"):
        check(g, c)


def test_upper_phase_bound_and_nonzero_padding_bits():
    g, c = machine()
    n = 4096
    c.update(phases=n, loop=2)
    c["state"] = {"q": ["5" * (n // 4), "a" * (n // 4)], "tie": ["f" * (n // 4), "0"]}
    assert check(g, c) is True
    with pytest.raises(ValueError, match="phase 4095"):
        check(g, {**c, "loop": 1})
    c["state"]["tie"][0] += "0"
    with pytest.raises(ValueError):
        check(g, c)


def test_uncertain_stable_or_equal_values_are_not_certified():
    g, c = machine()
    free = g.outputs["free"]
    copy = g.outputs["free_copy"]
    # Even genuine operand correlation is insufficient under this proof
    # contract. Agreement of two uncertain abstract intervals is not equality.
    with pytest.raises(ValueError, match="not proved"):
        check(g, {**c, "aliases": {str(copy): free}})
    with pytest.raises(ValueError, match="claimed constant"):
        check(g, {**c, "constants": {str(free): 1}})
    # The reset copy is exact in each slice but not constant across slices.
    with pytest.raises(ValueError, match="claimed constant"):
        check(g, {**c, "aliases": {}, "constants": {str(g.outputs["reset_copy"]): 0}})


def test_wrong_signed_relation_and_wrong_phase_constant():
    g, c = machine()
    q = g.state_bits["q"]
    c["aliases"][str(g.outputs["inverted"])] = q
    with pytest.raises(ValueError, match="not proved"):
        check(g, c)
    with pytest.raises(ValueError, match="claimed constant"):
        check(g, {**c, "aliases": {}, "constants": {str(q): 0}})


def test_a_relation_must_hold_in_both_reset_slices():
    g, c = machine()
    q = g.state_bits["q"]
    anti = g.make("XOR", q, g.inputs["restart"])
    c["aliases"][str(anti)] = q
    with pytest.raises(ValueError, match="not proved"):
        check(g, c)


def test_shared_d_equation_is_checked_for_every_bit_and_polarity():
    g, c = machine()
    # Share a signed driver between three D bits. A checker that remembers
    # only the last consumer of each gate would miss the second claim.
    g.state_bits["bad"] = g.make("IN", "bad")
    g.state_bits["last"] = g.make("IN", "last")
    g.next_bits["bad"] = -g.next_bits["q"]
    g.next_bits["last"] = g.next_bits["q"]
    c["state"]["bad"] = ["3", "4"]
    c["state"]["last"] = ["5", "2"]
    assert check(g, c) is True
    c["state"]["bad"] = ["7", "0"]
    with pytest.raises(ValueError, match="D of 'bad'"):
        check(g, c)


def test_reject_noncanonical_masks_even_if_the_decoded_bits_are_identical():
    g, c = machine()
    c.update(phases=4, state={"q": ["5", "a"], "tie": ["f", "0"]})
    assert check(g, c) is True
    c["state"]["q"] = ["5", "A"]
    with pytest.raises(ValueError, match="canonical"):
        check(g, c)


def test_forbid_external_replacements_even_when_each_slice_is_exact():
    g, c = machine()
    for node in g.inputs.values():
        with pytest.raises(ValueError, match="external"):
            check(g, {**c, "constants": {str(node): 0}})
        with pytest.raises(ValueError, match="external"):
            check(g, {**c, "aliases": {str(node): 2}})


def test_no_self_justifying_or_chained_replacements():
    g, c = machine()
    q = g.state_bits["q"]
    tie = g.state_bits["tie"]
    copy, copy2 = g.outputs["copy"], g.outputs["copy2"]
    cases = [
        {**c, "constants": {str(copy): 0}},
        {**c, "aliases": {str(copy): q, str(copy2): copy}},
        {**c, "aliases": {str(copy): q, str(copy2): -copy}},
        {**c, "aliases": {str(copy2): -tie}},
        {**c, "aliases": {str(copy2): copy2}},
        {**c, "aliases": {str(copy): copy2}},
    ]
    for bad in cases:
        with pytest.raises(ValueError):
            check(g, bad)


@pytest.mark.parametrize("fault", ["missing_d", "zero_d", "shared_q", "gate", "wire", "arity"])
def test_broken_source_bindings_cannot_pass_silently(fault):
    g, c = machine()
    if fault == "missing_d":
        del g.next_bits["q"]
    elif fault == "zero_d":
        g.next_bits["q"] = 0
    elif fault == "shared_q":
        g.state_bits["q"] = g.inputs["data"]
    elif fault == "gate":
        g.nodes[g.outputs["one"]] = "NOT", (g.state_bits["tie"],)
    elif fault == "wire":
        g.nodes[g.outputs["one"]] = "OR", (g.outputs["one"], g.inputs["data"])
    elif fault == "arity":
        g.nodes[g.outputs["one"]] = "XOR", (g.inputs["data"],)
    with pytest.raises(ValueError):
        check(g, c)


@pytest.mark.parametrize(
    "change",
    [
        {"new": 1},
        {"format": "minechip/phase-cover-2"},
        {"format": None},
        {"reset": False},
        {"reset": "missing"},
        {"reset": "q"},
        {"reset": ["restart"]},
        {"phases": True},
        {"phases": 1},
        {"phases": 4097},
        {"phases": 3.0},
        {"loop": True},
        {"loop": 0},
        {"loop": 3},
        {"loop": "2"},
        {"state": []},
        {"state": {}},
        {"state": {"other": ["7", "0"]}},
        {"constants": None},
        {"aliases": []},
    ],
)
def test_header_schema_is_exact(change):
    g, c = machine()
    with pytest.raises(ValueError):
        check(g, {**c, **change})


def test_missing_fields_are_not_defaulted():
    g, c = machine()
    for name in c:
        with pytest.raises(ValueError):
            check(g, {k: v for k, v in c.items() if k != name})


@pytest.mark.parametrize(
    "pair",
    [
        ("5", "2"),
        ["5"],
        ["5", "2", "0"],
        "52",
        [5, "2"],
        [False, "2"],
        ["", "2"],
        ["0x5", "2"],
        ["05", "2"],
        ["5", " 2"],
        ["5", "+2"],
        ["5", "-2"],
        ["5", "02"],
        ["5", "２"],
        ["5", "F"],
        ["5", "8"],
        ["5", "0"],
        ["4", "2"],
    ],
)
def test_state_mask_schema_is_exact(pair):
    g, c = machine()
    c["state"]["q"] = pair
    with pytest.raises(ValueError):
        check(g, c)


@pytest.mark.parametrize(
    "key", [0, True, 5, "", "0", "1", "-1", "-5", "05", "+5", "5 ", "５", "999999"]
)
def test_canonical_replacement_keys(key):
    g, c = machine()
    for kind in ("constants", "aliases"):
        with pytest.raises(ValueError):
            check(g, {**c, kind: {key: 0 if kind == "constants" else g.state_bits["q"]}})


@pytest.mark.parametrize("value", [True, False, None, 0.0, "0", [], {}, 2, -1])
def test_constant_types(value):
    g, c = machine()
    c["constants"][str(g.state_bits["tie"])] = value
    with pytest.raises(ValueError):
        check(g, c)


@pytest.mark.parametrize("value", [True, False, None, 0.0, "4", [], {}, 0, 1, -1, 9999])
def test_alias_types_and_bounds(value):
    g, c = machine()
    c["aliases"][str(g.outputs["copy"])] = value
    with pytest.raises(ValueError):
        check(g, c)


def test_exhaustive_small_cubes_against_concrete_edges():
    """These read-once D equations have no correlations lost by abstraction."""
    g = Graph()
    g.clock = "clk"
    g.inputs = {name: g.make("IN", name) for name in ("r", "x")}
    r, x = g.inputs.values()
    q = g.state_bits["q"] = g.make("IN", "q")
    functions = [
        (q, lambda q, r, x: q),
        (-q, lambda q, r, x: 1 - q),
        (-1, lambda q, r, x: 0),
        (1, lambda q, r, x: 1),
        (g.make("OR", -q, r), lambda q, r, x: (1 - q) | r),
        (g.make("XOR", -q, -x), lambda q, r, x: q ^ x),
        (-g.make("OR", -q, x, -r), lambda q, r, x: q & (1 - x) & r),
        (g.make("XOR", x, r), lambda q, r, x: x ^ r),
    ]
    domain = ((0,), (1,), (0, 1))
    accepted = rejected = 0
    for n in (2, 3, 4):
        for states in product(domain, repeat=n):
            if 0 not in states[0]:
                continue
            pair = [
                format(sum((b in values) << i for i, values in enumerate(states)), "x")
                for b in (0, 1)
            ]
            for loop in range(1, n):
                cert = dict(
                    format="minechip/phase-cover-1",
                    reset="r",
                    phases=n,
                    loop=loop,
                    state={"q": pair},
                    constants={},
                    aliases={},
                )
                for d, fn in functions:
                    g.next_bits = {"q": d}
                    expected = all(
                        fn(current, rst, bit)
                        in states[1 if rst else i + 1 if i + 1 < n else n - loop]
                        for i, allowed in enumerate(states)
                        for current, rst, bit in product(allowed, (0, 1), (0, 1))
                    )
                    if expected:
                        assert check(g, cert) is True
                        accepted += 1
                    else:
                        with pytest.raises(ValueError):
                            check(g, cert)
                        rejected += 1
    assert accepted > 100 and rejected > 100
