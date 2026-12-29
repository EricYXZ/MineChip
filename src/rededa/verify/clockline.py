"""Recover manual and oscillator clock trunks and check their two-phase timing."""

from __future__ import annotations

from collections import defaultdict

from .. import lvs


def extract(e):
    """A restored level or a directed repeater chain must precede both phases.

    The recipe declares the reach. Derive the actual fork from the common
    clock path, and find each master/slave control from its physical side lock.
    """
    check = lvs.expect
    declared = e.layout["clock_link"]
    board = bool(e.oscillator)
    if board:
        check(
            e.oscillator.get("clock_link") == declared,
            "CLK.ROUTE",
            None,
            "oscillator and tree trunk differ",
        )
    source = (
        tuple(e.oscillator["root"])
        if board
        else next((p for p, name in e.inputs.items() if name == e.clock), None)
    )
    forward = lvs.SIDE["north" if board else "south"]
    back = lvs.SIDE["south" if board else "north"]
    check(
        source is not None
        and e.reg
        and e.kind(source) == ("repeater" if board else "lever")
        and (board or e.prop(source, "face", "wall") == "wall")
        and e.facing(source) == back
        and e.prop(source, "powered", "false") == "false",
        "CLK.SOURCE",
        source,
        "long clock needs a low source facing its first conductor",
    )
    fanout = defaultdict(list)
    for q in e.clocks:
        for parent in e.inputs_by_device[q]:
            fanout[parent].append(q)
    head = source
    chain = []
    while len(fanout[head]) == 1 and fanout[head][0][1] == source[1]:
        head = fanout[head][0]
        chain.append(head)
    check(chain, "CLK.FORK", head, "missing shared clock trunk")
    root = lvs.shift(head, forward)
    distance = (root[2] - source[2]) * forward[2]
    link = e.rail_links.get(e.clock)
    line = "rail" if link else "pads"
    check(
        7 <= distance <= 256
        and source[:2] == root[:2]
        and declared == dict(span=distance, line=line)
        and type(declared["span"]) is int,
        "CLK.SPAN",
        root,
        "clock fork distance or wiring differs from the requested trunk",
    )
    if board:
        sinks = {lvs.shift(root, lvs.UP)}
        part = "redstone_torch"
    else:
        sinks = {lvs.shift(root, lvs.SIDE[d]) for d in ("east", "west")}
        part = "repeater"
    check(
        lvs.conductor(e.kind(root))
        and e.driven[root] == [head]
        and sinks == set(fanout[head])
        and all(e.kind(p) == part and e.pin(p) == (head,) for p in sinks),
        "CLK.FORK",
        root,
        "the restored level must feed the common tree input directly",
    )
    origin = e.arr[source]
    samples = [dict(kind="root", pos=source, gt=2 * origin)] if board else []
    if link:
        check(
            chain == [link["reader"]]
            and link["destination"] == root
            and link["source"] == source
            and e.dirs[head] == back
            and e.prop(head, "powered", "false") == "false",
            "CLK.RESTORE",
            head,
            "the rail receiver must be clear and precede all fanout",
        )
        for i, section in enumerate(link["segments"], 1):
            samples.append(dict(kind="observer", pos=section["observer"], gt=2 * (origin + i)))
        samples.append(dict(kind="bulb", pos=link["bulb"], gt=2 * (e.arr[head] - 1)))
    else:
        contact = source
        path = []
        for offset in range(1, distance):
            point = lvs.shift(source, forward, offset)
            if offset % 2 == 0 or offset == distance - 1:
                check(
                    e.kind(point) == "repeater"
                    and e.dirs[point] == back
                    and e.delay[point] == 1
                    and e.pin(point) == (contact,)
                    and e.prop(point, "powered", "false") == "false",
                    "CLK.BUFFER",
                    point,
                    "clock trunk needs a forward 1 RT repeater",
                )
                path.append(point)
                contact = point
            else:
                check(
                    lvs.conductor(e.kind(point)) and e.driven[point] == [contact],
                    "CLK.BUFFER",
                    point,
                    "intermediate clock conductor is not isolated",
                )
        check(path == chain, "CLK.BRANCH", root, "unexpected tap before the two-phase fork")
    samples.append(dict(kind="reader", pos=head, gt=2 * e.arr[head]))
    for name in sorted(e.reg):
        reg = e.reg[name]
        check(
            "master" in reg and "slave" in reg and reg["master_rt"] == reg["slave_rt"],
            "CLK.SKEW",
            reg["q"],
            "master and slave controls must arrive together",
        )
        for side in ("master", "slave"):
            driver = e.locks[reg[side]]
            check(e.kind(driver) == "repeater", "CLK.LOCK", driver, "expected lock driver")
            samples.append(dict(kind=side, pos=driver, gt=2 * e.arr[driver], state=name))
    check(
        len({s["pos"] for s in samples}) == len(samples),
        "CLK.PROBE",
        head,
        "aliased phase probes",
    )
    return dict(
        source=source,
        destination=root,
        span=distance,
        line=line,
        delay_rt=e.arr[head] - origin,
        probes=samples,
    )


