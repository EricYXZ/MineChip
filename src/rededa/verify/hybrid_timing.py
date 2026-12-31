"""Second path check on a mixed, synchronously gated Weave die.

Expand physical strength junctions instead of following the production
Boolean DAG. Follow the actual return observers, arm drivers, launch
repeaters and voltage readers. Rebuild both edges of each capture window
and both data arrival bounds before comparing any reported timing value.
"""

from __future__ import annotations

from collections import Counter
from graphlib import TopologicalSorter
from hashlib import sha256
import json

from . import lvs


def _require(condition, point, reason):
    lvs.expect(condition, "HYBRID.TIMING", point, reason)


def _sole(items, point):
    items = tuple(items)
    _require(len(items) == 1, point, "a timing arc requires a unique driver")
    return items[0]


def _delay(e, point):
    kind = e.kind(point)
    if kind == "repeater":
        return int(e.prop(point, "delay", "1"))
    return int(kind in lvs.TORCH | {"observer", "comparator"})


def _return(e, reader, register):
    """Walk from the reader back through each observer to the actuator."""
    shift = lvs.shift
    bulb = shift(reader, e.facing(reader))
    sensor = _sole(e.power(bulb), bulb)
    _require(
        e.kind(bulb) == lvs.BULB and e.kind(sensor) == "observer",
        reader,
        "reader does not restore an observed transition",
    )
    point = sensor
    observers = walls = 0
    while e.kind(point) == "observer":
        _require(e.facing(point) == lvs.UP, point, "unexpected nonvertical receiver")
        observers += 1
        point = shift(point, lvs.UP)
    if e.kind(point) == lvs.WALL:
        while e.kind(point) == lvs.WALL:
            walls += 1
            point = shift(point, lvs.UP)
        head = shift(point, lvs.DOWN)
        point = _sole(
            (
                q
                for d in lvs.SIDE.values()
                if e.kind(q := shift(head, d)) == lvs.TRAP and e.facing(q) == d
            ),
            head,
        )
    _require(e.kind(point) == lvs.TRAP, point, "missing transition actuator")
    launch = _sole(e.power(point), point)
    # Every actual observer and the restoring comparator cost one RT each.
    # A passive wall never replaces an observer in this count.
    delta = observers + 1
    if register is not None:
        _require(
            e.kind(launch) == "repeater"
            and e.pin(launch) == (register["slave"],)
            and register["observer"] == sensor
            and register["tap"] == point,
            reader,
            "misbound return launcher",
        )
        _require(
            register.get("column_height", 1) == observers
            and register.get("wall_height", walls) == walls,
            reader,
            "bad physical return height",
        )
        delta += _delay(e, launch)
        if register["q"] == reader:
            delta += _delay(e, register["slave"])
            parents = ()
        else:
            parents = (register["slave"],)
    else:
        parents = (launch,)
    return (
        parents,
        delta,
        dict(
            reader=reader,
            observers=observers,
            walls=walls,
            actuator=point,
            launcher=launch,
            delay_rt=delta,
        ),
    )


def _ring(e):
    """Measure the oscillator directly before discarding its feedback arc."""
    root = tuple(e.oscillator["root"])
    clock = _sole((p for p, k in e.inputs.items() if k == e.clock), None)

    def trace(q):
        seen = set()
        chain = []
        while q not in seen:
            seen.add(q)
            chain.append(q)
            if e.kind(q) == "lever":
                return chain, ()
            if q in e.rec:
                parents, _, _ = _return(e, q, None)
            else:
                parents = e.pin(q)
            if len(parents) != 1:
                return chain, parents
            (q,) = parents
        raise lvs.RuleError("HYBRID.TIMING", q, "closed oscillator branch without a merge")

    feeds = e.pin(root)
    _require(len(feeds) == 2, root, "oscillator requires manual and ring drives")
    paths = [trace(p) for p in feeds]
    manual = _sole((chain for chain, _ in paths if chain[-1] == clock), root)
    output, arms = _sole(((chain, parents) for chain, parents in paths if chain[-1] != clock), root)
    _require(len(arms) == 2 and e.kind(output[-1]) in lvs.TORCH, root, "missing oscillator inhibit")
    branches = [trace(p) for p in arms]
    _sole((chain for chain, _ in branches if chain[-1] == e.ctl), root)
    loop = _sole((chain for chain, pins in branches if set(pins) == set(feeds)), root)
    duration = sum(_delay(e, p) for p in [*output, *loop])
    _require(
        duration >= 8
        and duration * 4 == e.oscillator["period_gt"]
        and duration == e.osc_stats["half_rt"],
        root,
        "incorrect free-running period",
    )
    return manual[0], duration


