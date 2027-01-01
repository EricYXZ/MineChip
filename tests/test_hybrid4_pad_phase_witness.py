"""Independent ordinal walk over retained output electrodes and corruption guards."""

from types import SimpleNamespace

import pytest

from rededa.export import anvil
from tools.hybrid4 import pad_phase_witness as witness


def _path(initial=False):
    chain = [(0, 74, z) for z in (0, 1, 2, 4, 5)]
    kinds = ("repeater", "repeater", "redstone_wall_torch", "repeater", "redstone_wall_torch")
    states = {}
    for i, (p, k) in enumerate(zip(chain, kinds, strict=True)):
        field = "powered" if k == "repeater" else "lit"
        states[p] = f"{k}[facing=north,{field}={str(initial ^ (i >= 3)).lower()}]"
    return chain, states


@pytest.mark.parametrize("initial", [True, False])
def test_forward_projection_carries_the_phase_of_the_torch_output(initial):
    chain, blocks = _path(initial)
    record = witness._forward(chain, blocks, initial)
    assert [r[3] for r in record] == [False, False, False, True, True]
    assert [r[2] for r in record] == [initial] * 3 + [not initial] * 2
    with pytest.raises(ValueError, match="cyclic"):
        witness._forward([*chain, chain[0]], blocks, initial)
    with pytest.raises(ValueError, match="inverted"):
        witness._forward(chain[-2:], blocks, initial)


@pytest.mark.parametrize("i,field", [(3, "powered"), (4, "lit")])
def test_flip_internal_negative_level_rejects_even_with_the_correct_pad(i, field):
    chain, blocks = _path()
    before = blocks.copy()
    snap = SimpleNamespace(blocks=blocks)

    def inspect():
        assert snap.blocks[chain[0]] == before[chain[0]]
        assert anvil._parse(snap.blocks[chain[i]])[1][field] == "false"
        with pytest.raises(ValueError, match="wrong retained output"):
            witness._forward(chain, snap.blocks, False)
        return dict(status="FAIL", difference_count=1, snapshot_sha256="mutated",
                    differences=[dict(kind="output_driver_phase", position=list(chain[i]),
                                      property=field, expected="true", actual="false")])

    result = witness._mutant(snap, chain[i], field, inspect)
    assert result["status"] == "EXPECTED_REJECTION" and snap.blocks == before
    with pytest.raises(ValueError, match="waived"):
        witness._mutant(snap, chain[i], field,
                        lambda: dict(status="PASS", difference_count=0, differences=[]))
    assert snap.blocks == before


def test_duplicate_java_rows_are_not_an_alternative_snapshot(tmp_path):
    path = tmp_path / "readback.txt"
    path.write_text("1, 77, 0 Block{minecraft:light_blue_stained_glass}\n" * 2, encoding="ascii")
    with pytest.raises(ValueError, match="duplicate Java observation"):
        witness._readback(path)