def watches(layout):
    """Bind the Java watch list to extracted positions, independently of test.txt."""
    return [p["pos"] for p in lvs.extract(layout).graph["clock_link"]["probes"]]


def transitions(link, high):
    """Expected Java block updates for one change of the clock switch."""

    def flag(on):
        return "true" if on else "false"

    for index, probe in enumerate(link.get("probes", ())):
        kind, pos, gt = probe["kind"], probe["pos"], probe["gt"]
        if kind in ("observer", "bulb"):
            fields = {"lit": flag(high)} if kind == "bulb" else {}
            yield gt, f"W{index}", pos, dict(powered="true", **fields)
            yield gt + 2, f"W{index}", pos, dict(powered="false", **fields)
        else:
            value = not high if kind == "slave" else high
            yield gt, f"W{index}", pos, dict(powered=flag(value))


def _changes(result, pos):
    frames = result["samples"]
    return [
        (b["gt"], b["signals"][pos])
        for a, b in zip(frames, frames[1:])
        if a["signals"][pos] != b["signals"][pos]
    ]


def _wave(e, actual, circuit, drives, horizon, edges, *, autonomous=False):
    """Edges carry acquisition times at the source, plus the expected data word."""
    from .ticks import Network

    link = actual.graph["clock_link"]
    monitor = {p["pos"]: p["pos"] for p in link["probes"]}
    bits = {name: e.rec[r.get("receiver", r["q"])][0] for name, r in e.reg.items()}
    monitor.update({p: p for p in bits.values()})
    expected = defaultdict(list)
    state = {key: e.layout.get("idle_state", {}).get(key, 0) for key in e.reg}
    offset = 2 * e.arr[link["source"]] if autonomous else 0
    for tick, high, data in edges:
        start = tick - offset
        for row in link["probes"]:
            pos, kind = row["pos"], row["kind"]
            when = start + row["gt"]
            if kind == "observer":
                expected[pos].extend([(when, 15), (when + 2, 0)])
            else:
                expected[pos].append((when, 15 * int(high ^ (kind == "slave"))))
        if high:
            new = actual.values(data, state)["next"]
            for name, bit in new.items():
                if bit != state[name]:
                    path = e.reg[name]
                    arrival = start + 2 * (
                        path["slave_rt"]
                        + 2
                        + path.get("column_height", 1)
                        + path.get("return_shift_rt", 0)
                    )
                    expected[bits[name]].append((arrival, 15 * bit))
            state = new
    result = Network(circuit, probes=monitor).run(drives, horizon)
    # A deliberate periodic transition between RUN changes also trips the
    # generic repeated-change detector. Check every such transition exactly.
    allowed = {"GLITCH"} if autonomous else set()
    lvs.expect(
        not (result["warning_counts"].keys() - allowed),
        "CLK.WINDOW",
        link["source"],
        f"clock did not settle cleanly {result['warning_counts']}",
    )
    for point in monitor:
        lvs.expect(
            _changes(result, point) == expected[point],
            "CLK.PULSE",
            point,
            "wrong pulse count, lock time, Q capture or phase recovery",
        )
    return dict(
        predicted_changes=result["predicted_changes"],
        predicted_peak=result["peak_changes_per_gt"],
    )


