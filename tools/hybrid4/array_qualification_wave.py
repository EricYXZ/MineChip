"""Cross-check measured lamp transitions against signed device-event streams.

All paths are physical addresses and all times are relative to the actual
drive. A falling lamp is debited its four-GT release time, exactly as in the
meter. No fixed-span simulation is used to estimate a dynamic wall time.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import gzip
from struct import Struct

from rededa.export import anvil
from tools.weave3_micro.meter import _csv, digest, require

from . import byte_lab_interfaces as interface, byte_lab_vectors as v
from . import byte_rf_observe_stream as native, lab_io as io, meter

EVENT = Struct("<IIB")


def _index(board, directory, kind, reverse):
    i = int(reverse)
    if board.side == "A":
        data = io.read(directory / f"candidate-payload-{i}.json")
        path = directory / f"candidate-payload-{i}.bin.gz"
        order = data["physical_order_sha256"]
        counts = data["devices_by_kind"]
        expected = data["trace_sha256"]
    elif kind == "byte":
        source = directory / "inputs/aligned/exposure"
        receipt = io.read(source / "result.json")
        require(
            receipt["operations"] == io.sha(v.operations())
            and receipt["clocked"]["layout"] == board.core_hash,
            "unsigned byte workload or physical data path",
        )
        data = receipt["exposures"][i]
        path = source / f"events-{i}.bin.gz"
        order = data["order"]
        counts = data["kinds"]
        expected = data["trace"]
    else:
        source = directory / "inputs/pair"
        data = io.read(source / "result.json")["profiles"][i]["extended_voltage"]
        path = source / f"voltage-{i}.bin.gz"
        order = data["index_sha256"]
        counts = data["transitions"]
        expected = data["trace_sha256"]
    devices = interface._source(board) if kind == "byte" else native._devices(board)
    sorted_positions = sorted(devices)
    require(
        data["reverse"] is reverse
        and data["status"] == "SCREENED"
        and data["span_gt"] == board.fixture.period_gt
        and digest(path) == expected
        and io.sha(sorted_positions) == order,
        "wrong physical event order, half-cycle or candidate",
    )
    return path, devices, sorted_positions, counts, expected


def _instrument(board):
    """Tap the already recorded bus, read masks, retained Q and conversion cuts."""
    signals = defaultdict(list)
    if board.side == "B":
        for key, p in board.electrodes.items():
            lane, role, *part = key
            if role in (
                "q",
                "read",
                "write",
                "word",
                "write_gate",
                "sense_gate",
                "bus",
                "packed",
                "threshold",
                "residual",
                "correction",
            ):
                signals[p].append((lane, role, tuple(part)))
        for (r, j), p in board.q.items():
            signals[p].append((j, "sample_q", (r,)))
    else:
        for (r, j), p in board.q.items():
            signals[p].append((j // 4, "sample_q", (r, j)))
    return signals


def check(phases, frames):
    """One necessary wire change, with the correct sign, or no transition at all."""
    require(len(frames) == len(phases), "incomplete phase frame set")
    previous = "0" * len(phases[0].lamps)
    for i, (phase, frame) in enumerate(zip(phases, frames, strict=True)):
        expected = [
            (j, int(b))
            for j, (a, b) in enumerate(zip(previous, phase.lamps, strict=True))
            if a != b
        ]
        observed = sorted((j, bit) for delta, j, bit in frame)
        require(
            expected == observed and all(delta >= 0 for delta, _, _ in frame),
            f"extra, missing, or wrong output event at phase {i}",
        )
        previous = phase.lamps


def bounds(phases, frames, starts, *, both=True):
    """Record max per aperture and the transaction maximum with separate witnesses."""
    check(phases, frames)
    require(
        len(starts) == len(phases) and all(a < b for a, b in zip(starts, starts[1:])),
        "incomplete or unordered phase clocks",
    )
    worst = {}
    for i, (phase, frame) in enumerate(zip(phases, frames, strict=True)):
        if phase.rising:
            require(
                i and not phases[i - 1].rising and phases[i - 1].drive[:-1] == phase.drive[:-1],
                "missing matching setup before a rising clock",
            )
        origin = i - int(phase.rising)
        # Equal-GT events may arrive in the opposite queue order. Bind a
        # canonical witness while retaining the unedited source streams.
        for offset, j, value in sorted(frame):
            for name, dt in (
                ("rise" if phase.rising else "setup", offset),
                ("transaction", offset + starts[i] - starts[origin]),
            ):
                if name not in worst or dt > worst[name]["gt"]:
                    worst[name] = dict(
                        gt=dt,
                        rt=dt / 2,
                        phase=i,
                        first_phase=origin,
                        bit=j,
                        to=value,
                        drive=phase.drive,
                        offset_gt=offset,
                    )
    require(
        not both or worst.keys() == {"setup", "rise", "transaction"},
        "both apertures must change outputs",
    )
    return dict(
        worst=worst,
        transitions=sum(map(len, frames)),
        corrected_events_sha256=io.sha([sorted(f) for f in frames]),
    )


def model(board, folder, kind, phases, reverse):
    path, devices, order, counts, source = _index(board, folder, kind, reverse)
    span = board.fixture.period_gt
    frames = [[] for _ in phases]
    wires = {p: j for j, p in enumerate(board.drivers)}
    require(
        len(wires) == board.width and set(wires) <= devices.keys(), "missing physical output driver"
    )
    signals = _instrument(board)
    prior = 0
    seen = Counter()
    landmarks = {}
    latest = {}
    worst = {}
    with gzip.open(path, "rb") as stream:
        while block := stream.read(EVENT.size * 65536):
            require(len(block) % EVENT.size == 0, "truncated device event")
            for tick, idx, level in EVENT.iter_unpack(block):
                require(
                    0 < tick <= span * len(phases)
                    and tick >= prior
                    and idx < len(order)
                    and level <= 15,
                    "invalid raw device transition",
                )
                k, dt = divmod(tick - 1, span)
                if (prior - 1) // span != k:
                    latest.clear()
                prior = tick
                p = order[idx]
                seen[devices[p].kind] += 1
                for mark in signals.get(p, ()):
                    latest[mark] = (dt, p, level)
                if p not in wires:
                    continue
                j = wires[p]
                require(level in (0, 15), "unrestored binary output")
                frames[k].append((dt, j, level // 15))
                aperture = "rise" if phases[k].rising else "setup"
                if dt > worst.get(aperture, -1):
                    worst[aperture] = dt
                    lane = j // 4
                    landmarks[aperture] = sorted(
                        [
                            (at, role, part, pos, value)
                            for (channel, role, part), (at, pos, value) in latest.items()
                            if channel == lane
                        ]
                    )
    require(seen == Counter(counts), "incomplete device stream")
    report = bounds(phases, frames, [i * span for i in range(len(phases))])
    report.update(
        reverse=reverse,
        phases=len(phases),
        span_gt=span,
        trace_sha256=source,
        same_lane_last_changes_gt=landmarks,
        fixed_span=True,
        physical_changes=sum(n for k, n in seen.items() if k not in ("source", "wire", "lamp")),
    )
    return report, frames


def observed(directory, board, phases, current, bounds3d, air, config, kind):
    """Use the fresh signed installation, actual addresses, samples and every lamp watch."""
    from . import cold

    raw = directory / "raw"
    saved = io.read(directory / "result.json")
    trial = saved["take"]
    probes = board.comparators + board.locks
    sources = io.source(current, probes, air, observe=True)
    ledger = io.validate(
        raw,
        current,
        f"{kind}_{board.side}_0",
        sources,
        config,
        len(cold.chunks(bounds3d)),
        reload=False,
    )
    if kind == "file" and board.side == "B":
        plan = directory.parent / "plan.json"
        binding = directory.parent / "binding-B.json"
        signed = (
            saved["plan_sha256"] == digest(plan)
            and io.read(plan)["bindings"]["B"] == digest(binding)
            and saved["startup_sha256"] == digest(directory / "startup.json")
        )
    else:
        signed = saved["header_sha256"] == digest(directory / "header.json")
        if board.side == "B":
            signed &= saved["startup_sha256"] == digest(directory / "startup.json")
    require(
        saved["status"] == trial["status"] == "PASS"
        and saved["scored"] is False
        and signed
        and all(trial[key] == value for key, value in ledger.items())
        and trial["clean"]
        and trial["physical"]["status"] == "OBSERVED"
        and trial["physical"]["phases"] == len(phases)
        and trial["physical"]["frames"] == trial["ticks"] + 1
        and trial["physical"]["probe_count"] == len(probes)
        and not trial["all_extra_edge_pairs"]
        and not trial["all_outside_capture_edges"],
        "observation is unsigned, unclean, incomplete, or has an electrical failure",
    )
    require(
        current.late == board.fixture.late and current.blocks == board.fixture.blocks,
        "timing fixture does not reproduce the real installed material",
    )
    (initial,) = _csv(raw / "initial.csv")
    require(
        initial["observed"] == phases[0].lamps == "0" * board.width,
        "nonzero or unbound initial lamps",
    )
    timing, activity, gt, _ = meter._timing(raw, current, config, 0, len(phases), initial)
    counters = meter.counters(raw, timing, activity, trial["chunks"], 0, len(phases))
    require(
        sum(gt) == trial["ticks"] and all(trial[k] == value for k, value in counters.items()),
        "changed GT accounting",
    )
    starts = [int(t["start_tick"]) for t in timing]
    ends = [int(t["sample_tick"]) for t in timing]
    watches = [[] for _ in phases]
    live = list(initial["observed"])
    i, sampling = -1, False
    for event in _csv(raw / "events.csv"):
        name = event["kind"]
        j = int(event["vector"])
        if j < 0:
            continue
        tick = int(event["tick"])
        if name == "DRIVE":
            require(
                not sampling
                and j == i + 1
                and tick == starts[j]
                and event["detail"] == phases[j].drive,
                "missing or reordered stimulus",
            )
            i, sampling = j, True
        elif name == "SAMPLE":
            require(
                sampling and i == j and tick == ends[j] and "".join(live) == phases[j].lamps,
                "missing sample or incorrect lamp plateau",
            )
            sampling = False
        elif name.startswith("W") and name[1:].isdigit():
            bit = int(name[1:])
            if bit >= board.width:
                continue
            require(
                sampling and i == j and starts[i] <= tick <= ends[i], "out-of-phase output edge"
            )
            p, state = meter.parse(event["detail"])
            material, fields = anvil._parse(state)
            require(
                p == board.outputs[bit] and material == "redstone_lamp",
                "a registered output was moved or filtered",
            )
            high = fields["lit"] == "true"
            if live[bit] != str(int(high)):
                live[bit] = str(int(high))
                watches[i].append((tick - starts[i] - (0 if high else 4), bit, int(high)))
    require(i == len(phases) - 1 and not sampling, "truncated observation")
    for t, phase, row in zip(ends, phases, _csv(raw / "samples.csv"), strict=True):
        require(
            row["status"] == "PASS"
            and row["expected"] == ""
            and int(row["tick"]) == t
            and row["observed"] == phase.lamps
            and row["inputs"] == phase.drive,
            "unexpected answer, sample or drive in a blind observation",
        )
    report = bounds(phases, watches, starts)
    require(
        report["transitions"] == trial["output_edges"]
        and max(report["worst"][key]["rt"] for key in ("setup", "rise"))
        == trial["capture_delay_rt"],
        "lamp event count or release correction differs from the signed trial",
    )
    report.update(
        take=trial["take"],
        game="Java 26.4",
        phases=len(phases),
        calls=trial["neighbor_calls"],
        tested_blocks=len(board.blocks),
        frames=trial["physical"]["frames"],
        probes=len(probes),
        receipt_sha256=digest(directory / "result.json"),
        placement_sha256=digest(raw / "placement.txt"),
        fixture_sha256=io.sha(io.identity(board.fixture)),
        layout_sha256=io.sha(sorted(board.blocks.items())),
        timing_comparison=False,
        scored=False,
    )
    return report, watches, starts


def common(measured, actual, model_phases, predicted, starts):
    """Only the uninterrupted shared prefix is a direct hardware witness."""
    require(
        len(actual) == len(measured) == len(starts)
        and len(predicted) == len(model_phases)
        and measured[0].drive == "0" * len(measured[0].drive)
        and not any(measured[0].words)
        and not actual[0],
        "missing reference park",
    )
    n = 0
    for phase, other in zip(measured[1:], model_phases):
        if phase.pins != other.pins or phase.words != other.words:
            break
        n += 1
    n -= n % 2
    require(n > 0, "no complete shared transaction")
    verified = actual[1 : n + 1]
    report = bounds(measured[1 : n + 1], verified, starts[1 : n + 1], both=False)
    changed = [
        i
        for i, (a, b) in enumerate(zip(verified, predicted[:n], strict=True))
        if sorted(a) != sorted(b)
    ]
    report.update(
        operations=n // 2,
        phases=n,
        different_model_phases=len(changed),
        first_different_phase=changed[0] if changed else None,
        inputs_sha256=io.sha([p.drive for p in measured[1 : n + 1]]),
    )
    return report
