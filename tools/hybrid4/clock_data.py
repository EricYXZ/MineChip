"""Measured-state lower bounds for actual Q-to-data interconnect.

A settled Q trace cannot measure combinational hazards. Count a change of
each real device's settled value across consecutive complete edges once.
Raw clock, aperture branches and the physical Q and master devices have
separate ledgers. Keep uninterrupted, unbranched Q lifts apart from logic
with more than one varying input.
"""

from __future__ import annotations

from collections import Counter

from rededa.verify import lvs
from rededa.verify.cycle_activity import _CALLS
from .clock_leaf import require


def data(e, wave, samples, spec):
    raw = [row["observed_q"] for row in samples]
    n = len(samples)
    mask = (1 << n) - 1
    continuous = sum(1 << (i + 1) for i, (a, b) in enumerate(zip(samples, samples[1:]))
                     if int(b["rise_gt"]) - int(a["rise_gt"]) == spec["period_gt"])
    pairs = continuous.bit_count()
    require(pairs > 0, None, "no complete Q changes")
    # The signed sustained protocol holds all primary inputs at zero.
    # Do not infer an arbitrary input order or silently manufacture a drive.
    require(
        spec["inputs"] and set(spec["inputs"]) == {"0"}
        and all(set(row["inputs"]) <= {"0"} for row in samples), None,
        "only held-zero sustained telemetry is defined for this projection",
    )
    values = {}
    storage = set()
    origins = {}
    for i, item in enumerate(spec["registers"]):
        r = e.reg[item["name"]]
        packed = int("".join(bits[i] for bits in reversed(raw)), 2)
        values[r["q"]] = packed
        tag = ("paired" if "master" in r else "copper" if "gate" in r
               else "gated" if "receiver" in r else "array")
        origins[r["q"]] = tag
        storage.add(r["q"])
        if "slave" in r:
            values[r["slave"]] = packed
            origins[r["slave"]] = tag
            storage.add(r["slave"])
        if "master" in r:
            storage.add(r["master"])
    domain = e.hybrid_rom
    if domain:
        from rededa.verify.hybrid_levels import Packed

        mixed = Packed(domain, mask)
    parts = {}
    towers = Counter()
    fan = Counter(q for deps in e.inputs_by_device.values() for q in deps)
    forward = set()
    for p in e.order:
        k = e.kind(p)
        deps = e.inputs_by_device[p]
        if p in wave.time:
            idle = wave.raw[p] < 0 if p in wave.raw else wave.idle[p]
            values[p] = mask * int(idle)
            continue
        if p not in values:
            if p in e.inputs or k == lvs.TIE:
                values[p] = 0
            elif domain and p in domain.devices:
                values[p] = mixed.evaluate(p, values)
            elif p in e.subtract:
                rear, side = deps
                values[p] = values[rear] & ~values[side]
            else:
                value = 0
                for q in deps:
                    value |= values[q]
                values[p] = value ^ (mask if k in lvs.TORCH else 0)
            if len(deps) == 1 and deps[0] in origins and p not in storage:
                origins[p] = origins[deps[0]]
        if (p in storage or k not in lvs.TORCH | {"repeater"}
                or (domain and p in domain.devices)):
            continue
        if len(deps) == 1:
            forward.add(p)
        key = "reduction" if len(deps) != 1 else origins.get(p, "logic")
        group = parts.setdefault(key, Counter())
        delta = ((values[p] ^ (values[p] << 1)) & continuous).bit_count()
        group[k] += 1
        group["changes"] += delta
        group["calls"] += delta * _CALLS["torch" if k in lvs.TORCH else "repeater"]
    for p in sorted(forward):
        if e.kind(p) != "redstone_torch":
            continue
        before = lvs.shift(p, lvs.DOWN, 2)
        if (before in forward and e.kind(before) == "redstone_torch"
                and e.inputs_by_device[p] == (before,) and fan[before] == 1):
            continue
        end, height = p, 1
        while fan[end] == 1:
            after = lvs.shift(end, lvs.UP, 2)
            if (after not in forward or e.kind(after) != "redstone_torch"
                    or e.inputs_by_device[after] != (end,)):
                break
            height += 1
            end = after
        if height < 3:
            continue
        touches = ((values[p] ^ (values[p] << 1)) & continuous).bit_count()
        towers["columns"] += 1
        towers["inverters"] += height
        towers["changes"] += height * touches
        if p in origins:
            towers["q_columns"] += 1
            towers["q_inverters"] += height
            towers["q_changes"] += height * touches
    for rec in parts.values():
        for k in ("changes", "calls"):
            rec[k] /= pairs
    for k in ("changes", "q_changes"):
        towers[k] /= pairs
    return dict(
        method="settled differences, no hazard or Java claim",
        complete_pairs=pairs, roles={k: dict(v) for k, v in sorted(parts.items())},
        total_devices=sum(r[k] for r in parts.values() for k in lvs.TORCH | {"repeater"}),
        calls=sum(r["calls"] for r in parts.values()),
        unbranched_lifts=dict(towers),
        q_lift_calls=towers["q_changes"] * _CALLS["torch"],
    )
