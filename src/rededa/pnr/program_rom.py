"""A socketed 64 x 32 program mask made of vanilla redstone components.

Address and data travel west, and word lines travel south. A word's six
decoder torches combine mismatches. Each programmed standing torch inverts
that mismatch line onto one of the 32 independent horizontal data tracks.
All intersections remain wired, including for a completely empty program.
"""

from __future__ import annotations

from functools import lru_cache


def _geometry(x, y, address_z, data_z, *, translated=False):
    if type(x) is not int or type(y) is not int or not -64 <= y <= 313:
        raise ValueError("program ROM requires integer origins and seven buildable levels")

    def tracks(raw, count, pitch):
        try:
            values = tuple(raw)
        except TypeError as exc:
            raise ValueError("program ROM requires two sequences of Z coordinates") from exc
        if (
            len(values) != count
            or any(type(v) is not int for v in values)
            or any(b - a < pitch or (b - a) % 2 for a, b in zip(values, values[1:]))
        ):
            raise ValueError(f"expected {count} increasing Z coordinates at even pitch >= {pitch}")
        return values

    address = tracks(address_z, 6, 6)
    data = tracks(data_z, 32, 2)
    if (address[0] - data[0]) % 2 or (not translated and address[0] % 2):
        raise ValueError("program ROM pins must lie on the same even Z grid before translation")
    if data[0] < address[-1] + 4:
        raise ValueError("program ROM data overlaps its decoder")
    return address, data


def decoder(address, row_end, put, west, inputs):
    """Shared 64-row mismatch decoder, independent of mask and data encoding."""
    for bit, base in enumerate(address):
        tag = f"ROM.addr[{bit}]"
        inputs.append(put(0, 0, base, "lime_concrete", tag, "input"))
        put(0, 1, base, "redstone_torch", tag, "gate")
        put(0, 0, base + 1, "redstone_wall_torch[facing=south]", tag, "gate")
        put(0, 1, base + 1, "yellow_concrete", tag, "gate")
        put(0, 1, base + 2, "redstone_wall_torch[facing=south]", tag, "gate")
        for polarity in (0, 1):
            z = base + 2 * polarity
            material = "light_blue_concrete" if polarity else "cyan_concrete"
            # Last decoded row with this address bit low is 63 - 2**bit.
            final = 128 if polarity else 128 - (2 << bit)
            put(0, 2, z, material, tag, "x")
            for u in range(2, final + 1, 2):
                west(u - 1, 2, z, tag)
                put(u, 2, z, material, tag, "x")

    for row in range(64):
        u = 2 * (row + 1)
        tag = f"ROM.row[{row}]"
        taps = {z + 2 * ((row >> bit) & 1) for bit, z in enumerate(address)}
        for z in range(min(taps), row_end(row) + 1):
            if z in taps:
                put(u, 3, z, "redstone_torch", tag, "join")
                put(u, 4, z, "orange_concrete", tag, "join")
            elif z % 2:
                put(u, 3, z, "blue_stained_glass", tag, "z")
                put(u, 4, z, "repeater[delay=1,facing=north]", tag, "z")
            else:
                put(u, 4, z, "blue_concrete", tag, "z")


def make(words, *, x, y, address_z, data_z):
    """Build a bare tile. Socket lists are ordered by bit, with LSB first."""
    address, data = _geometry(x, y, address_z, data_z)
    try:
        image = tuple(words)
    except TypeError as exc:
        raise ValueError("expected 64 program words") from exc
    if len(image) != 64 or any(type(w) is not int or not 0 <= w < 2**32 for w in image):
        raise ValueError("expected 64 unsigned 32-bit program words")
    blocks, inputs, outputs = [], [], []

    def put(u, h, z, block, tag, role):
        site = [x - u, y + h, z]
        blocks.append([*site, block, tag, role])
        return site

    def west(u, h, z, tag, role="x"):
        put(u, h - 1, z, "cyan_stained_glass", tag, role)
        put(u, h, z, "repeater[delay=1,facing=east]", tag, role)

    decoder(address, lambda row: data[-1], put, west, inputs)

    for bit, z in enumerate(data):
        tag = f"ROM.data[{bit}]"
        # An off source ahead of the first contact keeps a blank bit line
        # legal and lets a player program any site without moving a track.
        put(0, 6, z, "black_terracotta", tag, "x")
        for row, word in enumerate(image):
            u = 2 * (row + 1)
            west(u - 1, 6, z, tag)
            if word >> bit & 1:
                put(u, 5, z, "redstone_torch", tag, "gate")
                material = "yellow_concrete"
            else:
                material = "cyan_concrete" if bit % 8 else "light_blue_concrete"
            put(u, 6, z, material, tag, "x")
        west(129, 6, z, tag, "output")
        outputs.append(put(130, 6, z, "yellow_concrete", tag, "output"))

    return dict(
        blocks=blocks,
        inputs=inputs,
        outputs=outputs,
        low=[x - 130, y, address[0]],
        high=[x, y + 6, data[-1]],
        size=[131, 7, data[-1] - address[0] + 1],
    )


