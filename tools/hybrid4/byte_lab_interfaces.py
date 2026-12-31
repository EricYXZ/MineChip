"""Replay the two distinct read interfaces against the same archived input changes.

The asynchronous report watches the original driver and an attached lamp.
The alternative consumes the complete, unfiltered input edge stream. It adds
a physical CAP network, a separate high/low aperture and 32 state elements.
No virtual filter is applied before a result is classified.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
from pathlib import Path
from struct import Struct

from rededa.verify import levels, preview, ticks
from tools.weave3_micro.meter import digest, require

from . import banked_voltage_gt as wave, byte_lab_board, byte_lab_receiver as receiver
from . import byte_lab_vectors as v, lab_io as io, retained_ring

EVENT = Struct("<IIB")
CAP_GT = 80


def _source(board):
    if board.side == "A":
        e = board.extractor
        initial = levels.settled(e, {}, {})
        levels.passive_levels(e, initial)
        return preview.devices_for(e, initial)
    devices = wave._devices(board.channels, False)
    require(devices.pop(board.clocked.pulse).kind == "source", "unbound voltage one-shot")
    return devices | board.control


def _edge_stream(path, board, devices, row):
    order = sorted(devices)
    require(
        io.sha(order) == row["order"] and digest(path) == row["trace"],
        "wrong archived electrode order or raw events",
    )
    ids = {p: j for j, p in enumerate(order)}
    taps = {ids[p]: j for j, p in enumerate(board.drivers)}
    q = {ids[p]: (r, j) for (r, j), p in board.q.items()}
    require(len(taps) == v.WIDTH and len(q) == len(board.q), "input contact count mismatch")
    counts = Counter()
    prior = 0
    events = 0
    span = row["span_gt"]
    with gzip.open(path, "rb") as f:
        while block := f.read(EVENT.size * 65536):
            require(len(block) % EVENT.size == 0, "truncated source waveform")
            for gt, p, value in EVENT.iter_unpack(block):
                require(
                    prior <= gt
                    and 0 < gt <= span * row["phases"]
                    and p < len(order)
                    and value <= 15,
                    "invalid raw GT, device or voltage",
                )
                prior = gt
                events += 1
                counts[devices[order[p]].kind] += 1
                if p in taps:
                    require(value in (0, 15), "output restoration lost")
                    yield gt, "read", taps[p], value
                if p in q:
                    yield gt, "state", q[p], value
    require(
        events == row["events"] and counts == Counter(row.get("changes", row.get("kinds"))),
        "incomplete archived activity ledger",
    )


def recover(board, folder, reverse):
    """Extract and check real outlet and Q events from the accepted direct trial."""
    name = "control" if board.side == "A" else "exposure"
    root = folder / "inputs" / "aligned" / name
    result = io.read(root / "result.json")
    cases = v.operations()
    row = result["exposures"][int(reverse)]
    phases = v.apply(cases)
    phases.append(v.park(phases[-1].words))
    require(
        row["reverse"] == reverse
        and result["operations"] == io.sha(cases)
        and row["span_gt"] == v.HALF_GT
        and row["phases"] == len(phases),
        "changed raw workload or timing",
    )
    devices = _source(board)
    live = [devices[p].initial for p in board.drivers]
    qs = {k: devices[p].initial for k, p in board.q.items()}
    extra = Counter()
    changes = Counter()
    first = {}
    frames = []
    phase = 0
    raw = []
    state = defaultdict(list)
    last_by_bit = {}

    def finish():
        step = phases[phase]
        edge = Counter(j for _, j, _ in raw)
        for j, value in enumerate(live):
            require(value == 15 * int(step.lamps[j]), "pre-capture data disagrees with signed port")
            if edge[j] > 1:
                extra["read"] += edge[j] - 1
                first.setdefault(
                    "read", dict(phase=phase, bit=j, edges=[(t, x) for t, k, x in raw if k == j])
                )
        for (r, j), value in qs.items():
            if board.side == "A":
                target = (step.words[r] >> j & 1) * 15
                lane = j // 4
            else:
                target = step.words[r] >> (4 * j) & 15
                lane = j
            require(value == target, "retention mismatch")
            if (r, j) in state:
                require(
                    step.enabled(r, lane) and state[r, j] == [target],
                    "unselected write, mispaired lock or recirculation glitch",
                )
        frames.append(tuple(raw))
        raw.clear()
        state.clear()

    for gt, which, key, value in _edge_stream(
        root / f"events-{int(reverse)}.bin.gz", board, devices, row
    ):
        position, offset = divmod(gt - 1, v.HALF_GT)
        while phase < position:
            finish()
            phase += 1
        if which == "read":
            require(live[key] != value, "repeated output event")
            require(last_by_bit.get(key) != gt, "sub-GT input cannot be safely serialized")
            last_by_bit[key] = gt
            raw.append((offset, key, value))
            live[key] = value
        else:
            require(qs[key] != value, "repeated Q event")
            state[key].append(value)
            qs[key] = value
        changes[which] += 1
    while phase < len(phases):
        finish()
        phase += 1
    if board.side == "A":
        require(
            extra["read"] == row["excess_edges"].get("output", 0),
            "direct binary hazard count changed",
        )
    expected = sum(
        sum(x != y for x, y in zip(old, new, strict=True))
        for old, new in zip(
            ["0" * v.WIDTH, *[p.lamps for p in phases[:-1]]], [p.lamps for p in phases], strict=True
        )
    )
    unnecessary = changes["read"] - expected
    require(unnecessary >= 0 and unnecessary % 2 == 0, "incomplete raw output transition pairs")
    return frames, dict(
        side=board.side,
        reverse=reverse,
        phases=len(phases),
        signals=dict(changes),
        raw_sha256=row["trace"],
        after_first_per_bit_phase=extra["read"],
        first=first,
        minimum_driver_edges=expected,
        driver_extra_edges=unnecessary,
        driver_extra_pairs=unnecessary // 2,
        states=len(qs),
        scheduled_inputs_sha256=io.sha(frames),
    )


def _devices(installed):
    eq, order, locks, delays = receiver.extract(installed)
    devices = {}
    for p in order:
        op, parents, _, delay = eq[p]
        kind = {"max": "wire", "lock": "repeater"}.get(op, op)
        value = 0
        if op not in {"source", "lock"}:
            value = devices[parents[0]].initial
            if op == "torch":
                value = 15 - value
        devices[p] = ticks.Device(
            kind,
            parents[:1],
            parents[1:],
            max(delay, 1),
            value,
            prioritize=retained_ring._priority(installed.blocks, p),
        )
    for lamp, reg in zip(installed.outputs, locks, strict=True):
        devices[lamp] = ticks.Device("lamp", (reg,))
    return devices, locks, delays


def _timeline(board, frames, extension):
    period = 2 * (v.HALF_GT + extension)
    seq = []
    for phase, edges in enumerate(frames):
        base = 1 + (phase // 2) * period + (phase % 2) * v.HALF_GT
        seq.extend((base + offset, board.sockets[j], value) for offset, j, value in edges)
    return period, seq


def simulate(board, frames, reverse, folder, *, registered, replay):
    """Use the whole raw edge stream, including transitions during a blind lock."""
    installed = receiver.Receiver(board) if registered else None
    cases = v.operations()
    golden = v.apply(cases)
    golden.append(v.park(golden[-1].words))
    require(len(frames) == len(golden), "unmatched direct drive phases")
    if registered:
        devices, locks, delays = _devices(installed)
        outputs = installed.outputs
        side_delay = [delays[src[1]] for _, src, _, _ in locks.values()]
        require(max(side_delay) * 2 + 6 < CAP_GT, "CAP does not fit all physical leaves")
    else:
        devices = {p: ticks.Device("source") for p in board.sockets}
        devices.update(
            {
                q: ticks.Device("lamp", (p,))
                for p, q in zip(board.sockets, board.outputs, strict=True)
            }
        )
        outputs = board.outputs
    period, drive = _timeline(board, frames, CAP_GT if registered else 0)
    cuts = []
    for n in range(len(cases)):
        start = 1 + n * period
        cuts.extend(
            ((start + v.HALF_GT - 1, 2 * n, False), (start + 2 * v.HALF_GT - 1, 2 * n + 1, False))
        )
        if registered:
            opening = start + 2 * v.HALF_GT
            drive.extend(((opening, installed.enable, 15), (opening + CAP_GT, installed.enable, 0)))
            cuts.extend(
                (
                    (opening + CAP_GT - 1, 2 * n + 1, True),
                    (opening + 2 * CAP_GT - 1, 2 * n + 1, False),
                )
            )
    cuts.append((len(cases) * period + v.HALF_GT, len(golden) - 1, False))
    devices = dict(sorted(devices.items(), reverse=reverse))
    if reverse:
        drive.reverse()
    indices = {p: i for i, p in enumerate(sorted(devices))}
    lights = {p: j for j, p in enumerate(outputs)}
    selected = {p: j for j, p in enumerate(locks)} if registered else {}
    gates = {src[1]: j for j, (_, src, _, _) in enumerate(locks.values())} if registered else {}
    require(not registered or len(gates) == v.WIDTH, "shared or missing lock")
    observed = defaultdict(list)
    live = [0] * v.WIDTH
    last = [0] * v.WIDTH
    reads = [0] * v.WIDTH
    stage = 0
    minimum = Counter()
    counts = Counter()
    extra = Counter()
    missing = Counter()
    bad = Counter()
    first = {}
    raw = bytearray()
    label = "registered" if registered else "direct"
    path = folder / f"{board.side}-{label}-{int(reverse)}.bin.gz"

    def check(cut):
        end, phase, cap = cuts[cut]
        target = [int(ch) * 15 for ch in golden[phase].lamps]
        if registered and not cap:
            target = last[:]
        for bit, wanted in enumerate(target):
            for name in ("lamp", "held", "gate") if registered else ("lamp",):
                history = observed[name, bit]
                if name == "gate":
                    high = registered and cap
                    close = registered and cut % 4 == 3
                    expected = [0] if high else [15] if close else []
                    if expected:
                        start = end - CAP_GT + 1
                        require(
                            history == [(start + 2 * side_delay[bit], expected[0])],
                            "unexpected physical CAP arrival",
                        )
                else:
                    expected = [wanted] if last[bit] != wanted else []
                actual = [value for _, value in history]
                minimum[name] += len(expected)
                counts[name] += len(actual)
                if actual != expected:
                    if len(actual) > len(expected):
                        extra[name] += len(actual) - len(expected)
                    elif len(actual) < len(expected):
                        missing[name] += len(expected) - len(actual)
                    else:
                        bad[name] += 1
                    first.setdefault(
                        name,
                        dict(
                            cut=cut,
                            phase=phase,
                            bit=bit,
                            prior=last[bit],
                            target=expected,
                            actual=history,
                        ),
                    )
            require(
                live[bit] == wanted and (not registered or reads[bit] == wanted),
                "read value not stable at cut",
            )
        last[:] = target
        observed.clear()

    class Watch:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            nonlocal stage
            while stage < len(cuts) and net.now > cuts[stage][0]:
                check(stage)
                stage += 1
            require(stage < len(cuts), "event after exposure")
            if p in lights:
                bit = lights[p]
                live[bit] = value
                observed["lamp", bit].append((net.now, value))
            if p in selected:
                bit = selected[p]
                require(not net.values[locks[p][1][1]], "word changed with CAP closed")
                reads[bit] = value
                observed["held", bit].append((net.now, value))
            if p in gates:
                observed["gate", gates[p]].append((net.now, value))
            raw.extend(EVENT.pack(net.now, indices[p], value))
            if len(raw) >= 65536:
                record(raw)
                raw.clear()

    with wave._raw(path, replay) as record:
        net = ticks.Network(devices, monitor=Watch(), event_limit=10_000_000, trace_limit=2)
        out = net.run(drive, cuts[-1][0])
        record(raw)
    while stage < len(cuts):
        check(stage)
        stage += 1
    require(not out["pending"] and not out["warning_counts"], "unfinished or unstable observer")
    return dict(
        interface=label,
        scored=False,
        java=False,
        status="REJECT" if first else "SCREENED",
        phase_cuts=len(cuts),
        duration_gt=cuts[-1][0],
        added_gt_per_operation=period - 2 * v.HALF_GT,
        raw_sha256=digest(path),
        electrode_order_sha256=io.sha(sorted(devices)),
        observed=dict(counts),
        minimum=dict(minimum),
        extra=dict(extra),
        missing=dict(missing),
        wrong=dict(bad),
        first=first,
    )


def run(folder, direct, *, replay=False):
    """Complete original and CAP interface studies on both raw event orders."""
    direct = Path(direct)
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        signed = io.read(direct / "selection.json")
        require(
            signed["protocol"] == "asynchronous_direct"
            and signed["roles"]["operations_sha256"] == io.sha(v.operations()),
            "different physical experiment",
        )
        for domain in ("control", "exposure"):
            name = f"aligned/{domain}/result.json"
            require(
                digest(direct / "inputs" / name) == signed["source_hashes"][name],
                "unbound physical exposure receipt",
            )
        trials = {}
        for side in "AB":
            board = byte_lab_board.Board(side)
            require(
                signed["boards"][side] == digest(direct / f"board-{side}.json")
                and io.read(direct / f"board-{side}.json")["contacts"]["details"]["core_sha256"]
                == board.core_hash,
                "changed electrical array",
            )
            observed = receiver.certify(board, folder / f"receiver-{side}", replay=replay)
            runs = []
            for reverse in (False, True):
                frames, source = recover(board, direct, reverse)
                raw = simulate(board, frames, reverse, folder, registered=False, replay=replay)
                held = simulate(board, frames, reverse, folder, registered=True, replay=replay)
                print(
                    side,
                    reverse,
                    "raw",
                    source["driver_extra_edges"],
                    "lamps",
                    raw["extra"],
                    "held",
                    held["extra"],
                    flush=True,
                )
                runs.append(dict(source=source, direct=raw, registered=held))
            trials[side] = dict(receiver=observed, orders=runs)
        require(
            all(
                trials["A"]["orders"][j]["direct"]["minimum"]
                == trials["B"]["orders"][j]["direct"]["minimum"]
                and trials["A"]["orders"][j]["registered"]["minimum"]
                == trials["B"]["orders"][j]["registered"]["minimum"]
                for j in range(2)
            ),
            "changed sampling workload",
        )
        return io.freeze(
            folder / "result.json",
            dict(
                format="minechip/byte-read-interfaces-1",
                status="DEFER",
                scored=False,
                java=False,
                selection=digest(direct / "selection.json"),
                cases=len(v.operations()),
                cap_extra_phases=2,
                cap_phase_gt=CAP_GT,
                boards=trials,
            ),
            replay,
        )
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(
                    reason=io.public(exc),
                    kind=type(exc).__name__,
                    inputs_sha256=digest(direct / "selection.json"),
                    files={
                        p.relative_to(folder).as_posix(): digest(p)
                        for p in folder.rglob("*")
                        if p.is_file()
                    },
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("direct", type=Path)
    args = parser.parse_args()
    print(run(args.folder, args.direct, replay=args.action == "replay")["status"])


if __name__ == "__main__":
    main()
