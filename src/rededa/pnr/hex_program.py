"""A nibble-wide editable ROM column on the registered program grid.

The decoder drives an active-high torch per word and nibble. A subtractor
uses its 0/15 rear input as both the row mask and the source for the digit.
Its side receives a static difference of two *stable* containers. Alternating
the injection side preserves the original two-block pitch between words.
"""

from __future__ import annotations

from . import program_rom

FORMAT = "minechip/hex-program-1"
ADC_SPAN = 20


def reference(digit):
    """Encode the complement without using the transient compost level 7."""
    if type(digit) is not int or not 0 <= digit < 16:
        raise ValueError("expected an unsigned nibble")
    q = 15 - digit
    high = 15 if q > 8 else 8 if q == 7 else q
    return high, high - q


def _raw(value):
    return "redstone_block" if value == 15 else f"composter[level={value}]"


def _columns(info):
    """Bind logical columns once. Reject omitted, aliased or permuted lanes."""
    shape = program_rom.Shape.pins(info)
    meta = info.get("hex")
    if meta is None:
        return (), 0
    if meta.get("format") != FORMAT or len(meta["channels"]) != shape.width // 4:
        raise ValueError("incomplete Hex ROM")
    lanes = meta["channels"]
    for i, lane in enumerate(lanes):
        if (lane["bits"] != list(range(4 * i, 4 * i + 4)) or len(lane["rows"]) != shape.depth):
            raise ValueError("invalid Hex ROM column binding")
    return lanes, 4 * len(lanes)


def contacts(info):
    """Yield actual editable locations in row order, including binary tails."""
    shape = program_rom.Shape.pins(info)
    lanes, start = _columns(info)
    for row in range(shape.depth):
        for lane in lanes:
            cell = lane["rows"][row]
            for key in ("hi", "lo"):
                yield row, lane["bits"][0], tuple(cell[key])
        for bit in range(start, shape.width):
            yield row, bit, (info["x"] - 2 * (row + 1), info["y"] + 5, info["data_z"][bit])


def edits(info, words):
    """Generate exactly the physical reference and torch changes for a reflash."""
    image = program_rom.Shape.pins(info).validate(words)
    _, start = _columns(info)
    low = False
    for row, bit, point in contacts(info):
        if bit < start:
            yield point, _raw(reference((image[row] >> bit) & 15)[low])
            low = not low
        else:
            yield point, "redstone_torch" if image[row] >> bit & 1 else "air"


def paint(blocks, info, words):
    """Fill static reference pairs. Binary tail contacts use the ordinary painter."""
    for point, state in edits(info, words):
        if state in ("air", "redstone_torch"):
            continue
        if blocks.get(point) != "composter[level=0]":
            raise ValueError("expected a populated all-ones Hex timing template")
        blocks[point] = state


def _aligned_rows(x, y, data, depth):
    """The alternating injection sides differ by two decoder repeaters.

    Delay the early side after its last address tap. Once the strength
    contacts end, restore pairwise equality before the binary tail.
    """
    last = len(data) // 4 * 4
    for i in range(depth):
        if i % 2 == 0 or last < len(data):
            yield x - 2 * (i + 1), y + 4, data[0 if i % 2 == 0 else last] - 1


