"""Voltage-Q contracts exercised without starting a JVM or reading an old build."""

from __future__ import annotations

import binascii
from dataclasses import replace
import hashlib
from pathlib import Path
from random import Random

import pytest

from tools.hybrid4 import memory, mem_extract
from tools.hybrid4 import voltage_monitor as mon, voltage_monitor_archive as archive


def _plan():
    return mon.Plan(
        (
            mon.Contact("A", (1, 2, 3), (2, 0, 4, 1)),
            mon.Contact("R", (3, -1, 0), (3,)),
            mon.Contact("B", (-7, 99, 6), (5,)),
        ),
        "0" * 64,
    )


def _line(gt, vector, mark, edits, q, widths=(1, 2)):
    check = binascii.crc32(q.encode("ascii"))
    return f"{gt},{vector},{mark},{widths[0]},{widths[1]},{edits},{check:08x},{q if mark != 'tick' else ''}\n"


def _fixture():
    return [
        f"{mon.FORMAT} {_plan().sha256}\n",
        mon.COLUMNS + "\n",
        _line(10, -1, "start", "0=1 1=0 2=f", "001001"),
        _line(11, 0, "tick", "0=2", "100001"),
        _line(12, 0, "sample", "1=f", "100101"),
        _line(13, 1, "tick", "2=0", "100100"),
        _line(14, 1, "sample", "0=a", "110100"),
    ]


def _replay(tmp_path, rows, *, plan=None, signature=None, intervals=None):
    raw = "".join(rows).encode("ascii")
    data = tmp_path / "frames.csv"
    data.write_bytes(raw)
    return mon.replay(
        data,
        plan or _plan(),
        10,
        "001001",
        intervals or [mon.Interval(11, 12, "100101"), mon.Interval(13, 14, "110100")],
        trace_sha256=signature or hashlib.sha256(raw).hexdigest(),
    )


def test_plan_is_canonical_bijective_and_no_answers():
    plan = _plan()
    assert plan.text == (
        mon.FORMAT + " 6 3 " + "0" * 64 + "\nA 1 2 3 2 0 4 1\nR 3 -1 0 3\nB -7 99 6 5\n"
    )
    assert mon.Plan.parse(plan.text) == plan
    for x in range(16):
        for r in range(2):
            for b in range(2):
                values = x, 15 * r, 15 * b
                bits = ((x >> 1) & 1, (x >> 3) & 1, x & 1, r, (x >> 2) & 1, b)
                q = "".join(map(str, bits))
                assert plan.bits(values) == q and plan.level_values(q) == values


@pytest.mark.parametrize(
    "old,new",
    [
        ("A 1 2 3", "A 3 -1 0"),
        ("A 1 2 3", "A 01 2 3"),
        ("A 1 2 3", "A 1  2 3"),
        ("A 1 2 3", "X 1 2 3"),
        ("B -7 99 6 5", "B -7 99 6 9"),
        ("2 0 4 1", "2 0 4 2"),
        ("R 3 -1 0 3", "R 3 -1 0 3 4"),
        (" 6 3 ", " 9 3 "),
        (" 6 3 ", " 6 8 "),
        ("\n", "\r\n"),
        ("A 1 2 3", "A 2147483648 2 3"),
    ],
)
def test_strict_contact_grammar(old, new):
    with pytest.raises(ValueError):
        mon.Plan.parse(_plan().text.replace(old, new))


def test_stream_replays_cell_deltas_and_ordered_q(tmp_path):
    receipt = _replay(tmp_path, _fixture())
    assert receipt["status"] == "PASS" and receipt["frames"] == 5
    assert receipt["comparator_reads"] == 5 and receipt["binary_reads"] == 10
    assert receipt["transitions"] == {"A": 2, "R": 1, "B": 1}
    assert receipt["logical_width"] == 6 and receipt["vectors"] == 2


