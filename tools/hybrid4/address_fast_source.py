"""Bind an accelerated address projection to an unchanged full-die Boolean graph.

The archived project itself is opened read-only. The field 'layout_sha256'
of the derived projection binds a canonical physical overlay (original
layout digest plus every changed voxel). Its source hash is separately
retained. It is not presented as a new CPU release or a complete routed
version of the proposed bank.
"""
from __future__ import annotations

from dataclasses import asdict
import gc
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from rededa.pnr import near_bank_lvs
from rededa.verify import hybrid_timing, levels, lvs, ticks

from . import address_fast, address_fast_geometry as geometry, address_fast_receipt as receipt
from .address_capture import bounds
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _read


def _checked(e):
    """Verify the actual poles and remeasure every Q and write hold."""
    e.trace_devices()
    physical = near_bank_lvs.extract(e)
    audit = hybrid_timing.audit(e, physical)
    graph = physical.graph
    digest = sha256()
    for k in ("inputs", "outputs", "state", "next", "nodes", "clock", "write_enable"):
        digest.update(_json([k, graph.get(k)]))
    cts = physical.stats["cts"]
    return dict(
        graph_sha256=digest.hexdigest(), state_bits=len(e.reg),
        insertion_rt=cts["insertion_rt"], min_bank_hold_rt=cts["min_bank_hold_rt"],
        feedback_rt=cts["feedback_rt"], readout_rt=cts["readout_rt"],
        min_half_rt=cts["min_half_rt"], skew_rt=cts["skew_rt"],
        measured_sha256=sha256(_json(audit)).hexdigest(),
    )


def _slice(e, source, changed=()):
    """Trace electrodes back to individual locked slaves. Expand every detector."""
    pins = tuple(map(tuple, source["pins"]))
    contacts = tuple(map(tuple, source["terminals"]))
    check(len(pins) == len(set(contacts)) and all(
        e.driven[socket] == [q] for socket, q in zip(contacts, pins, strict=True)
    ), "changed read boundary")
    terminals = {r["slave"]: name for name, r in e.reg.items() if "slave" in r}
    binding = {tuple(row[0]): row for row in source["sources"]}
    words = {}
    for q, (_, name, delay, first, last) in binding.items():
        check(terminals.get(q) == name and q in e.locks and e.kind(q) == "repeater",
              "a cut is not a unique clocked slave")
        r = e.reg[name]
        opened, closed = ((r["master_rt"], r["slave_rt"]) if "master" in r
                          else (r["open_rt"], r["close_rt"]))
        check((first, last) == (opened - source["launch_rt"], closed - source["launch_rt"])
              and int(e.prop(q, "delay", "1")) == delay,
              "a projected slave does not have its measured timing")
    values = levels.settled(e, {}, e.layout.get("idle_state", {}))
    levels.passive_levels(e, values)
    walls = levels.wall_taps(e)
    for c in changed:
        x, h, z = c["actuator"]
        for y in range(h + 1, h - c["saving_rt"] - 1, -1):
            wall = x, y, z
            check(e.kind(wall) == lvs.WALL and wall in e.wall_uses,
                  "unproved wall support in read cone")
            walls[wall] = c["door"]
            values[wall] = values[c["door"]]
    pending = list(pins)
    while pending:
        q = pending.pop()
        if q in words:
            continue
        b = e.kind(q)
        delay = 1
        if q in binding:
            op, rear = "source", ()
        elif b in lvs.TORCH | {"repeater"}:
            check(q not in e.locks, "missed a captured input")
            op = "torch" if b in lvs.TORCH else "repeater"
            rear = e.pin(q)
            delay = int(e.prop(q, "delay", "1"))
        elif b == lvs.BULB:
            op, rear = "bulb", e.power(q)
        elif b == "comparator":
            check(q in e.rec and e.prop(q, "mode", "compare") == "compare",
                  "unrecognized voltage source in read cone")
            op, rear = "compare", (e.rec[q][0],)
        elif b == "observer":
            op, rear = "observer", (lvs.shift(q, e.facing(q)),)
        elif b == lvs.TRAP:
            op, rear = "trapdoor", e.power(q)
        elif b == lvs.WALL:
            op, rear = "wall", (walls[q],)
        else:
            raise ValueError("unrecognized component in physical address slice")
        priority = False
        if b in lvs.DIODES and op != "source":
            front = lvs.shift(q, e.dirs[q], -1)
            priority = (e.kind(front) in lvs.DIODES and lvs.shift(front, e.dirs[front], -1) != q)
        words[q] = ticks.Device(op, rear, (), delay, 15 * int(values.get(q, 0)), prioritize=priority)
        pending.extend(rear)
    check(set(binding) == {q for q, d in words.items() if d.kind == "source"},
          "lost or added address state")
    return [[point, asdict(d)] for point, d in sorted(words.items())]


