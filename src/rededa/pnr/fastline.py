"""Long external inputs with a fixed physical pin-to-launch distance."""

from __future__ import annotations

from ..clocktree import EAST, pad


def tracks(span):
    """Keep at least two and at most nine rails in every straight segment."""
    # End contacts consume three blocks. Each segment also needs a sensor
    # and a strongly powered block shared with the following segment.
    count = (span - 3 + 10) // 11
    width, extra = divmod(span - 3 - count * 2, count)
    return [width + (i < extra) for i in range(count)]


def route(chip, root, name, span):
    """Every source edge produces a 2 GT pulse in the internal segments.

    Only the final receiver holds a level. No data fanout is permitted until
    after its comparator, so a downstream circuit never sees the pulses.
    """
    end, y, z = root
    x = end - span
    lever = x, y, z
    socket = x + 1, y, z
    chip.put(lever, "lever[face=wall,facing=west]")
    pad(chip, name, "input", lever, socket)
    chip.inputs[name] = lever
    for count in tracks(span):
        x += 1
        chip.solid((x, y, z), "input")
        for _ in range(count):
            x += 1
            chip.solid((x, y - 1, z), "support_io")
            chip.put((x, y, z), "powered_rail[shape=east_west]")
        x += 1
        chip.put((x, y, z), "observer[facing=west]")
    if x + 3 != end:
        raise ValueError("rail length does not reach the launch contact")
    bulb = x + 1, y, z
    chip.put(bulb, "waxed_copper_bulb")
    chip.diode((end - 1, y, z), EAST, "support_io", comparator=True)
    chip.events.append(dict(kind="rail", source=lever, destination=root, receiver=bulb))
