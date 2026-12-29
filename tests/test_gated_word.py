"""Independent physical and signed-RTL checks for the optional register word cut."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa import lvs, redproof, rtl
from rededa.pnr import gated_word, near_bank_lvs, output_face
from rededa.synth import cluster_logic, word_gate


@pytest.mark.parametrize("width", [2, 4, 8, 16, 32])
def test_whole_word_uses_one_balanced_positive_aperture(width):
    tile = gated_word.GatedWord(width)
    extracted, result = near_bank_lvs._probe(tile)
    pins = near_bank_lvs._measure(tile, extracted, result)
    assert len(result.graph["write_enable"]) == width
    assert len(result.stats["cts"]["bank_pulses"]) == 1
    assert result.stats["cts"]["sinks"] == width and result.stats["cts"]["skew_rt"] == 0
    assert result.stats["max_dust"] == 0
    assert pins["width_rt"] == 4 and pins["clock_delay_rt"] == tile.clock_delay_rt
    assert pins["inputs"]["we"]["kind"] == "control"
    assert pins["inputs"]["we"]["max_rt"] == pins["inputs"]["we"]["min_rt"]
    del tile.blocks[tile.registers["word[0]"]["lock"]]
    with pytest.raises(lvs.RuleError):
        near_bank_lvs._probe(tile)


def test_extracted_shared_enable_reconnects_actual_word_and_fails_with_crossed_data(tmp_path):
    g = rtl.Graph()
    g.clock = "clk"
    g.inputs = {k: g.make("IN", k) for k in ("go", "lhs", "rhs")}
    g.state_bits = {k: g.make("IN", k) for k in ("foo", "bar")}
    sel = -g.inputs["go"]
    for name, data in zip(g.state_bits, ("lhs", "rhs"), strict=True):
        value = g.make("AND", sel, g.inputs[data])
        hold = g.make("AND", -sel, g.state_bits[name])
        g.next_bits[name] = g.make("OR", value, hold)
    g.outputs = {"any": g.make("OR", *g.state_bits.values())}
    words = list(word_gate.detect(g, SimpleNamespace(end=lambda _: 8)))
    assert len(words) == 1 and words[0].names == ("foo", "bar") and words[0].enable == sel
    assert not list(word_gate.detect(g, SimpleNamespace(end=lambda k: 8 if k == "foo" else 4)))
    _, result = near_bank_lvs._probe(gated_word.GatedWord(2))
    gold = cluster_logic._reference(g)
    graph, _ = word_gate.stitch(g, words, {2: result.graph})
    assert redproof.prove(gold, graph, tmp_path / "ok")["status"] == "PROVED"
    redproof.replay(gold, graph, tmp_path / "ok")
    swapped = deepcopy(result.graph)
    ports = swapped["inputs"]
    ports["din[0]"], ports["din[1]"] = ports["din[1]"], ports["din[0]"]
    actual, _ = word_gate.stitch(g, words, {2: swapped})
    assert redproof.prove(gold, actual, tmp_path / "bad")["status"] == "COUNTEREXAMPLE"
    with pytest.raises(ValueError, match="multiple drivers"):
        word_gate.stitch(g, words * 2, {2: result.graph})


def test_output_contacts_must_have_distinct_real_registers_and_complete_rows():
    c = SimpleNamespace(
        state={f"q{i}": i for i in range(32)},
        outputs={f"pad{i}": i for i in range(24)},
    )
    assert list(output_face.anchors(c, (153, 149, 27), 1).values()) == list(range(26, 2, -1))
    slots = list(output_face.anchors(c, (153, 149, 16), 2).values())
    assert slots == [*range(15, 3, -1), *range(31, 19, -1)]
    with pytest.raises(ValueError, match="too small"):
        output_face.anchors(c, (153, 149, 16), 1)
    c.outputs["pad1"] = c.outputs["pad0"]
    with pytest.raises(ValueError, match="independent"):
        output_face.anchors(c, (153, 149, 16), 2)