def _contacts(e):
    states = {r["q"]: r for r in e.reg.values()}
    returns = {r.get("receiver", r["q"]): r for r in e.reg.values() if "observer" in r}
    model = getattr(e, "hybrid_rom", None)
    equations = model.eq if model else {}
    deps = {}
    costs = {}
    shafts = {}
    root = tuple(e.oscillator["root"])
    manual, ring_half = _ring(e)
    # Some two-deck register copies expose door and bulb as distinct DAG
    # devices. They must not pay a second, collapsed copy of the same delay.
    exposed = {}
    for link in e.toggle_copies.values():
        reader, bulb, door = (link[k] for k in ("reader", "receiver", "source"))
        parents, delay, shaft = _return(e, reader, None)
        _require(
            shaft["actuator"] == door and lvs.shift(reader, e.facing(reader)) == bulb,
            reader,
            "copy endpoint does not match its physical source",
        )
        exposed[reader] = ((bulb,), 1)
        exposed[bulb] = ((door,), delay - 1)
        exposed[door] = (parents, 0)
        shafts[reader] = shaft
    # Keep the actual junctions. Their independent links must reduce to
    # exactly the ordered input arcs seen by timing and strength lowering.
    for p, (op, parents, _, delay) in equations.items():
        if op == "max":
            deps[p], costs[p] = parents, 0
    for p in e.order:
        kind = e.kind(p)
        delta = _delay(e, p)
        if p in exposed:
            fan, delta = exposed[p]
        elif p in e.rec:
            fan, delta, shafts[p] = _return(e, p, returns.get(p))
        elif p in states or kind in ("lever", lvs.TIE, "composter", "redstone_block"):
            fan = ()
        elif model and p in model.devices:
            _, fan, _, specified = equations[p]
            _require(specified == delta, p, "incorrect strength delay")
        elif p in e.bulb_reads:
            fan = (lvs.shift(p, e.facing(p)),)
        elif kind == "comparator":
            side = _sole(
                (
                    q
                    for q in e.driven[p]
                    if e.kind(q) in lvs.DIODES
                    and e.dirs[q][0] * e.dirs[p][0] + e.dirs[q][2] * e.dirs[p][2] == 0
                ),
                p,
            )
            fan = (*e.pin(p), side)
        else:
            fan = e.pin(p)
            if p == root:
                fan = (manual,)
        deps[p] = tuple(fan)
        costs[p] = delta
        flattened = tuple(
            r
            for q in fan
            for r in (equations[q][1] if q in equations and equations[q][0] == "max" else (q,))
        )
        _require(flattened == e.inputs_by_device[p], p, "hidden, reversed or missing timing input")
        _require(e.delay.get(p, 0) == delta, p, "stated delay does not match physical components")
    for r in e.reg.values():
        if "d" in r:
            latch = r.get("master", r["q"])
            _require(e.pin(latch) == (r["d"],), latch, "D is not the actual register input")
    return deps, costs, shafts, ring_half


