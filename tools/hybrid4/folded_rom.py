"""Isolated 22-block balanced ADC, anchored at the last voltage collector.

Here the row count, edit locations, active-low decoder and strength masks
are the released ones. Only the two-block post-collector tail is reclaimed.
Each digit uses an outer analog path and a U-shaped threshold leg, both
six redstone ticks to the subtractor. The first nibble shares no constants
or signal contacts with its neighbours.
"""

from __future__ import annotations

from rededa.pnr.hex_adc_folded import RECEIVER, SPAN, build


def make(words, *, x, y, address_z, data_z):
    """Build a physical prototype from a real partial ROM without modifying it."""
    from rededa.pnr import hex_program

    rom = hex_program.make(
        words, x=x, y=y, address_z=address_z, data_z=data_z, partial=True, balanced=True
    )
    cells = {tuple(row[:3]): row for row in rom["blocks"]}
    tails = tuple(map(tuple, rom["outputs"]))
    if len(cells) != len(rom["blocks"]) or len(tails) != len(data_z) % 4:
        raise ValueError("not a disjoint partial ROM")
    rom["outputs"] = []
    for lane in rom["hex"]["channels"]:
        bx, by, bz = lane["bus"]
        for point, kind in (
            ((bx, by, bz), "light_blue_concrete"),
            ((bx + 1, by, bz), "comparator[mode=compare,facing=east]"),
            ((bx + 1, by - 1, bz), "blue_stained_glass"),
        ):
            if cells.pop(point)[3] != kind:
                raise ValueError(f"unexpected tail material at {point}")
        source = bx + 2, by, bz
        if cells[source][3] != "light_blue_concrete":
            raise ValueError("missing terminal merge")
        adc = build(source)
        tag = f"ROM.bus[{lane['bits'][0] // 4}]"
        for p, raw in adc.blocks.items():
            if p in cells:
                raise ValueError(f"folded ROM overlap at {p}")
            cells[p] = [*p, raw, tag, "output" if p in adc.out else "gate"]
        rom["outputs"].extend(map(list, adc.outputs))
        lane.update(bus=list(source), adc=list(map(list, adc.adc)), out=list(map(list, adc.out)))
    # A one-, two- or three-bit suffix remains a true physical binary rail.
    # It traverses the same real westward distance as the grouped channels.
    for ax, ay, az in tails:
        tag = cells[ax, ay, az][4]
        for p in ((ax, ay, az), (ax + 1, ay, az), (ax + 1, ay - 1, az)):
            cells[p][-1] = "x"
        for lead in range(2, SPAN, 2):
            tx = ax - lead
            role = "output" if lead == SPAN - 2 else "x"
            for p, raw in (
                ((tx + 1, ay - 1, az), "cyan_stained_glass"),
                ((tx + 1, ay, az), "repeater[delay=1,facing=east]"),
                ((tx, ay, az), "yellow_concrete"),
            ):
                if p in cells:
                    raise ValueError(f"binary tail collision at {p}")
                cells[p] = [*p, raw, tag, role]
        rom["outputs"].append([ax - SPAN + 2, ay, az])
    rom["hex"]["receiver"] = RECEIVER
    rom["blocks"] = list(cells.values())
    rom["low"][0] -= SPAN - 2
    rom["size"][0] += SPAN - 2
    if any(
        not all(a <= b <= c for a, b, c in zip(rom["low"], p, rom["high"], strict=True))
        for p in cells
    ):
        raise ValueError("folded geometry escaped the signed seven-layer plane")
    return rom
