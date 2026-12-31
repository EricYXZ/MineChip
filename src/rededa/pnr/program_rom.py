"""Dimensioned, editable masks built from vanilla redstone components.

Address and data travel west. Word lines travel south. Each address code
has a physical row and each data bit has an independent horizontal track.
All intersections remain wired, even for a completely empty program.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Shape:
    """Electrical footprint and exact byte encoding of a single mask socket."""

    address_bits: int
    width: int
    strength: bool = False
    balanced: bool = False
    folded: bool = False

    def __post_init__(self):
        if (any(type(flag) is not bool for flag in (self.strength, self.balanced, self.folded))
                or self.balanced and not self.strength or self.folded and not self.balanced):
            raise ValueError("invalid digital/strength receiver contract")
        if (type(self.address_bits) is not int or type(self.width) is not int
                or not 1 <= self.address_bits <= 16 or not 1 <= self.width
                or self.depth * self.width > 1 << 20):
            raise ValueError("mask size exceeds the physical socket resource limit")

    @classmethod
    def pins(cls, info):
        if "hex" in info and type(info["hex"]) is not dict:
            raise ValueError("invalid physical ROM encoding")
        profile = info.get("hex", {}).get("receiver", "compact")
        if profile not in ("compact", "balanced", "balanced22"):
            raise ValueError("unknown physical ROM receiver")
        return cls(len(info["address_z"]), len(info["data_z"]), "hex" in info,
                   profile != "compact", profile == "balanced22")

    @classmethod
    def circuit(cls, program):
        address = program["address"] if "address" in program else program["projected_address"]
        return cls(len(address), len(program["data"]), "hex" in program,
                   program.get("balanced", False), program.get("folded", False))

    @property
    def depth(self):
        return 1 << self.address_bits

    @property
    def span(self):
        if self.folded:
            from .hex_adc_folded import SPAN
            return 2 * self.depth + SPAN
        if self.balanced:
            from .hex_adc_balanced import SPAN
            return 2 * (self.depth + 1) + SPAN
        if self.strength:
            from .hex_program import ADC_SPAN
            return 2 * (self.depth + 1) + ADC_SPAN
        return 2 * (self.depth + 1)

    @property
    def lift_span(self):
        return self.span + 6

    @property
    def turns(self):
        return 2 * (self.address_bits + 1)

    @property
    def contacts(self):
        return self.depth * self.width

    @property
    def digits(self):
        return (self.width + 3) // 4

    @property
    def word_bytes(self):
        return (self.width + 7) // 8

    @property
    def data_rows(self):
        # The first data track is four blocks south of the last decoder lane.
        start = 3 * self.address_bits - 2
        return range(start, start + self.width)

    def validate(self, words):
        message = f"expected {self.depth} unsigned {self.width}-bit program words"
        try:
            image = tuple(words)
        except TypeError as exc:
            raise ValueError(message) from exc
        if len(image) != self.depth or any(type(w) is not int or not 0 <= w < 1 << self.width
                                           for w in image):
            raise ValueError(message)
        return image

    def hex(self, words):
        return "".join(f"{w:0{self.digits}x}\n" for w in self.validate(words)).encode("ascii")

    def binary(self, words):
        return b"".join(w.to_bytes(self.word_bytes, "little") for w in self.validate(words))


def _geometry(x, y, address_z, data_z, *, translated=False):
    if type(x) is not int or type(y) is not int or not -64 <= y <= 313:
        raise ValueError("program ROM requires integer origins and seven buildable levels")

    def tracks(raw, pitch):
        try:
            values = tuple(raw)
        except TypeError as exc:
            raise ValueError("program ROM requires two sequences of Z coordinates") from exc
        if (
            not values
            or any(type(v) is not int for v in values)
            or any(b - a < pitch or (b - a) % 2 for a, b in zip(values, values[1:]))
        ):
            raise ValueError(f"expected increasing Z coordinates at even pitch >= {pitch}")
        return values

    address = tracks(address_z, 6)
    data = tracks(data_z, 2)
    Shape(len(address), len(data))
    if (address[0] - data[0]) % 2 or (not translated and address[0] % 2):
        raise ValueError("program ROM pins must lie on the same even Z grid before translation")
    if data[0] < address[-1] + 4:
        raise ValueError("program ROM data overlaps its decoder")
    return address, data


def decoder(address, row_end, put, west, inputs):
    """Emit both polarities of each tapped address wire."""
    depth = 1 << len(address)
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
            final = 2 * depth if polarity else 2 * depth - (2 << bit)
            put(0, 2, z, material, tag, "x")
            for u in range(2, final + 1, 2):
                west(u - 1, 2, z, tag)
                put(u, 2, z, material, tag, "x")

    for row in range(depth):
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
    shape = Shape(len(address), len(data))
    image = shape.validate(words)
    span = shape.span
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
        west(span - 1, 6, z, tag, "output")
        outputs.append(put(span, 6, z, "yellow_concrete", tag, "output"))

    return dict(
        blocks=blocks,
        inputs=inputs,
        outputs=outputs,
        low=[x - span, y, address[0]],
        high=[x, y + 6, data[-1]],
        size=[span + 1, 7, data[-1] - address[0] + 1],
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

    Only the lime sockets may receive power across a tile face. Adjacent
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


def _feedthroughs(blocks, x, y, first, last, span):
    """Recognize complete, insulated vertical columns crossing the mask.

    The address and data lines run along X at even relative Z. Word lines
    run along Z at even relative X. Only the odd/odd holes are available,
    and no horizontal input, observer tap or unspecified filler is legal.
    Read one layer beyond each face so a mechanism ending inside the mask
    cannot be mistaken for a crossing. The full-chip LVS additionally
    follows both ends of every column back to their real drivers.
    """
    excluded = set()
    sides = (("west", -1, 0), ("east", 1, 0), ("north", 0, -1), ("south", 0, 1))

    def read(q):
        raw = blocks.get(q, "air")
        if not isinstance(raw, str):
            raise ValueError(f"invalid ROM feedthrough state at {q}")
        return _parts(raw)

    for a in range(x - span + 1, x, 2):
        for z in range(first + 1, last, 2):
            if (a, y, z) not in blocks:
                continue
            points = [(a, h, z) for h in range(y - 1, y + 8)]
            line = [read(q) for q in points]
            kinds = tuple(name for name, _ in line)
            if kinds == ("observer",) * 9:
                for _, props in line:
                    if (props.keys() - {"powered", "facing"} or props.get("facing") != "up"
                            or props.get("powered", "false") not in ("true", "false")):
                        raise ValueError(f"invalid ROM observer feedthrough at {(a, y, z)}")
            elif kinds == ("deepslate_brick_wall",) * 9:
                previous = 0
                for h, (_, props) in enumerate(line, y - 1):
                    if (props.keys() - {"north", "south", "east", "west", "up", "waterlogged"}
                            or props.get("waterlogged", "false") != "false"
                            or props.get("up", "true") not in ("true", "false")):
                        raise ValueError(f"invalid ROM wall feedthrough at {(a, h, z)}")
                    mask = 0
                    for i, (side, dx, dz) in enumerate(sides):
                        q = a + dx, h, z + dz
                        kind, state = read(q)
                        arm = props.get(side, "none")
                        brace = kind.endswith(("_concrete", "_terracotta", "_stained_glass"))
                        if (arm not in ("none", "tall", "low") or (arm != "none") != brace
                                or (not brace and kind not in ("air", "cave_air", "void_air",
                                                               "redstone_torch", "redstone_wall_torch",
                                                               "repeater"))):
                            raise ValueError(f"obstructed ROM wall arm at {q}")
                        if brace:
                            mask |= 1 << i
                        if kind == "gray_stained_glass" and not state:
                            excluded.add(q)
                    if mask not in (3, 12, 15) or (previous and not mask & previous):
                        raise ValueError(f"broken ROM wall brace at {(a, h, z)}")
                    previous = mask
            elif set(kinds) == {"red_concrete", "redstone_torch"}:
                if (any(i == j for i, j in zip(kinds, kinds[1:]))
                        or any(_component(blocks[q]) != kind for q, kind in zip(points, kinds, strict=True))):
                    raise ValueError(f"broken ROM clock feedthrough at {(a, y, z)}")
                for h in range(y, y + 7):
                    for side, dx, dz in sides:
                        q = a + dx, h, z + dz
                        if q in blocks and _incoming(blocks[q], side):
                            raise ValueError(f"side input on ROM clock feedthrough at {q}")
            else:
                continue
            excluded.update(points[1:-1])
    return excluded


def _read_decoder(local, x, y, address, depth, row_end):
    """Independently discover polarity taps and check every address code."""
    def require(a, height, z, *allowed):
        pos = a, y + height, z
        kind = local.pop(pos, None)
        if kind not in allowed:
            raise ValueError(f"program ROM at {pos}: expected {allowed}, found {kind!r}")

    def west(a, height, z):
        require(a, height, z, "repeater/east")
        require(a, height - 1, z, "cyan_stained_glass")

    # Lane i in this truth table is the settled response to input address i.
    full = (1 << depth) - 1
    signals = {}
    for bit, z in enumerate(address):
        require(x, 0, z, "lime_concrete")
        require(x, 1, z, "redstone_torch")
        require(x, 0, z + 1, "redstone_wall_torch/south")
        require(x, 1, z + 1, "yellow_concrete")
        require(x, 1, z + 2, "redstone_wall_torch/south")
        high = sum(1 << i for i in range(depth) if i >> bit & 1)
        signals[z], signals[z + 2] = full ^ high, high

    # Discover the decoder taps from each standing torch. The truth table
    # must select one unique physical row at exactly its own address.
    limits = {}
    for row in range(depth):
        a = x - 2 * (row + 1)
        taps = {z for z in signals if local.get((a, y + 3, z)) == "redstone_torch"}
        if len(taps) != len(address):
            raise ValueError(f"program ROM decoder row {row} does not have {len(address)} taps")
        mismatch = 0
        for z in taps:
            require(a, 3, z, "redstone_torch")
            mismatch |= full ^ signals[z]
            limits[z] = a
        if full ^ mismatch != 1 << row:
            raise ValueError(f"program ROM decoder selects the wrong row {row}")
        start = min(taps)
        for z in range(row_end(row), start - 1, -2):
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


def decode(blocks, *, x, y, address_z, data_z):
    """Recover the words from coordinates and vanilla states alone.

    This reader does not call make() or consult cell tags, bit counts or a
    program image. It checks all contacts and insulating supports, evaluates
    the physical decoder for all input codes, then reads the standing mask
    torches. A valid torch edit changes the result regardless of block color.
    """
    address, data = _geometry(x, y, address_z, data_z, translated=True)
    shape = Shape(len(address), len(data))
    depth, span = shape.depth, shape.span
    if not hasattr(blocks, "items") or not hasattr(blocks, "get"):
        raise ValueError("program ROM readback requires a coordinate-to-state mapping")
    holes = _feedthroughs(blocks, x, y, address[0], data[-1], span)
    local = {}
    for pos, state in blocks.items():
        if not isinstance(pos, tuple) or len(pos) != 3:
            raise ValueError("expected XYZ block coordinates")
        a, b, c = pos
        if type(a) is not int or type(b) is not int or type(c) is not int:
            raise ValueError("expected integer block coordinates")
        if x - span <= a <= x and y <= b <= y + 6 and address[0] <= c <= data[-1] and pos not in holes:
            if not isinstance(state, str):
                raise ValueError("invalid program ROM coordinate or block state")
            kind = _component(state)
            if kind not in ("air", "cave_air", "void_air"):
                local[pos] = kind
    _isolation(blocks, local, (x - span, y, address[0]), (x, y + 6, data[-1]))

    def require(a, height, z, *allowed):
        pos = a, y + height, z
        kind = local.pop(pos, None)
        if kind not in allowed:
            raise ValueError(f"program ROM at {pos}: expected {allowed}, found {kind!r}")

    def west(a, height, z):
        require(a, height, z, "repeater/east")
        require(a, height - 1, z, "cyan_stained_glass")

    _read_decoder(local, x, y, address, depth, lambda row: data[-1])
    words = [0] * depth
    for bit, z in enumerate(data):
        require(x - span, 6, z, "yellow_concrete")
        west(x - span + 1, 6, z)
        for a in range(x - 2 * depth, x, 2):
            require(a, 6, z, "yellow_concrete", "light_blue_concrete", "cyan_concrete")
            if (a, y + 5, z) in local:
                require(a, 5, z, "redstone_torch")
                words[(x - a) // 2 - 1] |= 1 << bit
            west(a + 1, 6, z)
        require(x, 6, z, "black_terracotta")
    if local:
        raise ValueError(f"unexpected block inside program ROM at {next(iter(local))}")
    return tuple(words)