def _capture(e, order, deps, costs, *, reported=True):
    """Independent edge schedule from the physical manual clock electrode."""
    clock = _sole((p for p, k in e.inputs.items() if k == e.clock), None)
    edges = {clock: (0, 0)}
    idle = {clock: False}
    for p in order:
        if p == clock:
            continue
        controls = [q for q in deps[p] if q in edges]
        if not controls:
            continue
        if len(controls) == 2:
            # Only a normally low and normally high branch of the same
            # raw edge can produce the single write opportunity.
            a, b = sorted(controls, key=idle.get)
            _require(
                e.kind(p) in lvs.TORCH
                and not idle[a]
                and idle[b]
                and edges[a][0] == edges[a][1]
                and edges[b][0] == edges[b][1],
                p,
                "nonmonotone pulse source",
            )
            opened, closed = edges[b][0], edges[a][0]
            _require(closed - opened == 4, p, "wrong pulse width")
            idle[p] = False
        else:
            q = _sole(controls, p)
            opened, closed = edges[q]
            idle[p] = idle[q] != (e.kind(p) in lvs.TORCH)
        if costs is None:
            delay = _return(e, p, None)[1] if p in e.rec else _delay(e, p)
        else:
            delay = costs[p]
        edges[p] = (opened + delay, closed + delay)
    windows = {}
    for r in e.reg.values():
        q = r["q"]
        if "master" in r:
            master, slave = (e.locks[r[key]] for key in ("master", "slave"))
            _require(
                not idle[master]
                and idle[slave]
                and edges[master] == edges[slave]
                and edges[master][0] == edges[master][1]
                and (not reported or edges[master] == (r["master_rt"], r["slave_rt"])),
                q,
                "physical clock phases differ from the paired cut",
            )
            windows[q] = edges[slave]
        else:
            gate = r.get("gate", r.get("lock"))
            _require(
                (not reported or edges[gate] == (r["open_rt"], r["close_rt"]))
                and edges[gate][1] - edges[gate][0] == 4,
                q,
                "incorrect write window",
            )
            windows[q] = edges[gate]
    starts = {opening for opening, _ in windows.values()}
    _require(len(starts) == 1, clock, "misaligned aperture")
    launch = starts.pop()
    origin = edges[tuple(e.oscillator["root"])][0] if e.oscillator else 0
    return windows, edges, origin, launch


def _path(sink, values, predecessor, costs, e):
    steps = []
    point = sink
    while point is not None:
        steps.append([*point, e.kind(point), costs[point]])
        point = predecessor.get(point)
    steps.reverse()
    transit = sum(row[-1] for row in steps)
    return dict(
        start_rt=values[sink] - transit, arrival_rt=values[sink], transit_rt=transit, steps=steps
    )


