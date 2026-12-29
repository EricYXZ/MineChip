"""Vanilla three-bit ADC for a stable composter readout.

The caller supplies a solid block at the origin, strongly driven by the
comparator immediately west of it. Keep the output blocks. In a pitch-four
array these separate each +Z repeater from the next lane's analog input.
Sample the three repeaters only after the input has settled. The two
asynchronous subtractions can glitch during a change.
"""

from __future__ import annotations

from functools import cache
from operator import add

from .layout import DIR

LEVELS = (0, 1, 2, 3, 4, 5, 6, 8)
PITCH = 4
SETTLE_GT = 40


def transfer(level: int) -> tuple[int, int, int]:
    """Return the three probe bits, least significant first, for a stable level."""
    if type(level) is not int or level not in LEVELS:
        raise ValueError("stable composter strength must be 0..6 or 8")
    code = min(level, 7)
    return code & 1, (code >> 1) & 1, code >> 2


def build(origin=(0, 0, 0)) -> dict:
    """Generate a pitch-four slice. Coordinates are world X, Y, Z.

    The input block is reserved but absent from rows. Outputs are solid
    blocks one step south of the three LSB-first repeater probes. Constant
    composters come last so that placing them notifies their comparators.
    """
    x, y, z = origin
    if any(type(i) is not int for i in (x, y, z)):
        raise ValueError("expected integer ADC origin")
    supports, body, references = [], [], []
    initial = []

    def point(i, j):
        return x + i, y, z + j

    def solid(i, j, tag, role):
        body.append([*point(i, j), "orange_concrete", tag, role])

    def device(i, j, facing, tag, mode="compare", strength=0):
        supports.append([x + i, y - 1, z + j, "light_gray_concrete", tag, "support"])
        if mode == "probe":
            block = f"repeater[delay=1,facing={facing}]"
        else:
            block = f"comparator[mode={mode},facing={facing}]"
            initial.append([*point(i, j), strength])
        body.append([*point(i, j), block, tag, mode])

    def bucket(i, j, level, tag):
        references.append([*point(i, j), f"composter[level={level}]", tag, "reference"])

    for start, threshold in ((0, 4), (5, 2)):
        tag = f"ADC.b{threshold.bit_length() - 1}"
        # Digit branch. Rear S is compared to a fixed side value t.
        device(start, 1, "north", tag)
        device(start + 1, 1, "east", tag, strength=threshold)
        bucket(start + 2, 1, threshold, tag)

        # Straight +X analog line, preserving strength through solid taps.
        device(start + 1, 0, "west", tag)
        device(start + 2, 0, "west", tag)
        solid(start + 3, 0, tag, "tap")
        device(start + 3, 1, "north", tag)
        # D = max(2t-S, 0). A compare gate with rear t passes exactly
        # t when D <= t, i.e. S >= t. It supplies the conditional borrow.
        bucket(start + 2, 2, 2 * threshold, tag)
        device(start + 3, 2, "west", tag, "subtract", 2 * threshold)
        bucket(start + 4, 3, threshold, tag)
        device(start + 4, 2, "south", tag)
        device(start + 4, 1, "south", tag)
        device(start + 4, 0, "west", tag, "subtract")
        solid(start + 5, 0, tag, "residue")

    # S=8 leaves 2 here. A final nonzero test saturates it to code 111.
    device(10, 1, "north", "ADC.b0")
    probes, outputs = [], []
    for bit, i in enumerate((10, 5, 0)):
        tag = f"ADC.b{bit}"
        device(i, 2, "north", tag, "probe")
        solid(i, 3, tag, "output")
        probes.append(point(i, 2))
        outputs.append(point(i, 3))
    return dict(
        rows=supports + body + references,
        input=point(0, 0),
        probes=probes,
        outputs=outputs,
        pitch=PITCH,
        size=(11, 2, 4),
        settle_gt=SETTLE_GT,
        zero_comparators=initial,
    )