@pytest.mark.parametrize(
    "row,old,new",
    [
        (0, mon.FORMAT, "forged"),
        (1, "delta", "q"),
        (2, "0=1 1=0 2=f", "0=1 2=f"),
        (2, "0=1 1=0", "0=1 0=0"),
        (3, "11,0", "12,0"),
        (3, "tick,1,2", "tick,4,2"),
        (3, "0=2", "0=1"),
        (3, "0=2", "0=3"),
        (3, "0=2", "00=2"),
        (4, "1=f", "1=9"),
        (4, "100101\n", "110101\n"),
        (5, "13,1", "13,0"),
        (6, "0=a", "0=A"),
        (6, "0=a", "0=a 0=a"),
        (6, "sample", "tick"),
        (6, "\n", ""),
    ],
)
def test_fail_closed_on_corrupted_record_even_after_rehash(tmp_path, row, old, new):
    fixture = _fixture()
    assert old in fixture[row]
    fixture[row] = fixture[row].replace(old, new)
    with pytest.raises(ValueError):
        _replay(tmp_path, fixture)


def test_missing_extra_stale_and_unscheduled_frames(tmp_path):
    good = _fixture()
    for rows in (
        good[:-1],
        good + [good[-1]],
        good[:3] + good[4:],
        good[:3] + good[3:4] + good[3:],
    ):
        with pytest.raises(ValueError):
            _replay(tmp_path, rows)
    with pytest.raises(ValueError, match="source timing"):
        _replay(tmp_path, good, intervals=[mon.Interval(12, 12, "100101")])
    with pytest.raises(ValueError, match="unbound"):
        _replay(tmp_path, good, signature="a" * 64)
    swapped = replace(_plan().contacts[0], slots=(1, 0, 4, 2))
    wrong = replace(_plan(), contacts=(swapped, *_plan().contacts[1:]))
    with pytest.raises(ValueError, match="manifest"):
        _replay(tmp_path, good, plan=wrong)


def test_hidden_intermediate_strength_rejected_even_with_good_endpoint_and_crc(tmp_path):
    rows = _fixture()
    # Real amplitude 1 -> 3 -> 2. The powered flag is true throughout.
    rows[3] = _line(11, 0, "tick", "0=3", "101001")
    rows[4] = _line(12, 0, "sample", "0=2 1=f", "100101")
    with pytest.raises(ValueError, match="intermediate"):
        _replay(tmp_path, rows)


def test_unchanged_frames_share_cached_physical_image(tmp_path):
    rows = _fixture()
    rows[3] = _line(11, 0, "tick", "", "001001")
    rows[4] = _line(12, 0, "sample", "0=2 1=f", "100101")
    assert _replay(tmp_path, rows)["transitions"] == {"A": 2, "R": 1, "B": 1}


def test_existing_repeater_and_bulb_have_one_bit_each(tmp_path):
    plan = mon.Plan(
        (mon.Contact("R", (0, 0, 0), (1,)), mon.Contact("B", (1, 1, 1), (0,))), "3" * 64
    )
    raw = (
        f"{mon.FORMAT} {plan.sha256}\n{mon.COLUMNS}\n"
        + _line(22, -1, "start", "0=f 1=0", "01", (0, 2))
        + _line(23, 0, "sample", "1=f", "11", (0, 2))
    ).encode("ascii")
    path = tmp_path / "legacy.csv"
    path.write_bytes(raw)
    got = mon.replay(
        path,
        plan,
        22,
        "01",
        [mon.Interval(23, 23, "11")],
        trace_sha256=hashlib.sha256(raw).hexdigest(),
    )
    assert got["comparator_reads"] == 0 and got["binary_reads"] == 4


@pytest.mark.parametrize("variant,reads", [(10, 1), (9, 2)])
def test_signed_memory_projection_and_non_destructive_faults(variant, reads):
    e = mem_extract.Extracted(memory.build(16, 8, reads, variant=variant))
    plan = mon.Plan.array(e)
    order = list(range(plan.width))
    Random(952).shuffle(order)
    permuted = mon.Plan.array(e, order)
    assert permuted.bind(e, order) == permuted
    with pytest.raises(ValueError, match="unproved"):
        permuted.bind(e)
    with pytest.raises(ValueError, match="bijective"):
        mon.Plan.array(e, [0] * plan.width)
    levels = tuple(i % 16 if c.kind == "A" else 15 * (i % 2) for i, c in enumerate(plan.contacts))
    q = plan.bits(levels)
    assert q == "".join(permuted.bits(levels)[i] for i in order)
    signed = archive._signed_faults(e, plan, levels, q, 2, 0, 104)
    assert len(signed["rejected"]) == 6
    assert signed["source_levels"] == "".join(mon.HEX[x] for x in levels)
    assert q == plan.bits(levels)


