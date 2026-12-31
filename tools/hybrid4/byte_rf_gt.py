"""Exercise the actual electrode network in two equal-priority event orders.

Only timing from the physical network is counted. The settling estimate
never substitutes for a measured chip clock or a Java neighbor-call count.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from random import Random
from struct import Struct

from rededa.verify.ticks import Network
from tools.weave3_micro.meter import digest, require

from . import banked_voltage_clock, banked_voltage_gt, byte_lab_trace
from . import lab_io as io


def operations(spec):
    """Every physical word accepts both write modes and both read roles."""
    random = Random(0x4105)
    all_bits = (1 << spec.width) - 1
    read = spec.read_codes[0]
    seq = []
    for r, code in enumerate(spec.write_codes):
        seq.append((random.getrandbits(spec.width), code, read[r], 1))
    for r, code in enumerate(spec.write_codes):
        seq.append((all_bits, code, read[-1 - r], 0))
        seq.append((0 if r % 2 else all_bits, code, read[(r + 1) % spec.depth], 1))
        seq.append((0, code, read[r], 0))
    # A missing address cannot become a spare state or remove a proof input.
    for addr in sorted(set(range(1 << spec.write_bits)) - set(spec.write_codes)):
        seq.append((all_bits, addr, read[0], 1))
    for addr in sorted(set(range(1 << spec.read_bits[0])) - set(read)):
        seq.append((0, spec.write_codes[0], addr, 0))
    seq.append((0, 0, 0, 0))
    return seq


def _plan(e, clocked, ops, span):
    s = e.spec
    words = (0,) * s.depth
    baseline = (0,) * len(e.inputs)
    checks = []
    drives = []
    for i, (data, wa, ra, we) in enumerate(ops):
        fields = ((data, s.width), (wa, s.write_bits), (ra, s.read_bits[0]), (we, 1))
        pins = tuple((v >> j) & 1 for v, n in fields for j in range(n)) + (0,)
        start = 1 + 2 * i * span
        drives.extend(
            (start, p, 15 * b)
            for p, b, a in zip(clocked.inputs, pins, baseline, strict=True)
            if a != b
        )
        baseline = pins
        drives.extend(
            ((start + span, clocked.inputs[-1], 15), (start + 2 * span, clocked.inputs[-1], 0))
        )
        checks.append((data, wa, ra, we, False, words, words))
        after = tuple(
            data if we and code == wa else words[r] for r, code in enumerate(s.write_codes)
        )
        checks.append((data, wa, ra, we, True, words, after))
        words = after
    checks.append((0, 0, 0, 0, False, words, words))
    return drives, checks


def sweep(e, clocked, path, *, reverse, replay, span=350):
    """Check measured 4 RT pulses, arbitrary state retention and both read apertures."""
    require(type(span) is int and span >= 8, "invalid half-cycle budget")
    driver = banked_voltage_clock.validate(clocked, [e])
    devices = e.devices((0,) * e.spec.depth)
    require(
        devices.pop(e.clock).kind == "source" and not devices.keys() & driver.keys(),
        "multiple strobe drivers",
    )
    devices = dict(sorted((devices | driver).items(), reverse=reverse))
    live = {p: d.initial for p, d in devices.items()}
    ids = {p: i for i, p in enumerate(sorted(devices))}
    ops = operations(e.spec)
    drive, checks = _plan(e, clocked, ops, span)
    if reverse:
        drive.reverse()
    points = {}
    for (r, j), cell in e.cells.items():
        for name, p in (
            ("din", e.write_drive[r, j]),
            ("write", cell.write),
            ("feedback", cell.feedback),
            ("q", cell.junction),
            ("retained", cell.retained),
            ("sample", e.sample[r, j]),
            ("read", e.read_drive[r, j]),
            ("write_gate", e.masks[r, j]["write"]),
            ("feedback_gate", e.masks[r, j]["feedback"]),
            ("sense_gate", e.masks[r, j]["read"]),
            ("word", e.taps[j, "word", r]),
        ):
            points[j, name, r] = p
    for j in range(e.spec.lanes):
        points[j, "bus", None] = e.junctions[j]
        for k in range(4):
            points[j, "output", k] = e.outputs[4 * j + k]
    tracked = set(points.values()) | {clocked.pulse}
    old = {p: live[p] for p in tracked}
    stream = Struct("<IIB")
    raw = bytearray()
    active = defaultdict(list)
    classes = Counter()
    first = {}
    failures = Counter()
    high = 0
    windows = 0
    phase = 0

    def wrong(k, tag, site, wanted, actual):
        failures[tag] += 1
        first.setdefault(tag, dict(phase=k, site=site, wanted=wanted, observed=actual))

    def finish(k):
        nonlocal windows
        data, wa, ra, we, rise, prior, after = checks[k]
        moment = [(6, 15), (14, 0)] if rise else []
        if active[clocked.pulse] != moment:
            wrong(k, "one_shot", clocked.pulse, moment, active[clocked.pulse])
        digit = dict(zip(e.spec.read_codes[0], after, strict=True)).get(ra, 0)
        for (j, role, r), p in points.items():
            selection = bool(
                rise and we and r is not None and r < e.spec.depth and e.spec.write_codes[r] == wa
            )
            shift = 4 * j
            previous = prior[r] >> shift & 15 if selection else 0
            written = after[r] >> shift & 15 if selection else 0
            if role in ("q", "sample", "retained"):
                target = after[r] >> shift & 15
            elif role == "bus":
                target = digit >> shift & 15
            elif role == "din":
                target = data >> shift & 15
            elif role == "read":
                target = digit >> shift & 15 if e.spec.read_codes[0][r] == ra else 0
            elif role == "sense_gate":
                target = 15 * int(e.spec.read_codes[0][r] != ra)
            elif role == "output":
                target = 15 * int(digit >> (shift + r) & 1)
            else:
                target = live[p]
            if role == "write_gate":
                windows += int(selection)
            wanted = byte_lab_trace.window(role, selection, previous, written, old[p], target)
            got = [x for _, x in active.get(p, ())]
            if got != wanted:
                wrong(k, role, p, wanted, got)
            if live[p] != target:
                wrong(k, "unsettled-" + role, p, target, live[p])
            if selection and role in ("write_gate", "feedback_gate"):
                a, b, c = e.metrics["aperture_rt"]
                if role == "feedback_gate":
                    a = c = b
                exact = [(2 * (a + 3), wanted[0]), (2 * (c + 7), wanted[1])]
                if active[p] != exact:
                    wrong(k, "skew-" + role, p, exact, active[p])
        for p in active:
            old[p] = live[p]
        active.clear()

    class Observe:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            nonlocal high, phase
            step, dt = divmod(net.now - 1, span)
            while phase < step:
                finish(phase)
                phase += 1
            if p in tracked:
                active[p].append((dt, value))
            require(live[p] != value, "repeated model event")
            live[p] = value
            high = max(high, dt)
            classes[devices[p].kind] += 1
            raw.extend(stream.pack(net.now, ids[p], value))
            if len(raw) >= 65536:
                record(raw)
                raw.clear()

    with banked_voltage_gt._raw(path, replay) as record:
        net = Network(devices, event_limit=10_000_000, monitor=Observe(), trace_limit=2)
        run = net.run(drive, len(checks) * span)
        record(raw)
    while phase < len(checks):
        finish(phase)
        phase += 1
    require(
        windows == sum(we and wa in e.spec.write_codes for _, wa, _, we in ops) * e.spec.lanes,
        "missing word aperture",
    )
    bad = bool(failures or run["pending"] or run["warning_counts"])
    return dict(
        status="REJECT" if bad else "SCREENED",
        scored=False,
        java=False,
        reverse=reverse,
        span_gt=span,
        operations=len(ops),
        controls_sha256=io.sha(ops),
        duration_gt=len(checks) * span,
        last_event_gt=high,
        windows=windows,
        tracked_physical_sites=len(tracked),
        role_bindings=len(points),
        transitions=dict(classes),
        errors=dict(failures),
        first=first,
        pending=run["pending"],
        warnings=run["warning_counts"],
        actual_order_sha256=io.sha(list(devices)),
        index_sha256=io.sha(sorted(devices)),
        trace_sha256=digest(path),
    )
