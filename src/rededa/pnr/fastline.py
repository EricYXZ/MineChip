"""Level-restoring long lines leading to data launches or clock distribution."""

from __future__ import annotations

from ..clocktree import EAST, NORTH, SOUTH, pad, ring, straight


def tracks(span):
    """Keep at least two and at most nine rails in every straight segment."""
    # End contacts consume three blocks. Each segment also needs a sensor
    # and a strongly powered block shared with the following segment.
    count = (span - 3 + 10) // 11
    width, extra = divmod(span - 3 - count * 2, count)
    return [width + (i < extra) for i in range(count)]


def _chain(chip, root, name, span, *, step=False, board=False, internal=False, reverse=False):
    """Restore the level *before* any logic or clock fanout.

    All intermediate receivers carry edge pulses only. The last bulb stores
    the level of the external lever or oscillator root through a sustained high.
    """
    x, y, z = root
    dx, dz = NORTH if board else SOUTH if step else EAST
    if reverse:
        dx, dz = -dx, -dz
    role = "clock" if step else "input"
    support = "support_clock" if step else "support_io"
    face = "south" if board else "north" if step else "west"
    if reverse:
        face = "east"
    shape = "north_south" if step else "east_west"

    def point(i, h=0):
        return x + (i - span) * dx, y + h, z + (i - span) * dz

    source = point(0)
    if not board and not internal:
        chip.put(source, f"lever[face=wall,facing={face}]")
        if not step:
            pad(chip, name, "input", source, point(1))
        chip.inputs[name] = source
    i = 0
    for count in tracks(span):
        i += 1
        if not board or i > 1:
            chip.solid(point(i), role)
        for _ in range(count):
            i += 1
            chip.solid(point(i, -1), support)
            chip.put(point(i), f"powered_rail[shape={shape}]")
        i += 1
        chip.put(point(i), f"observer[facing={face}]")
    if i + 3 != span:
        raise ValueError("rail length does not reach the launch contact")
    bulb = point(i + 1)
    chip.put(bulb, "waxed_copper_bulb")
    chip.diode(point(span - 1), (dx, dz), support, comparator=True)
    chip.events.append(dict(kind="rail", source=source, destination=root, receiver=bulb))


def registered(chip, driver, name, span, *, reverse=False):
    """Connect a qualified monotone launch to its own isolated receiving contact."""
    x, y, z = driver
    socket = (x - span if reverse else x + span, y, z)
    _chain(chip, socket, name, span, internal=True, reverse=reverse)
    return socket


def broadcast(chip, name, root, span):
    """Two opposite-polarity repeaters reject short glitches before a reset fanout."""
    from ..layout import TORCH

    x, y, z = root
    x -= span
    lever = x - 6, y - 4, z
    chip.lever(name, lever)
    chip.solid((x - 5, y - 4, z), "input")
    chip.diode((x - 4, y - 4, z), EAST, "support_clock", delay=2)
    for a, b in ((x - 3, y - 4), (x - 1, y - 2)):
        chip.solid((a, b, z), "clock")
        chip.put((a, b + 1, z), TORCH)
        chip.solid((a, b + 2, z), "clock")
    chip.diode((x - 2, y - 2, z), EAST, "support_clock", delay=4)
    chip.diode((x, y, z), EAST, "support_clock")
    registered(chip, (x, y, z), name, span)
    return lever


def data_offset(clock, span):
    """Expose short data links beyond a ten-block-wide wall-return bank.

    Seven to nine blocks cannot put the lever on the outer face with the
    pickup at x=0. Move the pickup west and buffer the remaining short hop.
    """
    return 12 - span if clock and span is not None and span < 10 else 0


def route(chip, root, name, span):
    _chain(chip, root, name, span)


def clock(chip, root, span, line):
    """A split is legal only at the original perimeter fork, south of the receiver."""
    if line == "rail":
        _chain(chip, root, chip.clock, span, step=True)
        return
    x, y, z = root
    lever = x, y, z - span
    socket = x, y, z - span + 1
    chip.inputs[chip.clock] = lever
    chip.put(lever, "lever[face=wall,facing=north]")
    chip.solid(socket, "clock")
    straight(chip, socket, root)


def remote_ring(chip, x, y, z, west, span, line):
    """Keep the ring intact. Move only its root away from the balanced tree."""
    origin = x, y, z + span - 1
    ring(chip, *origin, west, chip.half_rt)
    chip.oscillator["clock_link"] = dict(span=span, line=line)
    landing = x, y, z
    chip.solid(landing, "clock")
    if line == "rail":
        _chain(chip, landing, chip.clock, span, step=True, board=True)
    else:
        straight(chip, origin, landing)