@lru_cache(maxsize=256)
def _parts(raw):
    name, sep, tail = raw.removeprefix("minecraft:").partition("[")
    props = {}
    if sep:
        if not tail.endswith("]"):
            raise ValueError("malformed program ROM block state")
        for field in tail[:-1].split(","):
            key, equals, value = field.partition("=")
            if not equals or not key or not value or key in props:
                raise ValueError("malformed or duplicate program ROM property")
            props[key] = value
    return name, props


@lru_cache(maxsize=256)
def _component(raw):
    """Project quiescent Java states onto the physical (unpowered) topology."""
    name, props = _parts(raw)
    if "/" in name or ":" in name:
        raise ValueError(f"unsupported program ROM block {name!r}")
    if name == "repeater":
        if (
            props.keys() - {"delay", "facing", "locked", "powered"}
            or props.get("delay", "1") != "1"
            or props.get("locked", "false") != "false"
            or props.get("powered", "false") not in ("true", "false")
        ):
            raise ValueError("invalid, locked or retimed program ROM repeater")
        return "repeater/" + props.get("facing", "north")
    if name in ("redstone_torch", "redstone_wall_torch"):
        allowed = {"lit"} if name == "redstone_torch" else {"facing", "lit"}
        if props.keys() - allowed or props.get("lit", "true") not in ("true", "false"):
            raise ValueError("invalid program ROM torch")
        if name == "redstone_wall_torch":
            return name + "/" + props.get("facing", "north")
    elif props:
        raise ValueError(f"unexpected program ROM component {raw!r}")
    return name


def _incoming(raw, side):
    """Can the component just outside this face drive a terminal inside it?"""
    if not isinstance(raw, str):
        raise ValueError("invalid neighboring block state")
    kind, props = _parts(raw)
    if kind in ("repeater", "comparator", "observer"):
        default = "south" if kind == "observer" else "north"
        return props.get("facing", default) == side
    if kind in ("redstone_torch", "redstone_wall_torch"):
        return side == "down"
    if kind == "lever":
        face = props.get("face", "wall")
        if face == "wall":
            return props.get("facing", "north") == side
        return (face, side) in (("floor", "up"), ("ceiling", "down"))
    return kind in ("redstone_wire", "redstone_block")


def _isolation(blocks, local, low, high):
    """Support bare sockets, external fixtures and the integrated CPU routes.

    Only the six lime sockets may receive power across a tile face. Adjacent
    diodes pointing away from the tile are unrelated to this check.
    """
    for (a, b, c), name in local.items():
        if not (name.endswith(("_concrete", "_terracotta")) or name.startswith("repeater/")):
            continue
        outside = []
        if a == low[0]:
            outside.append(((a - 1, b, c), "west"))
        if a == high[0]:
            outside.append(((a + 1, b, c), "east"))
        if b == low[1]:
            outside.append(((a, b - 1, c), "down"))
        if b == high[1]:
            outside.append(((a, b + 1, c), "up"))
        if c == low[2]:
            outside.append(((a, b, c - 1), "north"))
        if c == high[2]:
            outside.append(((a, b, c + 1), "south"))
        feeds = [p for p, side in outside if p in blocks and _incoming(blocks[p], side)]
        if feeds and (name != "lime_concrete" or len(feeds) != 1):
            raise ValueError(f"program ROM external short at {(a, b, c)} from {feeds}")


