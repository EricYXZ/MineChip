"""Exercise a complete physical package without a compiler checkpoint or a running game."""

from copy import deepcopy

import pytest

from rededa.pnr import io_package
from rededa.verify import hybrid_package as h, lvs, padcheck, preview


def demo():
    b = {
        (0, 15, 0): "glass",
        (15, 30, 15): "glass",
        (8, 20, 0): "lever[face=wall,facing=north]",
        (8, 20, 1): "cyan_concrete",
        (8, 20, 2): "repeater[delay=1,facing=north]",
        (8, 19, 2): "glass",
        (8, 20, 3): "cyan_concrete",
        (8, 26, 4): "repeater[delay=1,facing=north]",
        (8, 25, 4): "glass",
    }
    for y in range(21, 27):
        b[8, y, 3] = "redstone_torch" if y % 2 else "cyan_concrete"
    return dict(
        format="weave/3",
        inputs={"p": [8, 20, 0]},
        outputs={"q": [8, 26, 4]},
        clock=None,
        registers={},
        events=[],
        cells=[],
        distributed_io=True,
        low=[0, 15, 0],
        high=[15, 30, 15],
        size=[16, 16, 16],
        pads=[
            dict(kind="input", name="p", contact=[8, 20, 0], socket=[8, 20, 1], facing="north"),
            dict(
                kind="output",
                name="q",
                contact=[8, 26, 4],
                socket=[8, 26, 3],
                facing="south",
                source="logic",
            ),
        ],
        blocks=[[*q, s, "wire", "signal"] for q, s in sorted(b.items())],
    )


def test_wall_transport_and_output_recover_the_unwrapped_truth_table():
    bare = demo()
    pack = io_package.package(bare)
    report = h.audit(bare, pack)
    assert report["status"] == "PASS" and report["contacts"] == 2 and report["pad_y"] == 26
    assert report["commands"] == 1 and report["frame_blocks"] > 0
    assert report["packaged_delay_rt"] - report["bare_delay_rt"] == 4
    first, second = (lvs.extract(v) for v in (bare, pack))
    for bit in range(2):
        assert first.values({"p": bit}) == second.values({"p": bit})
    assert padcheck.verify(pack, second)["connected_inputs"] == 1
    devices, _ = preview.extract(pack)
    post = next(iter(pack["io_package"]["links"]))
    assert devices[tuple(post["reader"])].rear == (tuple(post["receiver"]),)
    assert devices[tuple(post["head"])].rear == (tuple(post["source"]),)


@pytest.mark.parametrize(
    "failure",
    (
        "inverter",
        "duration",
        "direction",
        "elevation",
        "bypass",
        "frame",
        "timing",
        "lead",
        "count",
        "foreign",
    ),
)
def test_package_evidence_rejects_real_and_metadata_faults(failure):
    bare = demo()
    pack = deepcopy(io_package.package(bare))
    meta = pack["io_package"]
    span = meta["links"][0]

    def edit(q, raw):
        row = next(r for r in pack["blocks"] if r[:3] == q)
        row[3] = raw

    if failure == "inverter":
        edit([8, 25, 3], "glass")
    elif failure == "duration":
        meta["routes"][-1]["delay_rt"] += 1
    elif failure == "direction":
        span["actuator"] = "north"
    elif failure == "elevation":
        meta["y"] += 1
    elif failure == "bypass":
        span["receiver"] = span["destination"]
    elif failure == "frame":
        edit(meta["frame"][0], "cyan_concrete")
    elif failure == "timing":
        edit(span["launch"], "repeater[delay=2,facing=east]")
    elif failure == "lead":
        meta["routes"][-1]["points"].pop(1)
    elif failure == "count":
        meta["functional_blocks"] += 1
    else:
        pack["blocks"].append([5, 17, 5, "glass", "IO", "package_frame"])
    with pytest.raises(ValueError):
        h.audit(bare, pack)