def verify(tile=None, *, channels=11, pitch=PITCH):
    """Check directed, settled signal levels in the actual block rows.

    Track both power vectors and source identities. Reject a cross-lane
    dependency even if all lanes happen to carry identical test values.
    This is an isolated static check of these primitives. Game ticks and
    loading behavior need a separate in-game trial.
    """
    if type(channels) is not int or channels < 1 or type(pitch) is not int or pitch < PITCH:
        raise ValueError("expected at least one lane at pitch four or greater")
    tile = build() if tile is None else tile
    cells, inputs, drivers, facing = {}, {}, {}, {}

    def plus(p, d):
        return tuple(map(add, p, d))

    def shift(p, lane):
        return plus(p, (0, 0, pitch * lane))

    def put(p, text):
        if p in cells:
            raise ValueError(f"ADC block collision at {p}")
        name, _, attrs = text.partition("[")
        props = dict(s.split("=", 1) for s in attrs.rstrip("]").split(",") if s)
        cells[p] = name, props
        if name in ("comparator", "repeater"):
            d = facing[p] = DIR[props["facing"]]
            drivers.setdefault(plus(p, d), []).append(p)
        elif name not in ("composter", "orange_concrete", "light_gray_concrete"):
            raise ValueError(f"unsupported ADC block {text}")

    for lane in range(channels):
        source = shift(tile["input"], lane)
        inputs[source] = lane
        put(source, "orange_concrete")
        for x, y, z, text, _, _ in tile["rows"]:
            put(shift((x, y, z), lane), text)

    def constant(n):
        return (n,) * len(LEVELS), frozenset(), 0

    zero = constant(0)
    visiting = set()

    def strongest(sources):
        values, owners, delay = zero
        for source in sources:
            raw, dependencies, arrival = signal(source)
            values = tuple(map(max, values, raw))
            owners |= dependencies
            delay = max(delay, arrival)
        return values, owners, delay

    @cache
    def signal(p):
        if p in visiting:
            raise ValueError(f"ADC feedback at {p}")
        visiting.add(p)
        result = evaluate(p)
        visiting.remove(p)
        return result

    def evaluate(p):
        name, props = cells[p]
        incoming = drivers.get(p, ())
        if p in inputs:
            if incoming:
                raise ValueError(f"ADC drives its own input at {p}")
            return LEVELS, frozenset([inputs[p]]), 0
        if name == "composter":
            level = int(props["level"])
            if level not in LEVELS:
                raise ValueError("unstable reference composter")
            return constant(level)
        if name == "orange_concrete":
            # A powered inert solid does not strongly power the next solid.
            return strongest(incoming)
        if plus(p, (0, -1, 0)) not in cells:
            raise ValueError(f"missing ADC diode support at {p}")
        dx, _, dz = facing[p]
        back = plus(p, (-dx, 0, -dz))
        rear = zero
        if back in cells:
            kind = cells[back][0]
            if kind == "orange_concrete":
                beyond = plus(back, (-dx, 0, -dz))
                if name == "comparator" and cells.get(beyond, ("",))[0] == "composter":
                    raise ValueError(f"unintended through-block container read at {p}")
                rear = signal(back)
            elif back in incoming or (name == "comparator" and kind == "composter"):
                rear = signal(back)
        axis = 0 if dx else 2
        sides = [q for q in incoming if q[axis] == p[axis]]
        a, own, delay = rear
        if name == "repeater":
            if sides:
                raise ValueError(f"possible ADC repeater lock at {p}")
            return tuple(15 if v else 0 for v in a), own, delay + int(props["delay"])
        b, owners, other_delay = strongest(sides)
        if props["mode"] == "compare":
            result = tuple(x if x >= y else 0 for x, y in zip(a, b, strict=True))
        elif props["mode"] == "subtract":
            result = tuple(max(0, x - y) for x, y in zip(a, b, strict=True))
        else:
            raise ValueError("invalid ADC comparator mode")
        return result, own | owners, 1 + max(delay, other_delay)

    for p in facing:
        signal(p)
    initial = {tuple(row[:3]): row[3] for row in tile["zero_comparators"]}
    if (
        len(initial) != len(tile["zero_comparators"])
        or len(initial) * channels != sum(name == "comparator" for name, _ in cells.values())
        or any(
            p not in cells or cells[p][0] != "comparator" or signal(p)[0][0] != expected
            for p, expected in initial.items()
        )
    ):
        raise ValueError("wrong initial comparator state")
    arrivals = []
    for lane in range(channels):
        for bit, (probe, output) in enumerate(zip(tile["probes"], tile["outputs"], strict=True)):
            p, q = shift(probe, lane), shift(output, lane)
            if (
                p not in cells
                or q not in cells
                or cells[p][0] != "repeater"
                or cells[q][0] != "orange_concrete"
                or drivers.get(q) != [p]
            ):
                raise ValueError("missing direct full-strength probe")
            values, owners, delay = signal(q)
            if owners != {lane}:
                raise ValueError(f"ADC lane {lane} reaches unexpected sources {sorted(owners)}")
            if values != tuple(15 * transfer(level)[bit] for level in LEVELS):
                raise ValueError(f"wrong ADC transfer at lane {lane}, bit {bit}")
            if lane == 0:
                arrivals.append(delay)
    if len(arrivals) != 3 or 2 * max(arrivals) > tile["settle_gt"]:
        raise ValueError("invalid ADC probe count or settle budget")
    return dict(
        status="PASS",
        channels=channels,
        pitch=pitch,
        levels=list(LEVELS),
        arrival_rt=arrivals,
        settle_gt=tile["settle_gt"],
        blocks_per_lane=len(tile["rows"]),
    )