def _prior(e, plan):
    """Keep electrical cuts and timings without a second large extraction index."""
    values = {k: getattr(e, k) for k in (
        "inputs", "outputs", "locks", "qpins", "inputs_by_device", "rec", "reg", "order", "delay", "b",
    )}
    arcs = {tuple(c["actuator"]): e.power(c["actuator"]) for c in plan["accepted"]}
    return SimpleNamespace(**values, power=arcs.__getitem__)


def _rebind(before, first, after, plan, original):
    """Require the same input image, all clock poles and every absent-write cut."""
    second = _checked(after)
    check(first["graph_sha256"] == second["graph_sha256"], "logic or write enable changed")
    check(first["state_bits"] == second["state_bits"]
          and first["insertion_rt"] == second["insertion_rt"]
          and first["skew_rt"] == second["skew_rt"] == 0
          and second["min_bank_hold_rt"] >= 3, "changed clock or write aperture")
    shape = geometry.verify(before, after, plan)
    modified = _slice(after, original, plan["accepted"])
    overlay = dict(format="minechip/address-fast-overlay-1",
                   original_layout_sha256=original["layout_sha256"], delta=plan["delta"])
    updated = dict(
        original, source_layout_sha256=original["layout_sha256"],
        layout_sha256=sha256(_json(overlay)).hexdigest(), devices=modified,
    )
    return updated, dict(before=first, after=second, physical=shape)


def prepare(layout_path, old_dir, suffix_path, folder, *, half_rt, partial=False, replay=False):
    """Build a measured input overlay without editing the release or its register model."""
    old_dir, folder = Path(old_dir), Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    summary = _read(old_dir / "summary.json")
    projection = _read(old_dir / "projection.json")
    suffix = _read(Path(suffix_path))
    raw = Path(layout_path).read_bytes()
    check(sha256(raw).hexdigest() == projection["layout_sha256"] == suffix["layout_sha256"]
          and suffix["local_sha256"] == sha256(_json(summary)).hexdigest()
          and summary["projection_sha256"] == sha256(_json(projection)).hexdigest(),
          "unbound original die, launch image or downstream delays")
    layout = json.loads(raw)
    del raw
    target = address_fast.ceiling(summary, suffix, half_rt)
    selected, screen = address_fast.columns(projection, target)
    original = {}
    pool = {}
    for x, y, z, state, *_ in layout.pop("blocks"):
        p = x, y, z
        check(p not in original, "two materials occupy the same physical voxel")
        original[p] = pool.setdefault(state, state)
    gc.collect()
    before = lvs.Extractor(layout, original)
    first = _checked(before)
    check(_json(_slice(before, projection)) == _json(projection["devices"]),
          "the frozen projection does not match the original physical die")
    blocks, plan = geometry.install(before, selected, partial=partial)
    old_blocks = before.b
    prior = _prior(before, plan)
    del before
    gc.collect()
    _file(folder / "selection.json", dict(
        target=target, options=dict(partial=partial), screen=screen,
        selected=[asdict(c) for c in selected], plan=plan,
    ), replay)
    result = dict(
        format="minechip/address-fast-screen-1", verdict="DEFER", target=target, partial=partial,
        original_sha256=_file(folder / "original.json", projection, replay),
        suffix_sha256=_file(folder / "suffix.json", suffix, replay),
        basis_sha256=_file(folder / "basis.json", summary, replay),
        from_die=projection["layout_sha256"], before=bounds(projection),
    )
    # A blocked column is a retained rejection. Partial success on other
    # columns does not silently relax the all-pin delivery requirement.
    if plan["rejected"] or screen["unsupported"] or not plan["accepted"]:
        result.update(status="REJECT", reason="incomplete physical coverage",
                      rejected=plan["rejected"], unsupported=screen["unsupported"])
    else:
        new, audit = _rebind(prior, first, geometry.ReceiverExtractor(layout, blocks),
                             plan, projection)
        witness = receipt.shell(old_blocks, plan["accepted"])
        result.update(audit=audit, after=bounds(new),
                      projection_sha256=_file(folder / "projection.json", new, replay),
                      witness_sha256=_file(folder / "witness.json", witness, replay),
                      shape=receipt.verify(projection, new, plan, witness))
        if result["after"]["last_rt"] > target["last_rt"]:
            result.update(status="REJECT", reason="a real arrival still exceeds the cutoff")
        else:
            result.update(status="CANDIDATE")
    _file(folder / "source.json", result, replay)
    return result
