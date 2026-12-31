"""Native control diagnostics cannot supply the historical admission gate."""

from collections import Counter
from copy import deepcopy
import json

import pytest

from rededa.pnr import hex_program, program_bus, program_rom
from rededa.verify import hybrid_census
from tools.hybrid4 import chip_ablation as diag, chip_lab as lab, chip_lab_board as boards


def test_historical_census_is_explicit_and_new_receipts_use_only_physical_sites(monkeypatch):
    ops = Counter(BUF=4, NOT=1, XOR=5)
    layout = {"blocks": [None] * 12}
    actual = dict(
        format="minechip/hybrid-census-1",
        blocks=12,
        expanded_graph=dict(nodes=10, forwarding=5, classes=dict(ops)),
        physical=dict(nodes=6, forwarding=5, fraction=5 / 6),
    )
    monkeypatch.setattr(hybrid_census, "inspect", lambda _: actual)
    assert boards._fractions(layout, ops, boards.LEGACY_RECEIPT) == {"forwarding_fraction": 0.5}
    result = boards._fractions(layout, ops, boards.RECEIPT)
    assert result["formal_fraction"] == 0.5 and result["forwarding_fraction"] == 5 / 6
    with pytest.raises(ValueError):
        boards._fractions(layout, ops, None)
    actual["physical"]["fraction"] = 0.5
    with pytest.raises(ValueError, match="census"):
        boards._fractions(layout, ops, boards.RECEIPT)


def test_crossover_refuses_legacy_or_ablation_manifests_before_any_launch(tmp_path):
    for tag in ("minechip/hybrid-chip-crossover-1", boards.LEGACY_RECEIPT, diag.FORMAT):
        (tmp_path / "header.json").write_text(json.dumps(dict(format=tag)))
        with pytest.raises(ValueError, match="crossover"):
            lab.run(tmp_path, replay=True)
        with pytest.raises(ValueError, match="foreign"):
            diag.run(tmp_path, replay=True)


def _clock():
    layout = dict(
        oscillator=dict(period_gt=40),
        registers={"p": {}, "q": {}},
        program_rom=dict(address_q=["q"]),
        blocks=[[3, h, 4, "deepslate_brick_wall"] for h in range(20, 23)],
    )
    report = dict(
        cts=dict(min_half_rt=10, skew_rt=0, bank_pulses=[], insertion_rt=4, guard_rt=1),
        clock_paths={
            "q": dict(observer=[3, 19, 4], wall_height=3, column_height=1),
            "p": dict(observer=[5, 19, 4], column_height=3),
        },
    )
    spec = dict(
        period_gt=40,
        minPeriod=40,
        maxPeriod=40,
        pauseTicks=40,
        sampleDelay=32,
        half_rt=10,
        maxSkew=0,
        mode="mixed",
        capture_gt=8,
        width_gt=4,
        pauseAfter=12,
        inputs="00",
        registers=[dict(name="q"), dict(name="p")],
    )
    return layout, report, dict(physical=dict(half_rt=0)), spec


@pytest.mark.parametrize(
    "damage", ["missing", "offset", "duplicate", "padding", "aperture", "external"]
)
def test_signed_return_wall_and_natural_clock_are_not_replaceable_by_counts(damage):
    l, r, recipe, s = _clock()
    assert diag._clock(l, r, recipe, s)[1]["q"][1:3] == [3, 1]
    if damage == "missing":
        l["blocks"].pop()
    elif damage == "offset":
        l["blocks"][1][0] += 1
    elif damage == "duplicate":
        s["registers"][1]["name"] = "q"
    elif damage == "padding":
        r["cts"]["min_half_rt"] -= 1
    elif damage == "aperture":
        s["sampleDelay"] += 1
    else:
        recipe["physical"]["half_rt"] = 10
    with pytest.raises(ValueError):
        diag._clock(l, r, recipe, s)


def _array(folder, strength):
    folder.mkdir()
    (folder / "firmware").mkdir()
    shape = program_rom.Shape(4, 17, strength)
    words = [i * 0x1111 | (i % 2) << 16 for i in range(16)]
    address = [20 + 6 * i for i in range(4)]
    data = [42 + 2 * i for i in range(17)]
    params = dict(x=100 + shape.span, y=70, address_z=address, data_z=data)
    tile = (hex_program if strength else program_rom).make(words, **params)
    pins = dict(
        **params,
        format="minechip/program-rom-1",
        socket=True,
        direct=True,
        **{k: tile[k] for k in ("inputs", "outputs", "size")},
        data_probes=[[x + 1, y, z] for x, y, z in tile["outputs"]],
        address_probes=[[x + 1, y, z] for x, y, z in tile["inputs"]],
        rails=[[x - 6, y + 16, z] for x, y, z in tile["outputs"]],
        address_q=["r" + str(i) for i in range(4)],
        address_signals=["a" + str(i) for i in range(4)],
        data_signals=["d" + str(i) for i in range(17)],
        visible_outputs=["u"],
        mask_bits=shape.contacts,
    )
    if strength:
        pins["hex"] = tile["hex"]
    pins["mask"] = program_bus.mask_map(pins)
    (folder / "firmware/program.hex").write_bytes(shape.hex(words))
    (folder / "program-rom.json").write_text(json.dumps(pins))
    return folder, pins, {tuple(row[:3]): row[3] for row in tile["blocks"]}, strength, [0, 0, 0]


