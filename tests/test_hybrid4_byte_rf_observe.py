"""Isolation and workload controls for the one-shot 31-word investigation."""

from __future__ import annotations

from dataclasses import replace
import gzip
from types import SimpleNamespace

import pytest

from tools.hybrid4 import byte_rf_gt as gt, byte_rf_observe as observe
from tools.hybrid4 import byte_rf_observe_board as contacts, byte_rf_observe_trace as trace
from tools.hybrid4 import byte_rf_observe_stream as stream
from tools.hybrid4 import byte_rf_ports as ports, lab_io as io
from tools.weave3_micro.meter import digest


def _spec():
    codes = tuple(range(1, 32))
    return ports.Specification(32, 5, codes, (5,), (codes,))


def test_full_schedule_is_a_direct_native_single_enable_interface():
    spec = _spec()
    operations = gt.operations(spec)
    phases = contacts.workload(spec, operations)
    assert (len(operations), len(phases)) == (127, 257)
    assert len(phases) * contacts.HALF_GT + 1 == 131585
    assert phases[0].drive == phases[-1].drive == phases[-2].drive == "0" * 44
    assert phases[-1] == phases[-2] and phases[-1].lamps == "0" * 32
    assert phases[0].words == (0,) * 31 and any(phases[-1].words)
    assert len({row.read_code for row in phases}) == 32
    native = SimpleNamespace(spec=spec, inputs=tuple(range(44)))
    drives, checks = gt._plan(native, native, operations, contacts.HALF_GT)
    pins = [0] * 44
    events = {}
    for t, p, level in drives:
        events.setdefault(t, []).append((p, int(level != 0)))
    for i, (phase, control) in enumerate(zip(phases[1:-1], checks, strict=True)):
        data, w, r, enabled, rising, before, after = control
        for p, n in events.get(1 + i * contacts.HALF_GT, []):
            pins[p] = n
        assert phase.drive == "".join(map(str, pins))
        assert before == phases[i].words and phase.words == after
        assert (phase.data, phase.write_code, phase.read_code, phase.we, phase.rising) == (
            data,
            w,
            r,
            enabled,
            rising,
        )
        for row in range(31):
            assert phase.enabled(row, 0) == bool(rising and enabled and w == row + 1)
            assert phase.enabled(row, 7) == phase.enabled(row, 0)
        assert not phase.enabled(None, 0)
        output = 0 if r == 0 else after[r - 1]
        assert int(phase.lamps[::-1], 2) == output
    selected = [p for p in phases if p.rising and p.mask]
    assert len(selected) == 62
    assert sum(p.mask.bit_count() * 2 for p in selected) == 496
    assert sum(p.mask.bit_count() * 8 for p in selected) == 1984
    hole = next(p for p in phases if p.rising and p.we and p.write_code == 0)
    assert hole.mask == 0 and not any(hole.enabled(r, 0) for r in range(31))


def test_schedule_mutation_port_mismatch_and_short_timing_are_rejected():
    spec = _spec()
    ops = gt.operations(spec)
    with pytest.raises(ValueError, match="schedule"):
        contacts.workload(spec, list(reversed(ops)))
    with pytest.raises(ValueError, match="schedule"):
        contacts.workload(spec, ops[:-1])
    for wrong in (
        replace(spec, groups=2),
        replace(spec, read_codes=(spec.write_codes[::-1],)),
        replace(spec, read_codes=(spec.write_codes,) * 2, read_bits=(5, 5)),
    ):
        with pytest.raises(ValueError, match="qualified"):
            contacts.workload(wrong, ops)
    tracker = object.__new__(trace.Tracker)
    for elapsed in (510, 512):
        with pytest.raises(ValueError, match="asymmetric"):
            tracker.sample(0, dict(sample_tick=elapsed, start_tick=0), None, None, None, None)


def test_isolation_and_signed_inputs_survive_an_offline_move(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "proof").mkdir()
    (source / "proof" / "proof.bin").write_bytes(b"\x00\x01\xff")
    (source / "header.json").write_text('{"read":1}', encoding="utf8")
    with pytest.raises(ValueError, match="nested observation"):
        observe._copy(source, source / "nested")
    dst = tmp_path / "portable"
    observe._copy(source, dst)
    assert observe._files(source) == observe._files(dst)
    with pytest.raises(ValueError, match="replace"):
        observe._copy(source, dst)
    moved = tmp_path / "relocated"
    dst.rename(moved)
    assert observe._files(source) == observe._files(moved)
    (moved / "proof" / "proof.bin").write_bytes(b"\x01")
    assert observe._files(source) != observe._files(moved)


def test_observation_has_no_later_chance_to_score_or_overwrite(tmp_path):
    path = tmp_path / "plan"
    inputs = path / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "receipt.txt").write_text("fixture", encoding="ascii")
    for side in "AB":
        io.freeze(path / f"binding-{side}.json", dict(side=side), False)
    io.freeze(path / "plan.json", observe._manifest(path), False)
    (path / "A").mkdir()
    (path / "A" / "failed.json").write_text("{}", encoding="ascii")
    with pytest.raises(FileExistsError):
        observe.observe(path, "A")
    (inputs / "receipt.txt").write_text("altered", encoding="ascii")
    with pytest.raises(ValueError, match="changed plan"):
        observe.observe(path, "B")
    assert not (path / "B").exists()


def test_streamed_physical_records_fail_closed_on_invalid_events(tmp_path):
    path = tmp_path / "source.bin.gz"
    p = (1, 2, 3)
    devices = {p: SimpleNamespace(kind="compare")}

    def audit(data, count=1):
        with gzip.open(path, "wb") as f:
            f.write(data)
        signed = dict(
            index_sha256=io.sha([p]),
            trace_sha256=digest(path),
            transitions={"compare": count},
            operations=1,
        )
        return list(stream._events(path, devices, signed))

    row = stream.EVENT.pack(1, 0, 11)
    assert audit(row) == [(514, p, 11)]
    for bad in (
        row[:-1],
        stream.EVENT.pack(1, 0, 16),
        stream.EVENT.pack(1, 1, 0),
        stream.EVENT.pack(0, 0, 8),
        stream.EVENT.pack(2000, 0, 4),
    ):
        with pytest.raises(ValueError):
            audit(bad)
    with pytest.raises(ValueError, match="missing physical"):
        audit(row, 2)


def test_native_monitor_keeps_the_symmetric_quiet_window():
    dummy = SimpleNamespace(
        fixture=SimpleNamespace(period_gt=contacts.HALF_GT),
        q={(0, 0): (0, 0, 0)},
        locks=[],
        comparators=[(0, 0, 0)],
    )
    cfg = trace.settings(dummy)
    assert cfg["minTicks"] == cfg["maxTicks"] == 511
    assert cfg["quietTicks"] == 24 and cfg["dynamic"] and cfg["requireZero"] is False
    assert cfg["levelTrace"]["probeCount"] == 1
    assert cfg["vectorSprintLimit"] > 257 * contacts.HALF_GT
    assert "romProbe" not in cfg