def audit(e, physical):
    """Check all data, gate and readout paths, including both arrival bounds."""
    _require(
        e.oscillator and physical.stats["cts"].get("bank_pulses"),
        None,
        "this path check requires an autonomous mixed bank",
    )
    deps, costs, shafts, ring_half = _contacts(e)
    order = tuple(TopologicalSorter(deps).static_order())
    windows, edges, origin, launch = _capture(e, order, deps, costs)
    first, last = {}, {}
    best, worst = {}, {}
    for p in order:
        if p in windows:
            first[p] = windows[p][0] + costs[p]
            last[p] = windows[p][1] + costs[p]
            continue
        if not deps[p] and p not in edges:
            last[p] = 0
        early = min(((first[q], q) for q in deps[p] if q in first), default=None)
        late = max(((last[q], q) for q in deps[p] if q in last), default=None)
        if early is not None:
            time, best[p] = early
            first[p] = time + costs[p]
        if late is not None:
            time, worst[p] = late
            last[p] = time + costs[p]
    hold = []
    setup = []
    terminals = []
    gate_margins = []
    for r in e.reg.values():
        q = r["q"]
        begin, end = windows[q]
        points = (
            (("d", 2),)
            if "master" in r
            else ((("gate", 0),) if "gate" in r else (("d", 1), ("lock", 0)))
        )
        margins = []
        for role, tail in points:
            p = r[role]
            if p in first:
                slack = first[p] - end
                margins.append(slack)
                hold.append((slack, p, q))
                if "master" not in r:
                    gate_margins.append(slack)
            if p in last:
                setup.append((last[p] - begin + tail, p, q, tail))
            terminals.append([q, role, p, first.get(p), last.get(p)])
        _require(min(margins, default=None) == r["hold_rt"], q, "reported hold differs")
    feedback, slow, _, suffix = max(setup)
    minimum, fast, _ = min(hold, default=(None, None, None))
    outputs = (*e.outputs.values(), *windows, *(v["relay"] for v in e.toggle_copies.values()))
    readout = max(last[p] for p in outputs) - origin
    insertion = launch - origin
    half = (max(36, feedback + 12, readout + 12, 2 * (insertion + 6)) + 1) // 2
    tree = physical.stats["cts"]
    bounds = dict(
        feedback_rt=feedback,
        min_bank_hold_rt=min(gate_margins, default=None),
        insertion_rt=insertion,
        readout_rt=readout,
        min_half_rt=half,
    )
    _require(
        all(tree[k] == v for k, v in bounds.items()), None, "reported period or path bound differs"
    )
    _require(
        ring_half >= half and tree["setup_slack_rt"] == 2 * ring_half - feedback,
        None,
        "physical ring is shorter than independent setup bound",
    )
    actual = {p: max(last.get(p, -1), edges.get(p, (-1, -1))[1]) for p in e.order}
    mismatch = next((p for p in e.order if actual[p] != e.arr[p]), None)
    _require(mismatch is None, mismatch, "settled arrival differs")
    _require(
        max(actual.values()) == physical.stats["delay_rt"], None, "wrong manual settling delay"
    )
    lamps = [last[p] + 2 for p in e.outputs.values() if e.kind(p) == lvs.LAMP]
    stable = max(max(actual.values()), max(lamps, default=0))
    _require(
        2 * stable <= physical.stats["settle_gt"], None, "manual sample before lamp extinction"
    )
    info = e.layout.get("program_rom") or {}
    launchers = []
    for key in info.get("address_q", ()):
        r = e.reg[key]
        reader = r.get("receiver", r["q"])
        if reader in shafts:
            launchers.append(dict(**shafts[reader], arrival_rt=last[reader]))
        else:
            launchers.append(dict(reader=reader, delay_rt=costs[reader], arrival_rt=last[reader]))
    rails = [
        dict(position=tuple(p), first_rt=first.get(tuple(p)), last_rt=last[tuple(p)])
        for p in info.get("rails", ())
    ]
    # Keep the complete two extreme witnesses and bind every other endpoint.
    payload = json.dumps(sorted(terminals), separators=(",", ":")).encode()
    return dict(
        format="minechip/hybrid-path-check-1",
        status="PASS",
        **bounds,
        delay_rt=max(actual.values()),
        min_hold_rt=minimum,
        launch_rt=launch,
        root_rt=origin,
        ring_half_rt=ring_half,
        manual_stable_by_gt=2 * stable,
        lamp_off_rt=max(lamps, default=0) - origin if lamps else None,
        devices=len(e.order),
        explicit_junctions=len(deps) - len(e.order),
        terminal_count=len(terminals),
        terminals_sha256=sha256(payload).hexdigest(),
        q_returns=dict(sorted(Counter(str(s["delay_rt"]) for s in shafts.values()).items())),
        address_returns=launchers,
        data_rails=rails,
        setup_suffix_rt=suffix,
        shortest_hold=_path(fast, first, best, costs, e) if fast is not None else None,
        longest_setup=_path(slow, last, worst, costs, e),
    )


def inspect(layout, blocks=None):
    e = lvs.Extractor(layout, blocks)
    return audit(e, e.extract())


def _decoder_phase(e, endpoints, arrivals):
    """All actual address arms must meet at every select and every voltage merge."""
    m = e.hybrid_rom
    signals = {p: (t, t, 1 << i) for i, (p, t) in enumerate(zip(endpoints, arrivals, strict=True))}
    full = (1 << len(endpoints)) - 1

    def trace(p):
        if p in signals:
            return signals[p]
        _require(
            e.kind(p) in lvs.TORCH | {"repeater"} and p not in e.locks,
            p,
            "unexpected input in the instruction decoder",
        )
        early, late, covered = None, None, 0
        for parent in e.pin(p):
            lo, hi, bits = trace(parent)
            early = lo if early is None else min(early, lo)
            late = hi if late is None else max(late, hi)
            covered |= bits
        delay = _delay(e, p)
        signals[p] = early + delay, late + delay, covered
        return signals[p]

    times = {}
    for channel in m.channels:
        for row in channel.rows:
            lo, hi, bits = trace(row.select)
            _require(bits == full and lo == hi, row.select, "unequal physical row-select arrivals")
            times[row.mask] = lo + _delay(e, row.mask)
    collector = set().union(*m.collectors.values())
    for p in m.order:
        if p not in collector or p in times:
            continue
        driven = [times[q] for q in m.eq[p][1] if q in times]
        if not driven:
            continue
        _require(min(driven) == max(driven), p, "skew at a physical word merge")
        times[p] = driven[0] + _delay(e, p)
    return [times[c.bus] for c in m.channels]


