"""Recover quiescent levels in Weave devices from actual D/Q cuts."""

from __future__ import annotations

import base64

from .. import lvs


def settled(e, inputs, state):
    """The master is transparent, the slave holds Q, and STEP and RUN are low."""
    values = dict(getattr(e, "idle_ring", {}))
    values.update({p: inputs.get(name, 0) for p, name in e.inputs.items()})
    for name, r in e.reg.items():
        values[r["q"]] = state.get(name, 0)
        if "slave" in r:
            values[r["slave"]] = values[r["q"]]
    domain=getattr(e,"hybrid_rom",None)
    if domain:
        from .hybrid_levels import Packed
        hybrid=Packed(domain,1)
    for p in e.order:
        if p not in values:
            if domain and p in domain.devices:
                values[p]=hybrid.evaluate(p,values)
                continue
            if p in e.subtract:
                rear, side = e.inputs_by_device[p]
                values[p] = int(values[rear] and not values[side])
                continue
            incoming = any(values[t] for t in e.inputs_by_device[p])
            values[p] = int(incoming) ^ int(e.kind(p) in lvs.TORCH)
    return values


def wall_taps(e):
    """Return each recognized shaft's actuator contact, in physical coordinates."""
    taps = {}
    for link in getattr(e, "toggle_copies", {}).values():
        for j in range(link.get("wall_height", 0)):
            taps[lvs.shift(link["receiver"], lvs.UP, j + 2)] = link["source"]
    for link in (*getattr(e, "clock_walls", {}).values(), *getattr(e, "external_links", {}).values()):
        p = lvs.shift(link["receiver"], lvs.UP, 2)
        for i in range(link["height"]):
            taps[lvs.shift(p, lvs.UP, i)] = link["source"]
    for reg in e.reg.values():
        if "observer" not in reg:
            continue
        p = lvs.shift(reg["observer"], lvs.UP)
        while e.kind(p) == lvs.WALL:
            taps[p] = reg["tap"]
            p = lvs.shift(p, lvs.UP)
    return taps


def rail_sources(e, p):
    """Drivers of a single bounded track, including in-line observers."""
    drivers = set(e.power(p))
    directions = ("east", "west") if e.prop(p, "shape") == "east_west" else ("north", "south")
    for side in directions:
        q = p
        for _ in range(8):
            q = lvs.shift(q, lvs.SIDE[side])
            if e.kind(q) != lvs.RAIL:
                break
            drivers.update(e.power(q))
    return tuple(sorted(drivers))


def passive_levels(e, values):
    for link in getattr(e, "clock_walls", {}).values():
        values[link["source"]] = values[link["launch"]]
    for reader, link in getattr(e, "external_links", {}).items():
        level = values.get(link["contact"], 0)
        values[link["source"]] = values[reader] = level
        for q in link["path"]:
            values[q] = level
    for receiver, (lamp, _) in e.rec.items():
        values[lamp] = values[receiver]
    for reg in e.reg.values():
        if "tap" in reg:
            values[reg["tap"]] = values[reg["slave"]]
    for p, tap in wall_taps(e).items():
        values[p] = values[tap]
    for p in e.rails:
        values[p] = int(any(values.get(q, 0) for q in rail_sources(e, p)))


def encode(layout, active):
    """Bits follow layout.json order, including supports. They are not node indices."""
    cells = layout["blocks"]
    bits = bytearray((len(cells) + 7) // 8)
    for i, row in enumerate(cells):
        if tuple(row[:3]) in active:
            bits[i // 8] |= 1 << (i % 8)
    return dict(blocks=len(cells), high=base64.b64encode(bits).decode("ascii"))


def overlay(layout, positions, values, graph):
    """Only physical contacts get levels. Synthetic memory next-state nodes can
    share coordinates with the stored Q and must not overwrite the actual bit.
    """
    if layout.get("format") in ("weave/2", "weave/3") and len(layout["blocks"]) <= 100_000:
        e = lvs.Extractor(layout)
        checked = e.extract()
        if layout.get("sram") or layout.get("memories"):
            from .memory_ticks import bind

            bind(e, checked.stats)
        high = {k: int(values[v]) for k, v in graph.inputs.items()}
        state = {k: int(values[v]) for k, v in graph.state.items()}
        signals = settled(e, high, state)
        passive_levels(e, signals)
        return encode(layout, {p for p, v in signals.items() if v})
    by_position = {}
    for key, pos in positions.items():
        if key.isdecimal() and int(key) in values and isinstance(pos, list) and len(pos) == 3:
            by_position.setdefault(tuple(pos), bool(values[int(key)]))
    for node in (*graph.state.values(), *graph.outputs.values(), *graph.inputs.values()):
        if (pos := positions.get(str(abs(node)))) is not None:
            by_position[tuple(pos)] = bool(values[abs(node)]) ^ (node < 0)
    active = {q for q, on in by_position.items() if on}
    for name, reg in layout.get("registers", {}).items():
        if name in graph.state and values[graph.state[name]]:
            for key in ("slave", "q"):
                if key in reg:
                    active.add(tuple(reg[key]))
    # The receiver is a holding bulb. A wall conveys the state of its
    # actuator, whereas an observer shaft only pulses on a transition.
    for event in layout.get("events", []):
        if event.get("kind") not in ("wall", "column", "rail"):
            continue
        if (
            tuple(event.get("destination", ())) in active
            or tuple(event.get("source", ())) in active
        ):
            if "receiver" not in event or "source" not in event:
                continue
            x, y, z = event["receiver"]
            active.add((x, y, z))
            active.add(tuple(event["source"]))
            if event["kind"] == "wall":
                for h in range(max(y + 2, -64), min(event["source"][1] + 1, 320)):
                    active.add((x, h, z))
    return encode(layout, active)
