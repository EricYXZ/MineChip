import pytest

from tools.hybrid4.exterior_reject import inspect


def test_coplanar_and_exposed_still_need_to_be_beyond_the_inclusive_core():
    core = dict(low=[-4, 3, 1], high=[12, 6, 13])
    die = dict(low=[-6, 2, 0], high=[13, 7, 13])
    pins = [dict(kind="output", name=f"n{i}", contact=p, facing="east")
            for i, p in enumerate([[12, 3, 13], [13, 3, 11], [-4, 3, 0], [-4, 3, 1]])]
    assert inspect(core, die, pins, 3) == [pins[0], pins[3]]
    with pytest.raises(ValueError, match="isolated"):
        inspect(core, die, [*pins, pins[0]], 3)
    with pytest.raises(ValueError, match="isolated"):
        inspect(core, die, pins, 6)