def address_phase(layout, blocks=None):
    """Recover the released address vector without any placement timing report.

    The actual clock arm lengths, Q return shafts and private nets determine
    both bounds. The common clock insertion is subtracted for a phase record
    that remains valid when an external STEP or RUN lead is repackaged.
    """
    from ..pnr import near_bank_lvs

    e = lvs.Extractor(layout, blocks)
    e.trace_devices()
    if layout.get("near_banks") or any(
        r.get("storage") == "locked_repeater" for r in e.reg.values()
    ):
        near_bank_lvs._cut(e)
    else:
        if e.oscillator:
            e.clock_source()
        e.order = tuple(TopologicalSorter(e.inputs_by_device).static_order())
    windows, _, _, launch = _capture(e, e.order, e.inputs_by_device, None, reported=False)
    info = layout["program_rom"]
    tags = info.get("address_q", ())
    endpoints = tuple(map(tuple, info.get("address_probes", ())))
    rows = info["address_z"]
    _require(
        len(tags) == len(set(tags)) == len(endpoints) == len(rows) > 0
        and endpoints == tuple((info["x"] + 1, info["y"], z) for z in rows)
        and all(b > a and not (b - a) % 2 for a, b in zip(rows, rows[1:])),
        None,
        "missing, duplicated or displaced address contact",
    )
    first, last = [], []
    paths = []
    for name, probe in zip(tags, endpoints, strict=True):
        _require(
            name in e.reg and e.kind(probe) == "repeater",
            probe,
            "address does not bind an actual registered bit",
        )
        register = e.reg[name]
        state = register["q"]
        p = probe
        chain = []
        inverted = False
        seen = set()
        while True:
            _require(p not in seen, p, "cyclic address leg")
            seen.add(p)
            if p in e.rec:
                _require(
                    p == register.get("receiver", state), p, "address crosses another Q return"
                )
                fan, delay, _ = _return(e, p, register)
            elif p == state:
                _require(
                    e.kind(p) == "repeater" and p in e.locks,
                    p,
                    "address starts outside the real storage cut",
                )
                fan, delay = (), _delay(e, p)
            else:
                _require(
                    e.kind(p) in lvs.TORCH | {"repeater"} and p not in e.locks,
                    p,
                    "non-unary or unregistered address source",
                )
                fan, delay = e.pin(p), _delay(e, p)
                inverted ^= e.kind(p) in lvs.TORCH
            chain.append([*p, delay])
            if p == state:
                break
            p = _sole(fan, p)
        _require(not inverted, probe, "inverted address endpoint")
        length = sum(step[-1] for step in chain)
        paths.append(chain)
        first.append(windows[state][0] - launch + length)
        last.append(windows[state][1] - launch + length)
    spacing = [(z - rows[0]) // 2 for z in rows]
    for i, q in enumerate(endpoints):
        _require(
            first[i] - first[0] == last[i] - last[0] == spacing[i],
            q,
            "address arrival differs from the physical decoder pitch",
        )
    bus = _decoder_phase(e, endpoints, first)
    return dict(
        format="minechip/registered-address-phase-1",
        status="PASS",
        first_rt=first,
        last_rt=last,
        offsets_rt=spacing,
        bus_rt=bus,
        selectors=len(e.hybrid_rom.selects),
        paths_sha256=sha256(json.dumps(paths, separators=(",", ":")).encode()).hexdigest(),
    )