def decode(blocks, *, x, y, address_z, data_z):
    """Recover 64 words from coordinates and vanilla states alone.

    This reader does not call make() or consult cell tags, bit counts or a
    program image. It checks all contacts and insulating supports, evaluates
    the physical decoder for all input codes, then reads the standing mask
    torches. A valid torch edit changes the result regardless of block color.
    """
    address, data = _geometry(x, y, address_z, data_z, translated=True)
    if not hasattr(blocks, "items") or not hasattr(blocks, "get"):
        raise ValueError("program ROM readback requires a coordinate-to-state mapping")
    local = {}
    for pos, state in blocks.items():
        if not isinstance(pos, tuple) or len(pos) != 3:
            raise ValueError("expected XYZ block coordinates")
        a, b, c = pos
        if type(a) is not int or type(b) is not int or type(c) is not int:
            raise ValueError("expected integer block coordinates")
        if x - 130 <= a <= x and y <= b <= y + 6 and address[0] <= c <= data[-1]:
            if not isinstance(state, str):
                raise ValueError("invalid program ROM coordinate or block state")
            kind = _component(state)
            if kind not in ("air", "cave_air", "void_air"):
                local[pos] = kind
    _isolation(blocks, local, (x - 130, y, address[0]), (x, y + 6, data[-1]))

    def require(a, height, z, *allowed):
        pos = a, y + height, z
        kind = local.pop(pos, None)
        if kind not in allowed:
            raise ValueError(f"program ROM at {pos}: expected {allowed}, found {kind!r}")

    def west(a, height, z):
        require(a, height, z, "repeater/east")
        require(a, height - 1, z, "cyan_stained_glass")

    # Lane i in this truth table is the settled response to input address i.
    full = (1 << 64) - 1
    signals = {}
    for bit, z in enumerate(address):
        require(x, 0, z, "lime_concrete")
        require(x, 1, z, "redstone_torch")
        require(x, 0, z + 1, "redstone_wall_torch/south")
        require(x, 1, z + 1, "yellow_concrete")
        require(x, 1, z + 2, "redstone_wall_torch/south")
        high = sum(1 << i for i in range(64) if i >> bit & 1)
        signals[z], signals[z + 2] = full ^ high, high

    # Discover the decoder taps from each standing torch. The truth table
    # must select one unique physical row at exactly its own address.
    limits = {}
    for row in range(64):
        a = x - 2 * (row + 1)
        taps = {z for z in signals if local.get((a, y + 3, z)) == "redstone_torch"}
        if len(taps) != 6:
            raise ValueError(f"program ROM decoder row {row} does not have six taps")
        mismatch = 0
        for z in taps:
            require(a, 3, z, "redstone_torch")
            mismatch |= full ^ signals[z]
            limits[z] = a
        if full ^ mismatch != 1 << row:
            raise ValueError(f"program ROM decoder selects the wrong row {row}")
        start = min(taps)
        for z in range(data[-1], start - 1, -2):
            require(a, 4, z, "orange_concrete" if z in taps else "blue_concrete")
            if z > start:
                require(a, 4, z - 1, "repeater/north")
                require(a, 3, z - 1, "blue_stained_glass")
    for z in signals:
        # Follow a track from its last observed consumer back to the source.
        for a in range(limits[z], x + 1, 2):
            require(a, 2, z, "cyan_concrete", "light_blue_concrete")
            if a != x:
                west(a + 1, 2, z)

    words = [0] * 64
    for bit, z in enumerate(data):
        require(x - 130, 6, z, "yellow_concrete")
        west(x - 129, 6, z)
        for a in range(x - 128, x, 2):
            require(a, 6, z, "yellow_concrete", "light_blue_concrete", "cyan_concrete")
            if (a, y + 5, z) in local:
                require(a, 5, z, "redstone_torch")
                words[(x - a) // 2 - 1] |= 1 << bit
            west(a + 1, 6, z)
        require(x, 6, z, "black_terracotta")
    if local:
        raise ValueError(f"unexpected block inside program ROM at {next(iter(local))}")
    return tuple(words)
