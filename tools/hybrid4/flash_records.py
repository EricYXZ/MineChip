"""Reconcile a live control-only ROM run with actual stored blocks and 27-slot inventories."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import shutil

from minechip.paths import ROOT
from rededa.export import anvil
from tools.weave3_micro import meter as raw
from tools.weave3_micro.meter import digest, require, save

from . import cold, lab_io as io, meter
from .flash_protocol import ZERO, frame


@lru_cache(maxsize=16)
def counts(value):
    """The exact 27 stack counts written through the ordinary vanilla inventory API."""
    require(type(value) is int and 0 <= value <= 15, "not a nibble")
    items = 0 if value == 0 else 1728 if value == 15 else 1 + (value - 1) * 1728 // 14
    result = tuple(min(64, max(0, items - 64 * i)) for i in range(27))
    require(
        sum(result) == items and (int(items > 0) + 14 * items // 1728) == value,
        "unrepresentable comparator strength",
    )
    return result


def _slots(item):
    """Reject foreign items, holes and duplicate slots, even if their resulting level agrees."""
    require(
        not any(k in item for k in ("LootTable", "LootTableSeed", "loot_table", "loot_table_seed")),
        "random ROM inventory",
    )
    table = [0] * 27
    for stack in item.get("Items", []):
        require(
            str(stack.get("id", "")) == "minecraft:stone"
            and not set(stack) - {"Slot", "id", "count", "components"}
            and not stack.get("components"),
            "foreign or modified ROM stack",
        )
        i, n = int(stack["Slot"]), int(stack.get("count", 1))
        require(
            0 <= i < 27 and 1 <= n <= 64 and not table[i], "duplicate or out-of-range ROM stack"
        )
        table[i] = n
    return table


def _inventory(world, bounds, port):
    wanted = set(port.points) if port.bits == 4 else set()
    found = {}
    lo, hi = bounds
    with anvil._files(world) as open_file:
        for x, z in cold.chunks(bounds):
            with open_file(f"r.{x // 32}.{z // 32}.mca") as fp:
                chunk = anvil._chunk(fp, fp.read(8192), x, z, open_file)
            for item in chunk.get("block_entities", []):
                p = tuple(int(item[k]) for k in "xyz")
                if not all(a <= v <= b for a, v, b in zip(lo, p, hi, strict=True)):
                    continue
                kind = str(item["id"]).removeprefix("minecraft:")
                if kind == "comparator":
                    continue
                require(
                    kind == "barrel"
                    and p in wanted
                    and p not in found
                    and (p[0] // 16, p[2] // 16) == (x, z),
                    f"unauthorized storage at {p}",
                )
                found[p] = _slots(item)
    require(found.keys() == wanted, "incomplete saved ROM inventory")
    return [[list(p), found[p]] for p in port.points if p in found]


def _world(take):
    require(
        Path(take).name == take and re.fullmatch(r"hy4_rom_[A-Za-z0-9_-]+_[a-f0-9]{16}", take),
        "unsafe live source",
    )
    return ROOT / "build" / "lab" / take / "saves" / "chip"


def capture(path, port, board, tag, script, config, bounds, prior=None):
    world = _world(prior["take"]) if prior else None
    if prior:
        require(cold.fingerprint(world, bounds) == prior["saved"], "modified pre-launch ROM world")
    try:
        io.capture(path, board, tag, script, config, world=world, bounds=bounds)
    finally:
        if (path / "launch.json").is_file():
            request = io.read(path / "launch.json")
            saved = _world(request["take"])
            source = saved.parent.parent / "rom.csv"
            if source.is_file():
                shutil.copyfile(source, path / "rom.csv")
                require(digest(source) == digest(path / "rom.csv"), "changed JVM ROM witness")
                save(path / "storage.json", dict(take=request["take"], rom_sha256=digest(source)))
            if saved.is_dir() and "saved" in request:
                records = _inventory(saved, bounds, port)
                save(path / "inventory.json", records)
                require(
                    cold.fingerprint(saved, bounds) == request["saved"],
                    "save changed while inspecting",
                )


def _split_projection(rows, bounds, port, stored, contents):
    """Check the authorized inventories separately. Keep ordinary Anvil checks strict."""
    points = port.points if port.bits == 4 else ()
    authorized = set(points)
    raw = set()
    projection = []
    for item in rows:
        entities = []
        for member in item["entities"]:
            pos, kind, signal = member
            if kind.removeprefix("minecraft:") == "barrel":
                p = tuple(pos)
                require(
                    p in authorized
                    and p not in raw
                    and signal == -1
                    and (p[0] // 16, p[2] // 16) == (item["x"], item["z"]),
                    "foreign ROM entity",
                )
                raw.add(p)
            else:
                entities.append(member)
        projection.append(dict(item, entities=entities))
    require(raw == authorized and len(stored) == len(points), "missing or extra ROM inventory")
    payload = port.encode(contents)
    for i, (point, (position, values)) in enumerate(zip(points, stored, strict=True)):
        require(
            tuple(position) == point
            and len(values) == 27
            and all(type(x) is int for x in values)
            and tuple(values) == counts(int(payload[i], 16)),
            "ROM slots differ from signed payload",
        )
    return cold._decode(projection, bounds)


def _record(path, port, plan, mode):
    trace = io.read(path / "storage.json")
    require(
        trace["take"] == io.read(path / "launch.json")["take"]
        and trace["rom_sha256"] == digest(path / "rom.csv"),
        "wrong ROM observation digest",
    )
    status = io.read(path / "status.json")
    require(
        status.get("rom_blind") is True
        and status.get("rom_cells") == len(port.points)
        and status.get("rom_writes") == len(plan.writes),
        "unknown or unexpected programming operation",
    )
    (launch,) = raw._csv(path / "initial.csv")
    timing = list(raw._csv(path / "timing.csv"))
    stream = raw._csv(path / "rom.csv")
    seen = 0

    @lru_cache(maxsize=4)
    def image(values):
        data = port.encode(values)
        slots = (
            bytes(n for value in data for n in counts(int(value, 16))).hex()
            if port.bits == 4
            else ""
        )
        return data, slots

    def check(tick, index, kind, values, changed=0):
        nonlocal seen
        row = next(stream, None)
        data, slots = image(values)
        require(
            row
            == dict(
                tick=str(tick),
                vector=str(index),
                kind=kind,
                levels=data,
                changed_cells=str(changed),
                slots=slots,
            ),
            f"altered {kind} inventory or unexpected write at vector {index}",
        )
        seen += 1

    require(len(timing) == len(plan.vectors), "incomplete flash timing")
    check(launch["tick"], -1, "startup", plan.images[0])
    programmed = []
    if mode != "read":
        for i, t in enumerate(timing):
            if i in plan.writes:
                source, target = plan.images[i - 1], plan.images[i]
                old, new = image(source)[0], image(target)[0]
                changed = sum(a != b for a, b in zip(old, new, strict=True))
                require(
                    plan.vectors[i - 1][0] == plan.vectors[i][0] == ZERO
                    and plan.vectors[i - 1][1] == plan.vectors[i][1],
                    "open socket while programming",
                )
                check(t["start_tick"], i, "before", source)
                check(t["start_tick"], i, "written", target, changed)
                programmed.append(
                    dict(
                        vector=i,
                        start_gt=int(t["start_tick"]),
                        elapsed_gt=int(t["elapsed_gt"]),
                        changed_cells=changed,
                        image_sha256=io.sha(target),
                    )
                )
            check(t["sample_tick"], i, "settled", plan.images[i])
    check(timing[-1]["sample_tick"], len(timing) - 1, "final", plan.images[-1])
    require(next(stream, None) is None, "extra programming or inventory record")
    require(
        all(
            not q["expected_q"] and not q["observed_q"] and q["q_checked"] == "false"
            for q in raw._csv(path / "states.csv")
        ),
        "hidden answer stream on ROM trial",
    )
    return dict(inventory_reads=seen, cell_reads=seen * len(port.points), programmed=programmed)


def _snapshot(port, plan, pins):
    @lru_cache(maxsize=2)
    def phase(i):
        data = plan.images[i]
        drive, held = plan.vectors[i]
        states, levels = frame(port, data, drive, held)
        probe = levels.copy()
        for q in pins:
            if q in levels:
                continue
            kind, attrs = anvil._parse(states[q])
            field = "lit" if "lit" in attrs else "powered"
            require(attrs.get(field) in ("true", "false"), "unobservable ROM tap")
            probe[q] = 15 * int(attrs[field] == "true")
        require(
            port.samples(data, drive, held) == "".join(format(probe[p], "x") for p in port.probes),
            "physical ROM taps disagree with declared internal reference",
        )
        return states, probe

    return phase


def verify(path, port, plan, tag, setup, prior=None, warmup=0):
    board, bounds, air, pins, sources, config = setup
    mode = config["romProbe"]["mode"]
    timed = mode == "read"
    active = board.geometry["chunks"] if timed else len(cold.chunks(bounds))
    launch = io.read(path / "launch.json")
    files = {"level.dat"} | {f"r.{x // 32}.{z // 32}.mca" for x, z in cold.chunks(bounds)}
    require(
        set(launch["saved"]) == files
        and all(re.fullmatch("[0-9a-f]{64}", value) for value in launch["saved"].values()),
        "incomplete ROM save fingerprint",
    )
    require(launch["source"] == (prior["saved"] if prior else None), "unbound ROM reload source")
    row = io.validate(path, board, tag, sources, config, active, reload=bool(prior))
    storage = _record(path, port, plan, mode)
    snap = None if timed else _snapshot(port, plan, pins)
    expected = (
        [port.samples(plan.images[i], *vec) for i, vec in enumerate(plan.vectors)]
        if timed
        else None
    )
    measured = meter.audit(
        path,
        board,
        config,
        active,
        1,
        warmup,
        pins,
        expected,
        reload=bool(prior),
        air=air,
        snapshot=snap,
        blind=True,
    )
    blocks, levels = _split_projection(
        io.read(path / "anvil.json"),
        bounds,
        port,
        io.read(path / "inventory.json"),
        plan.images[-1],
    )
    require(
        cold.state_hash(blocks, levels) == launch["anvil_crosscheck"], "changed Anvil projection"
    )
    final, signals = frame(port, plan.images[-1], *plan.vectors[-1])
    meter.check_image(blocks, final, "saved ROM image")
    require(levels == signals, "saved comparator strengths changed")
    meter.image_readback(path, board, final)
    initial, signals = frame(port, plan.images[0], ZERO, plan.vectors[0][1])
    start = cold.state_hash(initial, signals)
    if prior:
        require(
            start == prior["final_image_sha256"], "prior state or saved program was not retained"
        )
    image = cold.state_hash(blocks, levels)
    require(not timed or not plan.writes, "programmed a measured read")
    return dict(
        **row,
        **measured,
        **storage,
        saved=launch["saved"],
        initial_image_sha256=start,
        final_image_sha256=image,
        saved_blocks=len(blocks),
        saved_comparators=len(levels),
        saved_barrels=len(port.points) if port.bits == 4 else 0,
        all_program_cells=len(port.points),
        live_programming=mode == "program",
        observed_addresses=len(set(plan.addresses)),
        physical_program_sha256=io.sha([port.encode(plan.images[-1]), port.cells]),
        immutable_placement_sha256=io.identity(port.fixture)["placement_sha256"],
        saved_program_sha256=io.sha(plan.images[-1]),
        inventory_sha256=digest(path / "inventory.json"),
        parked=plan.vectors[-1][1],
        pending_block_or_fluid_ticks=0,
        mode=mode,
    )
