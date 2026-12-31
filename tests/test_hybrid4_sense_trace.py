"""Exercise the physical per-contact edge audit, including hidden pulses."""

import csv
from pathlib import Path

import pytest

from tools.weave3_micro.meter import digest, save
from tools.hybrid4 import lab_io as io, memory, mem_workload as wl, rf_trace, rf_balance, rom
from tools.hybrid4.mem_extract import Extracted


def _events(path: Path, b, extra):
    # Synthetic streams test the reader only. These are never measurement inputs.
    e = Extracted(b)
    watch = list(dict.fromkeys([*b.outputs, *sorted(b.blocks)]))
    stages = wl.cold(b.width, b.reads)
    save(path / "header.json", dict(board=dict(group=wl.GROUP)))
    rows = []
    for s, stage in enumerate(stages):
        p = path / f"stage{s}" / "events.csv"
        p.parent.mkdir()
        with p.open("w", encoding="utf8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("tick", "vector", "kind", "detail"))
            old = 0
            for i, f in enumerate(stage):
                address = int(f.drive[b.width + 4 : b.width + 8][::-1], 2)
                writer.writerow((i * 200, i, "DRIVE", f.drive))
                for r, j in sorted(e.cells):
                    q = e.eq[e.probes["read", 0, r, j]][1][1]
                    values = []
                    if (old == r) != (address == r):
                        values.append(address != r)
                    if extra and (s, i, r, j) == (2, 1, 1, 0):
                        values.extend([False, True])
                    for k, value in enumerate(values):
                        detail = (
                            f"{q[0]}, {q[1]}, {q[2]} Block{{minecraft:repeater}}"
                            f"[delay=1,facing=north,locked=false,powered={str(value).lower()}]"
                        )
                        writer.writerow((i * 200 + 20 + 2 * k, i, f"W{watch.index(q)}", detail))
                old = address
        rows.append(dict(stage=s, hashes={"events.csv": digest(p)}))
    save(path / "result.json", dict(status="CLOSED", loads=3, rounds=rows))


@pytest.mark.parametrize("extra", [False, True])
def test_observed_mask_does_not_let_a_cancelled_pulse_pass(tmp_path, extra):
    b = memory.build(16, 4, 1, variant=10)
    _events(tmp_path, b, extra)
    result = rf_trace.check(b, tmp_path)
    assert result["status"] == ("FAIL" if extra else "PASS")
    assert result["stages"][2]["unexpected"] == 2 * extra
    with (tmp_path / "stage0" / "events.csv").open("a") as f:
        f.write("\n")
    with pytest.raises(ValueError, match="stream altered"):
        rf_trace.check(b, tmp_path)


def test_bank_equality_and_all_true_read_inputs():
    b = memory.build(16, 8, 2, variant=9)
    a = rf_balance.audit(b)
    assert a["integer"]["terminal_count"] == 64
    assert all(p["max_adc_skew_rt"] == 0 for p in a["ports"])
    assert rf_balance.audit(rom.build(16, 8, aligned=True))["ports"][0]["max_adc_skew_rt"] == 0
    assert io.sha(b.inputs) == io.sha(memory.build(16, 8, 2, variant=9).inputs)
