"""Check a hard macro link by its contacts, source cone, GT transitions and Java pulses."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .. import anvil, delivery, emission, lvs
from ..export import xyz
from ..pnr.logic_link import pin_name, require
from . import device_lab as lab, fastline, preview
from .levels import settled
from .ticks import Network


def check_driver(e, driver, back):
    """A rail toggles on every transition. Accept only a unate cone and one lever per move.

    For each lever the sign of every path to the launch repeater has to agree.
    Under the stated protocol an induction over the DAG then rules out a hazard
    at launch, even with different arrival times on reconvergent paths.
    """
    link = e.layout["logic_link"]
    source = lvs.shift(driver, back)
    upstream = lvs.shift(source, back)
    lvs.expect(
        not e.clock
        and not e.qpins
        and not e.locks
        and not e.oscillator
        and link["io"] == "rail"
        and driver == tuple(link["driver"])
        and e.dirs[driver] == back
        and e.delay[driver] == 1
        and tuple(link["launch"]) == source
        and e.kind(source) == lvs.LAMP
        and e.kind(upstream) == "repeater"
        and e.dirs[upstream] == back
        and e.power(source) == (upstream,)
        and e.pin(driver) == (upstream,),
        "LINK.LAUNCH",
        driver,
        "expected a strongly driven lamp and isolated restoring repeater",
    )
    visited = set()
    stack = [(driver, 1)]
    leaves = set()
    while stack:
        p, sign = stack.pop()
        if (p, sign) in visited:
            continue
        visited.add((p, sign))
        kind = e.kind(p)
        if kind == "lever":
            lvs.expect(
                p in e.inputs and (p, -sign) not in visited,
                "LINK.GLITCH",
                p,
                "mixed-polarity cone, use --io pads",
            )
            leaves.add(p)
        elif kind == lvs.TIE:
            continue
        elif p in e.subtract:
            stack.append((e.subtract[p], -sign))
            stack.extend((q, sign) for q in e.pin(p))
        else:
            lvs.expect(kind in lvs.TORCH | {"repeater"}, "LINK.CONE", p, "unsafe edge source")
            stack.extend((q, -sign if kind in lvs.TORCH else sign) for q in e.pin(p))
    lvs.expect(leaves, "LINK.CONSTANT", source, "rail has no input")


def walk(width):
    """Euler tour over all directed edges of the input hypercube, starting and ending at 0."""
    if width > 10:
        # Sample wide boards with walking ones, walking zeroes and both sweeps.
        # These exercise every lever in both directions, while the independent
        # RedProof miter still verifies every data assignment symbolically.
        mask = (1 << width) - 1
        encode = lambda word: format(word, f"0{width}b")
        yield encode(0)
        for base in (0, mask):
            word = base
            for i in range(width):
                yield encode(word ^ (1 << i))
                yield encode(word)
            for i in range(width):
                word ^= 1 << i
                yield encode(word)
        return
    remaining = [width] * (1 << width)
    stack = [0]
    while stack:
        word = stack[-1]
        if remaining[word]:
            remaining[word] -= 1
            stack.append(word ^ (1 << remaining[word]))
        else:
            yield format(stack.pop(), f"0{width}b")


def cases(layout, e, physical, src, dst):
    link = layout["logic_link"]
    driver, reader = (tuple(link[k]) for k in ("driver", "reader"))
    result = []
    for bits in walk(len(layout["inputs"])):
        inputs = dict(zip(layout["inputs"], map(int, bits), strict=True))
        a = {k: inputs[pin_name("src", k)] for k in src.layout["inputs"]}
        first = src.physical.values(a)["outputs"]
        signal = first.pop(link["send"])
        b = {
            k: signal if k == link["receive"] else inputs[pin_name("dst", k)]
            for k in dst.layout["inputs"]
        }
        last = dst.physical.values(b)["outputs"]
        expected = {
            pin_name(side, k): v
            for side, values in (("src", first), ("dst", last))
            for k, v in values.items()
        }
        actual = physical.values(inputs)["outputs"]
        values = settled(e, inputs, {})
        require(
            actual == expected and values[driver] == values[reader] == signal,
            f"link or top-level output mismatch at {bits}",
        )
        result.append(
            dict(
                drive=bits,
                observed="".join(str(expected[k]) for k in layout["outputs"]),
                probes="ff" if signal else "00",
            )
        )
    if len(layout["inputs"]) <= 10:
        require(len({row["probes"] for row in result}) == 2, "constant or unconnected link")
    return result


def guard(layout, vectors, period, e, probes):
    links = e.rail_links
    path = layout["logic_link"]
    rail = path["io"] == "rail"
    driver, reader = probes
    require(e.driven[tuple(path["socket"])] == [reader], "multiple drivers at sink socket")
    require(set(links) == ({"@link"} if rail else set()), "wrong number of rail chains")
    if rail:
        require(
            links["@link"]["source"] == driver
            and links["@link"]["reader"] == reader
            and vectors[0]["probes"] == "00",
            "a rail must be low and in phase at power-on, use --io pads",
        )
    report = fastline.guard(e, period, path["span"]) if rail else None
    devices, _ = preview.extract(layout)
    signals = {k: tuple(q) for k, q in layout["outputs"].items()}
    watch = {"@driver": driver, "@reader": reader, **signals}
    net = Network(devices, probes=watch, trace_limit=100000, event_limit=10000000)
    edges = []
    for i, vector in enumerate(vectors):
        for j, (p, v) in enumerate(zip(layout["inputs"].values(), vector["drive"], strict=True)):
            if v != vectors[i - 1]["drive"][j]:
                edges.append((period * i + 1, tuple(p), 15 * int(v)))
    model = net.run(edges, period * len(vectors))
    require(not (set(model["warning_counts"]) - {"GLITCH"}), "incomplete transient check")
    frames = model["samples"]
    cursor = 0
    writes = 0
    delay = e.arr[reader] - e.arr[driver]
    require(delay > 0, "missing boundary timing arc")
    for i, vector in enumerate(vectors):
        actual = {"@driver": [], "@reader": []}
        while cursor + 1 < len(frames) and frames[cursor + 1]["gt"] <= period * (i + 1):
            f, g = frames[cursor : cursor + 2]
            for k in actual:
                if f["signals"][k] != g["signals"][k]:
                    actual[k].append(g["gt"])
            cursor += 1
        levels = frames[cursor]["signals"]
        value = int(vector["probes"][0], 16)
        require(
            levels["@driver"] == levels["@reader"] == value
            and all(
                levels[k] == 15 * int(v) for k, v in zip(signals, vector["observed"], strict=True)
            ),
            f"GT disagreement at {vector['drive']}",
        )
        changed = vector["probes"] != vectors[i - 1]["probes"]
        writes += changed
        if rail:
            require(
                len(actual["@driver"]) == int(changed)
                and actual["@reader"] == [t + delay * 2 for t in actual["@driver"]],
                "unexpected rail pulse count or arrival",
            )
    return dict(
        status="PASS",
        scope="offline-gt",
        link_delay_rt=delay,
        rail=report,
        directed_transitions=len(vectors) - 1,
        **(
            {"sampling": "walking-ones-zeros", "exhaustive_transitions": False}
            if len(layout["inputs"]) > 10
            else {}
        ),
        link_edges=writes,
        **{
            k: model[k]
            for k in (
                "predicted_changes",
                "peak_changes_per_gt",
                "changes_by_kind",
                "warning_counts",
            )
        },
    )


@dataclass
class LinkBoard(lab.Board):
    """Verify every observer and both contacts. Do not infer pulse widths from samples."""

    link_delay_gt: int = 0

    def _check_events(self, events, lines, timing, name):
        super()._check_events(events, lines, timing, name)
        changes = defaultdict(list)
        for row in events:
            if not row["kind"].startswith("W") or row["kind"] == "WAIT":
                continue
            i, j = int(row["vector"]), int(row["kind"][1:])
            require(0 <= i < len(lines) and 0 <= j < len(self.watches), "out-of-window event")
            tick = int(row["tick"])
            require(
                int(timing[i]["start_tick"]) < tick < int(timing[i]["sample_tick"]),
                "late watch event",
            )
            kind, attrs = lvs.parse(
                row["detail"].split("Block{minecraft:", 1)[1].replace("}", "", 1)
            )
            expected, fields = lvs.parse(self.blocks[self.watches[j]])
            dynamic = {"powered", "lit"} if kind == lvs.BULB else {"powered"}
            require(
                kind == expected
                and attrs.keys() == fields.keys()
                and all(attrs[k] == fields[k] for k in fields.keys() - dynamic)
                and all(attrs[k] in ("true", "false") for k in dynamic),
                "watched block type, delay, lock or direction changed",
            )
            changes[i, j].append((tick, attrs["powered"], attrs.get("lit")))
        stages = len(self.watches) - 3
        for i, row in enumerate(lines):
            state = "true" if row["probes"] == "ff" else "false"
            changed = row["probes"] != lines[i - 1]["probes"]
            if len(self.watches) == 2:
                # A repeater route can carry reconvergent data. Check actual final
                # levels, edge order and the exact flight time of each clean edge.
                for j in (0, 1):
                    prior = "true" if lines[i - 1]["probes"] == "ff" else "false"
                    last = -1
                    for tick, value, _ in changes[i, j]:
                        require(value != prior and tick > last, "invalid repeater events")
                        prior, last = value, tick
                    require(prior == state, "missing repeater transition")
                if len(changes[i, 0]) <= 1:
                    require(
                        changes[i, 1]
                        == [
                            (tick + self.link_delay_gt, value, None)
                            for tick, value, _ in changes[i, 0]
                        ],
                        "wrong repeater link delay",
                    )
                continue
            expect = {j: [] for j in range(len(self.watches))}
            if changed:
                require(len(changes[i, 0]) == 1, "missed or extra launch edge")
                t = changes[i, 0][0][0]
                expect[0] = [(t, state, None)]
                expect[1] = [(t + 2 * (stages + 1), state, None)]
                for stage in range(stages):
                    rise = t + 2 * (stage + 1)
                    expect[2 + stage] = [(rise, "true", None), (rise + 2, "false", None)]
                expect[2 + stages] = [(rise, "true", state), (rise + 2, "false", state)]
            for j, pulses in expect.items():
                require(
                    changes[i, j] == pulses, f"{name} vector {i} invalid W{j} pulse or recovery"
                )


def model(layout, src, dst):
    e = lvs.Extractor(layout)
    physical = e.extract()
    path = layout["logic_link"]
    probes = [tuple(path[k]) for k in ("driver", "reader")]
    vectors = cases(layout, e, physical, src, dst)
    period = max(64, physical.stats["settle_gt"] + max(14, src.pdk["clock_guard_gt"]))
    forecast = guard(layout, vectors, period, e, probes)
    watches = probes.copy()
    for link in e.rail_links.values():
        watches.extend(stage["observer"] for stage in link["segments"])
        watches.append(link["bulb"])
    blocks = {p: anvil._state(*anvil._parse(raw)) for p, raw in e.b.items()}
    signals = delivery._park(layout, blocks)
    commands = []
    for p in sorted(e.b, key=lambda p: (emission.layer(e.b[p]), p[1], p)):
        if e.kind(p) == lvs.BULB:
            commands.append("# @settle")
        commands.append(f"setblock {xyz(p)} minecraft:{e.b[p]}")
    board = LinkBoard(
        layout["top"],
        layout["inputs"],
        layout["outputs"],
        blocks,
        vectors,
        period,
        commands,
        probes=probes,
        watches=watches,
        link_delay_gt=2 * forecast["link_delay_rt"],
    )
    return board, physical, signals, forecast