def test_world_adapter_is_only_a_reader():
    folder = Path(mon.__file__).parent / "voltage_monitor_java"
    src = (folder / "VoltageMonitorWorld.java").read_text(encoding="utf8")
    assert src.count(".getOutputSignal()") == 1
    assert all(
        token not in src
        for token in (
            ".setBlock(",
            ".setValue(",
            ".setChanged(",
            ".pull(",
            ".setItem(",
            ".scheduleTick(",
        )
    )
    assert "monitor.level(gt,p)" in src and "Probe.read(world,List.of(pos))" in src


def _fake_observation(base):
    """Five handcrafted GTs. No archived launch is reused as a GT trace."""
    import json
    from tools.hybrid4 import voltage_monitor_observe as obs

    plan = _plan()
    config = dict(
        minTicks=1, maxTicks=8, quietTicks=1, vectorSprintLimit=250_000, voltageTrace=plan.sha256
    )
    header = "tick,inputs,expected,observed,cell_power_hex,status\n"
    source = base / "phase.csv"
    source.write_bytes((header + "80,00,0,0,2ff,PASS\n90,11,1,1,af0,PASS\n").encode("ascii"))
    c = obs.Contract(
        plan,
        config,
        "wait 8\nobserve 00\nobserve 11\n",
        "001001",
        [("00", "0", "100101"), ("11", "1", "110100")],
        source,
        "a" * 64,
        0,
    )
    root = base / "raw"
    root.mkdir()
    status = dict(
        status="PASS",
        phase="FINISHED",
        errors=0,
        q_bits=6,
        voltage_contacts_sha256=plan.sha256,
        total_vectors=2,
        reload=False,
        build_only=False,
        commands_placed=8,
        tick=14,
    )
    rows = {
        "status.json": json.dumps(status),
        "contacts.txt": plan.text,
        "test.txt": c.script,
        "voltage.csv": "".join(_fixture()),
        "lab.json": json.dumps(config),
        "initial.csv": "tick,inputs,clock,observed,observed_q,settled_gt,quiet_gt,pending_ticks,status\n"
        "10,00,,0,001001,7,6,0,PASS\n",
        "samples.csv": header + "12,00,,0,2ff,PASS\n14,11,,1,af0,PASS\n",
        "states.csv": "vector,tick,inputs,clock,expected_q,observed_q,status,q_checked\n"
        "0,12,00,,,100101,PASS,false\n1,14,11,,,110100,PASS,false\n",
        "timing.csv": "vector,start_tick,sample_tick,elapsed_gt,quiet_gt,pending_ticks,changes,status\n"
        "0,11,12,1,1,0,2,PASS\n1,13,14,1,1,0,2,PASS\n",
    }
    for name, raw in rows.items():
        (root / name).write_bytes(raw.encode("ascii"))
    return c, root


def _seal_fixture(root):
    import json

    signed = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.iterdir()
        if p.name != "launch.json"
    }
    content = json.dumps(dict(raw_sha256=signed, source=None)).encode("ascii")
    (root / "launch.json").write_bytes(content)
    return hashlib.sha256(content).hexdigest()


def test_blind_capture_combines_independent_timing_samples_and_gt(tmp_path):
    from tools.hybrid4 import voltage_monitor_observe as obs

    c, root = _fake_observation(tmp_path)
    overlay = tmp_path / "overlay"
    summary = obs.prepare(c, overlay)
    assert set(summary["hashes"]) == {"contacts.txt", "test.txt", "lab.json"}
    assert (overlay / "payload/test.txt").read_text(encoding="ascii") == c.script
    assert not (overlay / "payload/receipt.json").exists()
    with pytest.raises(FileExistsError):
        obs.prepare(c, overlay)
    approved = _seal_fixture(root)
    result = obs.verify(c, root, launch_sha256=approved)
    assert result["frames"] == 5 and result["extra_edges"] == 0 and not result["scored"]
    with pytest.raises(ValueError, match="unbound"):
        obs.verify(c, root, launch_sha256="b" * 64)
    (root / "states.csv").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="changed raw"):
        obs.verify(c, root, launch_sha256=approved)


