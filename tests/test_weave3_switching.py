"""Structural activity estimates must not depend on signal spelling or a trace."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa.pnr import switching
from rededa.synth import storage_cut
from rededa.synth.fabric import Circuit, Gate


def _sequential(names):
    a, hold, enable, output = names
    c = Circuit({}, {a: 2, hold: 4}, "clk", ties={0: 0, 1: 1})
    c.gates = {3: Gate((2,), True), 5: Gate((4,), True), 6: Gate((2, 3)),
               7: Gate((8, 9)), 10: Gate((8,), True)}
    c.next = {a: 3, hold: 5}
    c.write_enable = {a: 1, hold: 0}
    c.outputs = {output: 7}
    c.program = {"address": [a], "data": {enable: 8, output: 9}, "words": [2, 3]}
    return c


def test_sequential_estimate_uses_current_state_mask_and_registered_table():
    circuit = _sequential(("word", "gate", "tap", "bit"))
    previous = deepcopy(vars(circuit))
    score = switching.estimate(circuit, cycles=13)
    assert score == {0: 0, 1: 0, 2: 1, 4: 0, 8: 1, 9: 0, 3: 1, 5: 0, 6: 0, 7: 1, 10: 1}
    assert vars(circuit) == previous
    circuit.program["words"] = [3, 3]
    assert switching.estimate(circuit)[7] == 0


def test_name_changes_do_not_select_a_switching_model():
    a = _sequential(("port[0]", "q[11]", "b", "word[31]"))
    b = _sequential(("G5v", "d2Fkz", "xY07", "P4y"))
    assert switching.estimate(a) == switching.estimate(b)


def test_combinational_reconvergence_is_sampled_with_the_same_input_vector():
    c = Circuit({"x": 2, "y": 3}, {}, None, gates={
        4: Gate((2,), True), 5: Gate((2, 4)), 6: Gate((2, 3)),
    })
    score = switching.estimate(c)
    assert score == switching.estimate(c)
    assert .45 < score[2] < .55 and score[2] == score[4]
    assert score[5] == 0 and .3 < score[6] < .45


def _with_storage(prefix):
    toggle = prefix + "_stored"
    bank = storage_cut.Bank(prefix, (0, 1), 4, (("a", "b", "c", "d"), ("e", "f", "g", "h")),
                            (0,), (0,), (0, 1), (2, 2, 2, 2), (10, 11, 12, 13))
    core = Circuit({}, {}, None, gates={7: Gate((3, 4))})
    core.read_pins = {k: i for i, k in enumerate(bank.outputs(), 3)}
    core.read_pins[storage_cut.sense(toggle)] = 2
    ingress = Circuit({toggle: 2}, {}, None, ties={0: 0, 1: 1})
    ingress.outputs = dict(zip(bank.inputs(), (0, 0, 1, 0, 2, 2, 2, 2), strict=True))
    ingress.outputs[storage_cut.enable(toggle)] = 1
    core.ingress = ingress
    core.partition = SimpleNamespace(banks=(bank,), toggles=(toggle,))
    return core


def test_storage_read_precedes_the_enabled_lane_write_and_toggle():
    a, b = _with_storage("row"), _with_storage("x7g6")
    rates = switching.estimate(a, cycles=20)
    assert rates == switching.estimate(b, cycles=20)
    assert rates[2] == 1
    assert .95 <= rates[3] < 1 and .95 <= rates[4] < 1
    assert rates[5] == rates[6] == 0
    assert .95 <= rates[7] < 1


@pytest.mark.parametrize("count", [0, -1, True, 2.5])
def test_estimate_requires_complete_cycles(count):
    with pytest.raises(ValueError, match="positive cycle"):
        switching.estimate(Circuit({}, {}, None), cycles=count)