def _oscillator(e, actual, circuit):
    """Run two three-cycle bursts at the physical period, including STOP and restart."""
    from .ticks import Network

    root = actual.graph["clock_link"]["source"]
    period = e.oscillator["period_gt"]
    start = (1, e.ctl, 15)
    trial = Network(circuit, probes={root: root}).run([start], period)
    rises = _changes(trial, root)
    lvs.expect(
        rises and rises[0][1] and rises[0][0] - 1 < period // 2,
        "CLK.START",
        root,
        "oscillator failed to start within one half period",
    )
    first = rises[0][0]
    stop = first + 5 * period // 2 + 1
    resume = stop + 2 * period
    drives = [start, (stop, e.ctl, 0), (resume, e.ctl, 15), (resume + stop - 1, e.ctl, 0)]
    data = dict.fromkeys(actual.graph["inputs"], 0)
    edges = [
        (rise + i * period // 2, i % 2 == 0, data)
        for rise in (first, resume + first - 1)
        for i in range(6)
    ]
    return dict(
        period_gt=period,
        edges=len(edges),
        startup_gt=first - 1,
        pause_gt=resume - stop,
        **_wave(e, actual, circuit, drives, drives[-1][0] + 2 * period, edges, autonomous=True),
    )


def guard(e, actual, period):
    """Exercise both edges twice. Change every data pin while the master holds."""
    from .levels import passive_levels, settled
    from .preview import devices_for

    link = actual.graph["clock_link"]
    clock = tuple(e.layout["inputs"][e.clock])
    lvs.expect(
        all(r["gt"] < period for r in link["probes"]),
        "CLK.WINDOW",
        clock,
        "clock control arrives after the next change",
    )
    initial = settled(e, {}, e.layout.get("idle_state", {}))
    passive_levels(e, initial)
    circuit = devices_for(e, initial)
    drives, edges = [], []
    data = dict.fromkeys(actual.graph["inputs"], 0)
    for tick, high in [(1, True), (3, False), (4, True), (6, False)]:
        start = tick * period
        drives.append((start, clock, 15 if high else 0))
        edges.append((start, high, data))
        if high:
            data = {k: 1 - v for k, v in data.items()}
            drives.extend(
                (start + period, q, 15 * data[k]) for q, k in e.inputs.items() if k != e.clock
            )
    check = dict(
        status="PASS",
        scope="offline-gt",
        edges=len(edges),
        line=link["line"],
        span=link["span"],
        trunk_gt=2 * link["delay_rt"],
        high_gt=2 * period,
        low_gt=period,
        lock_drivers=2 * len(e.reg),
        watches=len(link["probes"]),
        **_wave(e, actual, circuit, drives, 7 * period, edges),
    )
    if e.oscillator:
        check["oscillator"] = _oscillator(e, actual, circuit)
    return check


def audit_oscillator(layout, spec, cycles, lines):
    """Consume each recorded transport edge at its required GT, also during reset.

    The Java lab labels the root itself ROOT during RUN. Its other W indices
    retain their positions. Equal-tick ordering is deliberately unrestricted.
    """
    import csv
    import re

    from .. import anvil
    from ..clockaudit import _require

    e = lvs.Extractor(layout)
    link = e.extract().graph["clock_link"]
    _require(spec["clock_link"] == layout["clock_link"], "unbound oscillator trunk")
    source = link["probes"][0]
    _require(source["kind"] == "root", "missing oscillator root monitor")
    edges = [(tick, phase == 0) for cycle in cycles for phase, tick in enumerate(cycle[:2])]
    pending = {}
    reset_count = 2 if spec.get("reset") is not None else 0
    resets = samples = next_edge = 0

    def expect_edge(start, high):
        _require(not pending, "trunk did not recover before the next edge")
        for offset, label, point, flags in transitions(link, high):
            pending[start + offset, "ROOT" if label == "W0" else label] = point, flags

    def check_device(detail, point, flags, label):
        kind, props = anvil._parse(e.b[point])
        want = anvil._state(kind, {**props, **flags})
        pos, sep, state = detail.partition(" Block{minecraft:")
        device, end, attrs = state.partition("}")
        _require(
            sep
            and end
            and pos == ", ".join(map(str, point))
            and device == kind
            and anvil._parse(device + attrs)[1] == anvil._parse(want)[1],
            f"incorrect clock trunk device {label} at {point}",
        )

    rows = csv.reader(lines, strict=True)
    _require(next(rows, None) == ["tick", "vector", "kind", "detail"], "bad trunk trace")
    last = -1
    for tick, _, label, detail in rows:
        t = int(tick)
        _require(t >= last, "clock trunk events out of order")
        last = t
        if label == "clock":
            _require(resets < reset_count and t < edges[0][0], "unexpected manual STEP")
            high = resets == 0
            check_device(detail, tuple(spec["clock"]), {"powered": str(high).lower()}, label)
            expect_edge(t, high)
            resets += 1
        elif label == "ROOT" or re.fullmatch(r"W[0-9]+", label):
            if label == "ROOT" and t >= edges[0][0]:
                _require(next_edge < len(edges), "extra root edge")
                when, high = edges[next_edge]
                _require(t == when, "oscillator root differs from recorded cycle")
                expect_edge(t - source["gt"], high)
                next_edge += 1
            _require((t, label) in pending, f"unexpected clock trunk transition {label} at GT {t}")
            point, flags = pending.pop((t, label))
            check_device(detail, point, flags, label)
            samples += 1
    _require(
        not pending and resets == reset_count and next_edge == len(edges),
        "incomplete clock trunk events",
    )
    return dict(
        line=link["line"],
        span=link["span"],
        trunk_gt=2 * link["delay_rt"],
        transitions=samples,
        root_edges=next_edge,
        reset_edges=resets,
        observer_pulses=sum(p["kind"] == "observer" for p in link["probes"]) * (resets + next_edge),
    )