@pytest.mark.parametrize(
    "name,old,new",
    [
        ("test.txt", "observe 00", "test 00 0"),
        ("samples.csv", "12,00,,0", "12,00,0,0"),
        ("samples.csv", "2ff", "3ff"),
        ("states.csv", "100101,PASS", "100111,PASS"),
        ("states.csv", "PASS,false", "PASS,true"),
        ("timing.csv", "0,11,12", "0,10,12"),
        ("initial.csv", "001001", "001000"),
        ("status.json", '"q_bits": 6', '"q_bits": 2'),
        ("voltage.csv", "0=a", "0=f"),
    ],
)
def test_truth_injection_and_retiming_even_if_collector_reseals(tmp_path, name, old, new):
    from tools.hybrid4 import voltage_monitor_observe as obs

    c, root = _fake_observation(tmp_path)
    raw = (root / name).read_bytes()
    assert old.encode() in raw
    (root / name).write_bytes(raw.replace(old.encode(), new.encode()))
    with pytest.raises(ValueError):
        obs.verify(c, root, launch_sha256=_seal_fixture(root))


def test_monitor_payload_has_no_answers_or_alternative_controls():
    from tools.hybrid4 import voltage_monitor_observe as obs
    from types import SimpleNamespace

    seq = [SimpleNamespace(pins=("00", "1")), SimpleNamespace(pins=("10", "0"))]
    before = "wait 20\nin 1 2 3\nout 4 5 6\nprobe -1 2 3\n"
    stim = "test 00 1\ntest 10 0\n"
    assert obs._script(before + stim, seq) == before + "observe 00\nobserve 10\n"
    for bad in ("program 20", "watch 1 2 3 1", "pulse 1 2 3", "test 00 1 0", "observe 00"):
        with pytest.raises(ValueError):
            obs._script(before + bad + "\n" + stim, seq)


def test_four_process_fingerprint_rejects_reinstall_or_stale_anvil():
    from tools.hybrid4 import voltage_monitor_chain as chain

    previous = {"level.dat": "1" * 64, "r.0.-1.mca": "2" * 64}
    current = {"level.dat": "3" * 64, "r.0.-1.mca": "4" * 64}
    launch = dict(source=previous, saved=current, anvil_crosscheck="7" * 64)
    chain._link(launch, previous, current.keys(), "7" * 64, "7" * 64)
    for changed in (
        dict(source=None),
        dict(source=current),
        dict(saved={"level.dat": "3" * 64}),
        dict(anvil_crosscheck="5" * 64),
    ):
        with pytest.raises(ValueError):
            chain._link(dict(launch, **changed), previous, current.keys(), "7" * 64, "7" * 64)
    with pytest.raises(ValueError, match="distinct"):
        chain.verify("not-opened", "x", [Path.cwd()] * 4, ["a", "b", "c", "d"])


def test_synthetic_interop_parser_does_not_accept_a_missing_negative(tmp_path):
    from tools.hybrid4 import voltage_monitor_chain as chain

    rows = _fixture()
    (tmp_path / "contacts.txt").write_bytes(_plan().text.encode("ascii"))
    (tmp_path / "synthetic.csv").write_bytes("".join(rows).encode("ascii"))
    duplicate = tmp_path / "duplicate.csv"
    duplicate.write_bytes("".join(rows[:3]).encode("ascii"))
    got = chain.interop(tmp_path)
    assert got["status"] == "PASS" and "synthetic" in got["scope"]
    duplicate.write_bytes(b"")
    with pytest.raises(ValueError, match="duplicate-GT"):
        chain.interop(tmp_path)
