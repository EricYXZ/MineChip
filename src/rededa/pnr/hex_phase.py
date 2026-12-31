"""Match real registered address arrivals at each row's last voltage tap."""

from __future__ import annotations

from collections import Counter
from . import program_rom
from ..verify import lvs


def plan(layout, blocks):
    """Use only existing, unshared horizontal legs upstream of the decoder."""
    info = layout["program_rom"]
    shape = program_rom.Shape.pins(info)
    e = lvs.Extractor(layout, blocks)
    e.extract()
    probes = tuple(map(tuple, info["address_probes"]))
    if (len(probes) != shape.address_bits or
            probes != tuple((info["x"] + 1, info["y"], z) for z in info["address_z"])):
        raise ValueError("incomplete or displaced power-on address aperture")
    loads = Counter(pin for pins in e.inputs_by_device.values() for pin in pins)
    arrival = [e.arr[p] for p in probes]
    delta = [(p[2] - probes[0][2]) // 2 for p in probes]
    horizon = max(t - d for t, d in zip(arrival, delta, strict=True))
    required = [horizon + d - t for d, t in zip(delta, arrival, strict=True)]
    edits = {}
    for i, (point, amount) in enumerate(zip(probes, required, strict=True)):
        p = point
        while amount:
            if (e.kind(p) != "repeater" or p in e.locks or p in edits or p[1] != info["y"]
                    or p[0] <= info["x"] or (p != point and loads[p] != 1)):
                raise ValueError(f"address bit {i} needs {amount} more RT on its private inlet")
            before = e.delay[p]
            step = min(amount, 4 - before)
            if step:
                edits[p] = before + step
                amount -= step
            if amount:
                drivers = e.inputs_by_device[p]
                if len(drivers) != 1:
                    raise ValueError("branched address phase adjustment")
                p, = drivers
    return edits, tuple(arrival), tuple(horizon + d for d in delta)


def apply(chip):
    """Reject a partial match. Re-extract every state and physical timing cut."""
    layout, blocks = vars(chip), chip.blocks
    edits, arrival, expected = plan(layout, blocks)
    candidate = blocks.copy()
    for p, delay in edits.items():
        raw = blocks[p]
        old = raw.partition("delay=")[2][:1]
        if old not in ("1", "2", "3"):
            raise ValueError("missing or saturated physical inlet")
        candidate[p] = raw.replace("delay=" + old, "delay=" + str(delay))
    e = lvs.Extractor(layout, candidate)
    e.extract()
    found = tuple(e.arr[tuple(p)] for p in chip.program_rom["address_probes"])
    if found != expected:
        raise ValueError("physical decoder phase differs after re-extraction")
    for p in edits:
        blocks[p] = candidate[p]
    return dict(before_rt=list(arrival), after_rt=list(found),
                changed_repeaters=len(edits), extra_devices=0)