def make(words, *, x, y, address_z, data_z, partial=False, balanced=False, folded=False):
    """Emit the real decoder, nibble channels and any ungrouped binary tail."""
    address, data = program_rom._geometry(x, y, address_z, data_z)
    shape = program_rom.Shape(len(address), len(data))
    if shape.width < 4 or any(b - a != 2 for a, b in zip(data, data[1:])):
        raise ValueError("Hex ROM requires a complete four-bit group at pitch two")
    image = shape.validate(words)
    blocks, inputs, outputs, lanes = [], [], [], []
    if folded:
        if not balanced or partial:
            raise ValueError("folded receiver requires a complete aligned channel")
        from . import hex_adc_folded as converter
        adc_span = converter.SPAN
    elif balanced:
        from . import hex_adc_balanced as converter
        adc_span = converter.SPAN
    else:
        from . import hex_adc as converter
        adc_span = ADC_SPAN
    bus_end = shape.span - (2 if folded else 0)
    span = bus_end + (0 if partial else adc_span)
    occupied = set()

    def place(point, raw, tag, role):
        position = tuple(point)
        if position in occupied:
            raise ValueError(f"overlapping Hex ROM contact {position}")
        occupied.add(position)
        blocks.append([*point, raw, tag, role])
        return list(point)

    def put(u, h, z, raw, tag, role):
        return place((x - u, y + h, z), raw, tag, role)

    def west(u, h, z, tag, role="x"):
        put(u, h - 1, z, "cyan_stained_glass", tag, role)
        return put(u, h, z, "repeater[delay=1,facing=east]", tag, role)

    def comparator(u, z, facing, tag, mode="compare"):
        put(u, 5, z, "blue_stained_glass", tag, "x")
        return put(u, 6, z, f"comparator[mode={mode},facing={facing}]", tag, "gate")

    last = shape.width // 4 * 4
    program_rom.decoder(address, lambda row: data[-1] if last < len(data)
                        else data[last - 4] + 4 * (row % 2), put, west, inputs)
    if balanced:
        changes = set(_aligned_rows(x, y, data, shape.depth))
        for row in blocks:
            if tuple(row[:3]) in changes:
                if row[3] != "repeater[delay=1,facing=north]":
                    raise ValueError("invalid row phase contact")
                row[3] = "repeater[delay=3,facing=north]"
                changes.remove(tuple(row[:3]))
        if changes:
            raise ValueError("missing row phase contacts")
    for bit in range(0, last, 4):
        z = data[bit] + 2
        tag = f"ROM.bus[{bit // 4}]"
        put(0, 6, z, "black_terracotta", tag, "x")
        rows = []
        for row, word in enumerate(image):
            u = 2 * (row + 1)
            side = 1 if row % 2 else -1
            facing = "south" if side > 0 else "north"
            cell = f"ROM.digit[{row}][{bit // 4}]"
            high, low = reference((word >> bit) & 15)
            select = put(u, 5, z + 2 * side, "redstone_torch", cell, "gate")
            put(u, 6, z + 2 * side, "lime_concrete", cell, "join")
            mask = comparator(u, z + side, facing, cell, "subtract")
            comparator(u - 1, z + side, "east", cell, "subtract")
            hi = put(u - 2, 6, z + side, _raw(high), cell, "gate")
            comparator(u - 1, z + 2 * side, facing, cell)
            lo = put(u - 1, 6, z + 3 * side, _raw(low), cell, "gate")
            comparator(u - 1, z, "east", tag)
            put(u, 6, z, "light_blue_concrete", tag, "x")
            rows.append(dict(select=select, mask=mask, hi=hi, lo=lo))
        if folded:
            # The last ordinary merge already carries the selected digit.
            # Let its two real driven faces feed the equal-delay branches.
            bus = [x - bus_end, y + 6, z]
        else:
            comparator(shape.span - 1, z, "east", tag)
            bus = put(shape.span, 6, z, "light_blue_concrete", tag, "x")
        lane = dict(bits=list(range(bit, bit + 4)), rows=rows, bus=bus)
        if not partial:
            adc = converter.build(tuple(bus))
            if adc.span != adc_span or adc.pitch != 8:
                raise ValueError("ADC occupied a different track allocation")
            for pos, raw in adc.blocks.items():
                place(pos, raw, tag, "output" if pos in adc.out else "gate")
            outputs.extend(map(list, adc.outputs))
            lane.update(adc=list(map(list, adc.adc)), out=list(map(list, adc.out)))
        lanes.append(lane)
    for bit in range(last, shape.width):
        z = data[bit]
        tag = f"ROM.data[{bit}]"
        put(0, 6, z, "black_terracotta", tag, "x")
        for u in range(2, span + 1, 2):
            west(u - 1, 6, z, tag, "output" if u == span else "x")
            material = "yellow_concrete"
            if u < shape.span:
                if image[u // 2 - 1] >> bit & 1:
                    put(u, 5, z, "redstone_torch", tag, "gate")
                else:
                    material = "cyan_concrete" if bit % 8 else "light_blue_concrete"
            node = put(u, 6, z, material, tag, "output" if u == span else "x")
        outputs.append(node)
    low, high = [x - span, y, address[0]], [x, y + 6, data[-1]]
    if any(not all(a <= p <= b for p, a, b in zip(pt, low, high))
           for pt in occupied):
        raise ValueError("Hex channel exceeds the allocated instruction plane")
    details = dict(format=FORMAT, channels=lanes)
    if balanced:
        details["receiver"] = "balanced22" if folded else "balanced"
    return dict(blocks=blocks, inputs=inputs, outputs=outputs, low=low, high=high,
                size=[span + 1, 7, data[-1] - address[0] + 1],
                hex=details)


def decode(blocks, info):
    """Read the installed physical image without using the emitter or its tags.

    The independent decoder and the voltage graph meet at real torches.
    Check every tapped conductor, support, bit order and terminal. An edit
    to a canonical reference pair must survive even for a zero word.
    """
    from ..verify import hybrid_rom

    x, y = info["x"], info["y"]
    address, data = program_rom._geometry(x, y, info["address_z"], info["data_z"], translated=True)
    shape = program_rom.Shape.pins(info)
    lanes, start = _columns(info)
    if not lanes or any(b - a != 2 for a, b in zip(data, data[1:])):
        raise ValueError("invalid strength channel allocation")
    low, high = (x - shape.span, y, address[0]), (x, y + 6, data[-1])
    holes = program_rom._feedthroughs(blocks, x, y, address[0], data[-1], shape.span)
    delayed = set(_aligned_rows(x, y, data, shape.depth)) if shape.balanced else set()
    local = {}
    for p, raw in blocks.items():
        a, h, z = p
        if (x - shape.span <= a <= x and y <= h <= y + 6 and address[0] <= z <= data[-1]
                and p not in holes):
            kind, props = program_rom._parts(raw)
            if kind in ("air", "cave_air", "void_air"):
                continue
            if p in delayed:
                if kind != "repeater" or props.get("delay") != "3":
                    raise ValueError(f"invalid row phase at {p}")
                local[p] = program_rom._component(raw.replace("delay=3", "delay=1"))
            elif kind in ("composter", "comparator"):
                local[p] = kind
            else:
                local[p] = program_rom._component(raw)
    program_rom._isolation(blocks, local, low, high)
    socket = hybrid_rom.inspect({"program_rom": info}, blocks)
    program_rom._read_decoder(local, x, y, address, shape.depth,
                              lambda i: data[-1] if start < shape.width
                              else data[start - 4] + 4 * (i % 2))

    def consume(p, *allowed):
        actual = local.pop(p, None)
        if actual not in allowed:
            raise ValueError(f"invalid physical ROM contact at {p}, got {actual!r}")

    # All selector, collector and correction devices must be in the cone
    # of the real output pins. Keep unrelated solids out of the read tile.
    for p, (kind, _, _, _) in socket.eq.items():
        a, h, z = p
        if p not in local or h not in (y + 5, y + 6):
            raise ValueError(f"unexpected source outside Hex tile at {p}")
        if kind in ("compare", "subtract", "repeater"):
            consume((a, h - 1, z), "blue_stained_glass", "light_blue_stained_glass")
        local.pop(p)
    for lane in socket.channels:
        for bit, p in zip(lane.bits, lane.out, strict=True):
            if p != (x - shape.span + 1, y + 6, data[bit]):
                raise ValueError("displaced binary receiver")
            consume((p[0] - 1, p[1], p[2]), "cyan_concrete")
    words = list(socket.words)
    for bit in range(start, shape.width):
        z = data[bit]
        consume((x, y + 6, z), "black_terracotta")
        for u in range(2, shape.span + 1, 2):
            a = x - u
            consume((a + 1, y + 6, z), "repeater/east")
            consume((a + 1, y + 5, z), "cyan_stained_glass")
            consume((a, y + 6, z), "yellow_concrete", "cyan_concrete", "light_blue_concrete")
            tap = (a, y + 5, z)
            if u <= 2 * shape.depth and tap in local:
                consume(tap, "redstone_torch")
                words[u // 2 - 1] |= 1 << bit
    if local:
        raise ValueError(f"unaccounted contact in mixed ROM at {next(iter(local))}")
    return tuple(words)