def test_native_arrays_require_real_program_and_matching_exits(tmp_path):
    left = _array(tmp_path / "A", False)
    right = _array(tmp_path / "B", True)
    assert diag._rom(*left)[0] == diag._rom(*right)[0]
    with pytest.raises(ValueError, match="native ROM"):
        diag._rom(*left[:3], True, left[-1])
    altered = deepcopy(right)
    altered[1]["rails"][0][0] += 1
    (right[0] / "program-rom.json").write_text(json.dumps(altered[1]))
    assert diag._rom(*left)[0] != diag._rom(*altered)[0]
    (right[0] / "firmware/program.hex").write_bytes(b"")
    with pytest.raises(ValueError, match="firmware"):
        diag._rom(*altered)


def _groups():
    board = dict(chunks=5, volume=24, period_gt=40, skew_gt=0, blocks=100)
    head = dict(
        format=diag.FORMAT,
        mode="diagnostic",
        promotion=False,
        boards=dict(A=board, B=board),
        comparison={"status": "MATCHED"},
        selected_utc="2020-01-01T00:00:00+00:00",
        edges=4,
    )
    groups = []
    for g, order in enumerate(lab.ORDERS):
        rows = []
        for i, key in enumerate(order):
            n = 4 * g + i
            rows.append(
                dict(
                    board=key,
                    order=i,
                    edges=4,
                    take=f"jvm{n}",
                    clean=True,
                    chunks=5,
                    period_gt=40,
                    changes=4,
                    neighbor_calls=12,
                    peak=5,
                    ticks=160,
                    elapsed_ns=1000 if key == "A" else 900,
                    start_utc=f"2020-01-01T00:00:{2 * n + 1:02d}+00:00",
                    end_utc=f"2020-01-01T00:00:{2 * n + 2:02d}+00:00",
                )
            )
        groups.append(lab.group(order, rows))
    return head, groups


def test_diagnostic_never_issues_promotion_and_replays_all_eight_independent_runs():
    head, groups = _groups()
    result = diag.summarize(head, groups)
    assert result["status"] == "MEASURED" and not result["promotion"]
    assert all(x > 0 for x in result["adjacent_hz_gains"])
    assert result["metrics"]["A"]["edges"] == 16
    groups[-1]["runs"][-1]["take"] = groups[0]["runs"][0]["take"]
    with pytest.raises(ValueError, match="duplicate"):
        diag.summarize(head, groups)


@pytest.mark.parametrize(
    "key",
    [
        "fast",
        "dynamic",
        "forceChunks",
        "keepChunks",
        "heapMB",
        "lowImpact",
        "chunksPerTick",
        "blocksPerTick",
    ],
)
def test_all_launch_controls_match_but_manual_settle_budgets_are_physical(tmp_path, key):
    cfg = dict(
        fast=True,
        dynamic=True,
        forceChunks=True,
        keepChunks=True,
        heapMB=1536,
        lowImpact=True,
        chunksPerTick=6,
        blocksPerTick=4096,
        maxTicks=1800,
        settleTicks=2700,
    )
    a, b = tmp_path / "left", tmp_path / "right"
    a.mkdir()
    b.mkdir()
    (a / "lab.json").write_text(json.dumps(cfg))
    right = dict(cfg, maxTicks=2700, settleTicks=4050)
    (b / "lab.json").write_text(json.dumps(right))
    policy = lab._launch_match(a, b)
    assert policy[key] == cfg[key] and "maxTicks" not in policy and "settleTicks" not in policy
    right[key] = not cfg[key] if type(cfg[key]) is bool else cfg[key] + 1
    (b / "lab.json").write_text(json.dumps(right))
    with pytest.raises(ValueError, match="JVM launch policy"):
        lab._launch_match(a, b)
    right.pop(key)
    (b / "lab.json").write_text(json.dumps(right))
    with pytest.raises(ValueError, match="JVM launch policy"):
        lab._launch_match(a, b)


def test_package_and_nested_bare_images_use_their_own_signed_pins_and_words(tmp_path):
    source = tmp_path / "source"
    raw = tmp_path / "portable"
    for i, sub in enumerate(("", "bare")):
        board = source / sub
        (board / "firmware").mkdir(parents=True)
        pins = dict(address_z=list(range(4)), data_z=list(range(17)))
        (board / "program-rom.json").write_text(json.dumps(pins))
        (board / "place.mcfunction").write_text(f"setblock {i} 0 0 stone\n")
        words = [(1 << 16) | (n + i) for n in range(16)]
        shape = program_rom.Shape.pins(pins)
        (board / "firmware/program.hex").write_bytes(shape.hex(words))
        (board / "firmware/program.bin").write_bytes(shape.binary(words))
    bindings = boards.inventory(source)
    (source / "signoff.json").write_text(json.dumps(dict(bindings=bindings)))
    for role in boards.MANUAL:
        for suffix in boards.MANUAL_SUFFIXES:
            (source / (role + suffix)).touch()
    boards.copy_board(source, raw)
    assert not list(raw.rglob("*.bin")) and not list(raw.rglob("*.mcfunction"))
    assert len(list(raw.rglob("place.mcfunction.txt"))) == 2
    with boards.materialize(raw) as copied:
        assert all((copied / k).read_bytes() == (source / k).read_bytes() for k in bindings)
    (raw / "bare/firmware/program.hex").write_bytes((raw / "firmware/program.hex").read_bytes())
    with pytest.raises(ValueError, match="reconstructed image differs"):
        with boards.materialize(raw):
            pytest.fail("the wrong nested firmware was accepted")


def test_non_rom_modification_must_be_bound_to_a_real_address_or_oscillator_site():
    pos = (1, 2, 3)
    source = {pos: ("repeater", "join", "repeater[delay=1]")}
    target = {pos: ("repeater", "join", "repeater[delay=2]")}
    with pytest.raises(ValueError, match="outside Q bends"):
        diag._delta(source, target)
