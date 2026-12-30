"""A binary-to-Hex-to-binary link, including both physical converters.

Both boards have a 96-block transport region. The two conversion regions
are additional real blocks, delay and work. A lane is an X-directed route
at a unique Y. No preloaded container or test-harness analog input is used.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
from random import Random
from tempfile import TemporaryDirectory

from rededa.pnr import signal_strength
from rededa.verify import redproof
from rededa.verify.gold import Reference

from .model import Fixture, Point, check_pair


SPAN = 96
BITS = 32
PITCH = 3
BASE = 70
SOLID = "cyan_concrete"
LAMP = "redstone_lamp"


def _vectors(cycles):
    """Independent nibble permutations cover every level once per 16 vectors."""
    rng = Random(0xC0DEC)
    result = []
    while len(result) < cycles:
        lanes = [rng.sample(range(16), 16) for _ in range(BITS // 4)]
        for word in zip(*lanes, strict=True):
            bits = "".join(f"{n:04b}"[::-1] for n in word)
            result.append((bits, bits))
            if len(result) == cycles:
                break
    return result


def _place(encoded):
    blocks, inputs, outputs, references = {}, [], [], []

    def put(x, z, raw, dy=0):
        p = (x, y + dy, z)
        if p in blocks:
            raise ValueError(f"overlapping bus blocks at {p}")
        blocks[p] = raw
        return p

    def diode(x, z, rear="west", mode="compare"):
        put(x, z, "glass", -1)
        kind = "repeater[delay=1" if mode == "bit" else f"comparator[mode={mode}"
        put(x, z, f"{kind},facing={rear}]")

    def lever(x, z):
        put(x, z, SOLID)
        inputs.append(put(x, z, "lever[face=floor,facing=north]", 1))

    def ref(x, z, k):
        # Install sources last so all consuming diodes get a neighbor update.
        references.append(put(x, z, f"composter[level={k}]"))

    for lane in range(BITS // 4 if encoded else BITS):
        y = BASE + PITCH * lane
        if encoded:
            # Start at 15. Each lever masks a fixed 1/2/4/8 reference.
            # Subtracting all *unselected* weights leaves exactly the nibble.
            references.append(put(-16, 0, "redstone_block"))
            for bit in range(4):
                x = -15 + bit * 4
                lever(x - 2, 1)
                diode(x - 1, 1, mode="bit")
                ref(x, 2, 1 << bit)
                diode(x, 1, "south", "subtract")
                diode(x, 0, mode="subtract")
                put(x + 1, 0, SOLID)
                diode(x + 2, 0)
                put(x + 3, 0, SOLID)
        else:
            lever(0, 0)

        for x in range(1, SPAN, 2):
            diode(x, 0, mode="compare" if encoded else "bit")
            put(x + 1, 0, SOLID)

        if not encoded:
            diode(SPAN + 1, 0, mode="bit")
            outputs.append(put(SPAN + 2, 0, LAMP))
            continue

        # Successive approximation. For residue r and weight w, the first
        # side subtractor computes max(w-r,0). A repeater expands a nonzero
        # result to 15. The second subtractor therefore emits w iff r >= w.
        # Its solid junction feeds both the bit lamp and the main subtractor.
        high_to_low = []
        for i, weight in enumerate((8, 4, 2)):
            x = SPAN + 5 * i
            diode(x, 1, "north")
            diode(x, 2, "north")
            ref(x - 1, 3, weight)
            diode(x, 3, mode="subtract")
            diode(x + 1, 3, mode="bit")
            ref(x + 2, 4, weight)
            diode(x + 2, 3, "south", "subtract")
            put(x + 2, 2, SOLID)
            diode(x + 3, 2, mode="bit")
            high_to_low.append(put(x + 4, 2, LAMP))
            diode(x + 2, 1, "south")
            diode(x + 1, 0)
            diode(x + 2, 0, mode="subtract")
            put(x + 3, 0, SOLID)
            diode(x + 4, 0)
            put(x + 5, 0, SOLID)
        diode(SPAN + 16, 0, mode="bit")
        outputs.append(put(SPAN + 17, 0, LAMP))
        outputs.extend(reversed(high_to_low))
    return blocks, inputs, outputs, references


def _prove(tables, width):
    """Turn the measured settled transfer of each isolated slice into a DAG."""
    names = {f"i{i}": i + 1 for i in range(BITS)}
    identity = {f"o{i}": i + 1 for i in range(BITS)}
    ref = Reference(names, identity, {}, {}, None, [],
                    sha256(b"binary identity, 32 bits").hexdigest(), "identity", {})
    nodes = {i: ("IN", ()) for i in names.values()}
    outputs = {}
    for start in range(0, BITS, width):
        # Only the independently extracted lamp table selects the minterms.
        terms = []
        for value in range(1 << width):
            literals = tuple((start + j + 1) * (1 if value & (1 << j) else -1)
                             for j in range(width))
            nodes[len(nodes) + 1] = ("AND", literals)
            terms.append(len(nodes))
        for i in range(start, start + width):
            bright = tuple(terms[v] for v, row in enumerate(tables) if row[i])
            nodes[len(nodes) + 1] = ("OR", bright) if bright else ("FALSE", ())
            outputs[f"o{i}"] = len(nodes)
    graph = dict(inputs=names, outputs=outputs, nodes=nodes)
    with TemporaryDirectory() as folder:
        proof = redproof.prove(ref, graph, folder)
        if proof["status"] != "PROVED" or proof["checked_bits"] != BITS:
            raise ValueError(f"incorrect decoded binary word: {proof['status']}")
        replay = redproof.replay(ref, graph, folder)
    return {key: replay[key] for key in (
        "status", "checked_bits", "physical_graph_sha256", "miter_sha256",
        "reference_sha256", "evidence_sha256",
    )}


def verify(blocks: dict[Point, str], inputs: list[Point], outputs: list[Point], *, encoded: bool):
    """Extract settled strength equations from contacts and exhaust every lane.

    A lamp with a single directly aimed output buffer is a passive receiver.
    For this subset a solid probe at that exact coordinate reads its driver.
    Check the isolation assumption before applying that substitution.
    """
    def require(ok, why):
        if not ok:
            raise ValueError(why)

    require(len(inputs) == len(outputs) == BITS and len(set(inputs)) == BITS,
            "expected 32 independent pins")
    require({p for p, raw in blocks.items() if raw == LAMP} == set(outputs)
            and len(set(outputs)) == BITS, "missing or aliased lamps")
    rows = [(*p, SOLID if raw == LAMP else raw) for p, raw in blocks.items()]
    view = signal_strength._Layout(rows)
    require(view.controls == set(inputs), "undeclared digital input")
    for p in outputs:
        drivers = list(view.drivers(p))
        require(len(drivers) == 1 and view.at(drivers[0])[0] == "repeater",
                f"expected one direct lamp buffer at {p}")
        for delta in signal_strength._DIRECTIONS:
            q = signal_strength._add(p, delta)
            require(view.at(q)[0] not in {"solid", "power", "torch", "lever"},
                    f"unisolated lamp at {p}")

    width = 4 if encoded else 1
    tracks = sorted(p for p in blocks if p[0] == SPAN // 2 and view.at(p)[0] == "solid")
    require(len(tracks) == BITS // width, "incorrect trunk width")
    net = signal_strength.compile_network(rows, outputs + tracks)
    # Recover the support of each physical result, including every comparator
    # side input. A shared test pattern cannot conceal a foreign connection.
    equations = {}
    for i, root in enumerate(outputs + tracks):
        if i >= BITS:
            require(root in equations, "trunk disconnected from receiver")
        pending, seen = [root], set()
        while pending:
            p = pending.pop()
            if p in seen:
                continue
            seen.add(p)
            if p not in equations:
                equations[p] = view.equation(p)
            op, sources, arg, _ = equations[p]
            if op in {"compare", "subtract"}:
                require(arg < 0, f"unexpected through-block container read at {p}")
            pending.extend(sources)
        lane = i // width if i < BITS else i - BITS
        wanted = set(inputs[width * lane:width * (lane + 1)])
        require(seen & view.controls == wanted, f"incorrect fan-in or crossed lane {lane}")
    for x, y, z in blocks.keys() - equations.keys():
        above = x, y + 1, z
        require(view.at((x, y, z))[0] in {"solid", "glass"}
                and above in equations
                and view.at(above)[0] in {"compare", "subtract", "repeater", "lever"},
                f"unconnected device or unused support at {(x, y, z)}")

    tables = []
    for value in range(1 << width):
        drive = [bool(value & (1 << (i % width))) for i in range(BITS)]
        samples, _ = net.simulate(dict(zip(inputs, drive, strict=True)))
        require(set(samples[:BITS]) <= {0, 15}, "unrestored lamp signal")
        tables.append(samples[:BITS])
        level = value if encoded else 15 * value
        require(samples[BITS:] == [level] * len(tracks), "incorrect trunk level")

    # A continuous, directional transport section is required on each board.
    # Report the real terminal overhead separately from the shared distance.
    for _, y, z in tracks:
        for x in range(1, SPAN + 1):
            kind, direction, delay = view.at((x, y, z))
            if x % 2:
                require(kind == ("compare" if encoded else "repeater")
                        and direction == (-1, 0, 0) and delay == 1, "bad trunk diode")
            else:
                require(kind == "solid", "missing trunk conductor")
    counts = Counter(raw.partition("[")[0] for raw in blocks.values())
    trunk = sum(1 for x, _, z in blocks if 1 <= x <= SPAN and z == 0)
    tx = sum(1 for x, _, _ in blocks if x <= 0)
    return dict(
        delay_rt=net.delay_rt, bits=BITS, tracks=len(tracks), lane_pitch_y=PITCH,
        trunk_length=SPAN, trunk_delay_rt=SPAN // 2, trunk_blocks=trunk,
        tx_blocks=tx, rx_blocks=len(blocks) - tx - trunk,
        endpoint_delay_rt=net.delay_rt - SPAN // 2,
        materials=dict(counts), encoding="binary-hex-binary" if encoded else "binary",
        protocol="settled binary samples; no hazard-free transition guarantee",
        lvs="PASS", levels_per_lane=1 << width, isolated_lanes=len(tracks),
        binary_contacts=BITS, analog_inputs=0, redproof=_prove(tables, width),
    )


def pairs(cycles: int) -> dict[str, tuple[Fixture, Fixture]]:
    if type(cycles) is not int or cycles < 1:
        raise ValueError("expected a positive measurement length")
    vectors = _vectors(cycles)

    def board(encoded):
        blocks, inputs, outputs, late = _place(encoded)
        details = verify(blocks, inputs, outputs, encoded=encoded)
        # Four GT for lamp turn-off, then >= 14 GT quiet and a drive boundary.
        period = 2 * details["delay_rt"] + 20
        return Fixture(blocks, inputs, outputs, list(vectors), period, details, late=late)

    return {"hex32": check_pair((board(False), board(True)), cycles)}
