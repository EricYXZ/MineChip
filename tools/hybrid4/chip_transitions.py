"""Isolate ROM timing and project its intermediate words through the signed CPU DAG.

This is a diagnostic. Only the instruction decoder, analog collector and
converter run on the GT network. The CPU is a collection of independent
settled truth-table evaluations at already observed Q samples. The model
cannot certify silicon, replace Java counters or assert a speed gain.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from rededa.pnr import hex_program, program_bus, program_rom
from rededa.verify import evidence_audit, levels, lvs, preview
from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import digest, require

from . import chip_activity as activity, chip_lab_board as boards, lab_io as io


def _tile(info, words, *, balanced, profile=None):
    """Test one native replacement on the signed array pitch, without placing a CPU."""
    z = info["address_z"][0]
    geometry = dict(
        x=0,
        y=70,
        address_z=[p - z for p in info["address_z"]],
        data_z=[p - z for p in info["data_z"]],
    )
    require(
        profile is None or (balanced and profile == "balanced22"),
        "invalid isolated receiver profile",
    )
    options = {"folded": True} if profile == "balanced22" else {}
    if balanced:
        tile = hex_program.make(words, balanced=True, **options, **geometry)
        if options:
            require(tile["hex"].get("receiver") == profile, "different physical ADC profile")
    else:
        tile = program_rom.make(words, **geometry)
    inputs = {f"a{i}": [x + 1, y, z] for i, (x, y, z) in enumerate(tile["inputs"])}
    outputs = {f"d{i}": [x - 1, y, z] for i, (x, y, z) in enumerate(tile["outputs"])}
    shape = program_rom.Shape(len(inputs), len(outputs), balanced, balanced, **options)
    pins = dict(
        format="minechip/program-rom-1",
        direct=True,
        socket=True,
        mask_bits=shape.contacts,
        **geometry,
        **{k: tile[k] for k in ("inputs", "outputs", "size")},
        address_probes=list(inputs.values()),
        data_probes=[[x + 1, y, z] for x, y, z in tile["outputs"]],
    )
    if balanced:
        pins["hex"] = tile["hex"]
    pins["mask"] = program_bus.mask_map(pins)
    blocks = tile["blocks"][:]
    blocks.extend([*p, "lever[face=wall,facing=east]"] for p in inputs.values())
    blocks.extend([*p, "redstone_lamp"] for p in outputs.values())
    return dict(
        format="weave/3",
        top="receiver",
        inputs=inputs,
        outputs=outputs,
        registers={},
        events=[],
        program_rom=pins,
        blocks=blocks,
    )


def _extract(layout):
    pins = layout["program_rom"]
    e = lvs.Extractor(layout)
    e.extract()
    state = levels.settled(e, {}, layout.get("idle_state", {}))
    levels.passive_levels(e, state)
    all_devices = preview.devices_for(e, state)
    source = tuple(map(tuple, pins["address_probes"]))
    outputs = tuple(map(tuple, pins["data_probes"]))
    scope = {}
    todo = list(outputs)
    while todo:
        p = todo.pop()
        if p in scope:
            continue
        d = all_devices[p]
        if p in source:
            require(not d.initial, "address did not start at zero")
            scope[p] = Device("source")
            continue
        require(
            d.kind in ("source", "torch", "repeater", "compare", "subtract"),
            "non-combinational device in the ROM cut",
        )
        scope[p] = d
        todo.extend((*d.rear, *d.side))
    require(set(source) <= scope.keys(), "unconnected address bit")
    return source, outputs, scope, [e.arr.get(p, 0) for p in source]


def _steps(section, pc, words, delay, *, reverse=False, reverse_fanout=False):
    """Track all intermediate words by GT, not just the final logic samples."""
    source, out, devices, _ = section
    taps = {p: i for i, p in enumerate(out)}
    require(
        pc[0] == 0
        and all(devices[p].initial == 15 * (words[0] >> i & 1) for i, p in enumerate(out)),
        "incorrect physical initial word",
    )
    interval = 2048
    rows = [defaultdict(list) for _ in pc[1:]]
    events = []
    for k, (a, b) in enumerate(zip(pc, pc[1:])):
        edge = [
            (1 + interval * k + 2 * (d - min(delay)), p, 15 * ((b >> i) & 1))
            for i, (p, d) in enumerate(zip(source, delay, strict=True))
            if (a ^ b) >> i & 1
        ]
        events.extend(reversed(edge) if reverse else edge)
    counts = Counter()
    levels = {p: d.initial for p, d in devices.items()}

    class Watch:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            kind = devices[p].kind
            if kind in ("subtract", "compare"):
                kind = "comparator" if bool(value) != bool(levels[p]) else "level"
            counts[kind] += 1
            levels[p] = value
            if p in taps:
                k, t = divmod(net.now - 1, interval)
                rows[k][t].append((taps[p], value))

    if reverse_fanout:
        devices = dict(reversed(devices.items()))
    result = Network(devices, monitor=Watch(), event_limit=10_000_000).run(
        events, interval * len(rows)
    )
    require(not result["pending"] and not result["warning_counts"], "incomplete ROM transition")
    word = words[0]
    traces = []
    expected = np.zeros((len(rows), len(out)), dtype=np.int64)
    measured = np.zeros_like(expected)
    last_time = []
    for k, steps in enumerate(rows):
        records = []
        wanted = words[pc[k + 1]]
        delta = word ^ wanted
        for i in range(len(out)):
            expected[k, i] = (delta >> i) & 1
        for t, edits in sorted(steps.items()):
            for bit, value in edits:
                require(
                    value in (0, 15) and bool(word >> bit & 1) != bool(value),
                    "unrestored or repeated data edge",
                )
                word ^= 1 << bit
                measured[k, bit] += 1
            records.append((t, word))
        require(word == wanted, "wrong final word in the measured aperture")
        traces.append(records)
        last_time.append(records[-1][0] if records else 0)
    extra = measured - expected
    require(np.all(extra >= 0) and not np.any(extra % 2), "incomplete recovered bit")
    return (
        traces,
        extra,
        dict(
            clean_output_edges=int(expected.sum()),
            output_edges=int(measured.sum()),
            extra_output_edges=int(extra.sum()),
            extra_by_bit=extra.sum(axis=0).tolist(),
            setup_max_gt=max(last_time),
            setup_mean_gt=sum(last_time) / len(rows),
            counts=dict(counts),
            trajectory_sha256=io.sha(traces),
            arrival_rt=list(delay),
            estimated_local_calls=(activity._weighted(counts) + 6 * counts["level"]) / len(rows),
        ),
    )


def _walk(n):
    edges = [list(reversed(range(n))) for _ in range(n)]
    todo = [0]
    tour = []
    while todo:
        q = todo[-1]
        if edges[q]:
            todo.append(edges[q].pop())
        else:
            tour.append(todo.pop())
    require(
        len(tour) == n * n + 1 and len(set(zip(tour, tour[1:]))) == n * n,
        "incomplete directed address walk",
    )
    return tour


def _pressure(layout, circuit, samples, pc, words, traces, index, measured):
    """Allow each distinct recovered word to settle. No delay extrapolation."""
    # Register capture is simultaneous in the signed truth-table model.
    # At a GT where more than one bit arrives, present the whole word once.
    events = [(words[pc[0]], "0" * len(layout["registers"]))]
    first = []
    for k, states in enumerate(traces):
        first.append(len(events) - 1)
        q = samples[k][1]
        events.append((events[-1][0], q))
        events.extend((v, q) for _, v in states)
        require(events[-1][0] == words[pc[k + 1]], "output edge does not match instruction")
    count = len(events)
    probes = list(map(tuple, layout["program_rom"]["data_probes"]))
    width = len(probes)
    packed = evidence_audit._columns([q for _, q in events])
    bits = evidence_audit._columns([f"{word:0{width}b}"[::-1] for word, _ in events])
    all_high = (1 << count) - 1
    truth = circuit.levels(
        [0] * len(circuit.inputs), packed, all_high, captured=dict(zip(probes, bits, strict=True))
    )
    # Only charge the downstream cone. The local receiver, address control
    # and unequal binary-tail geometry are accounted in _steps, once each.
    affected = set(probes)
    for p in circuit.order:
        if any(q in affected for q in circuit.deps[p]):
            affected.add(p)
    factors = Counter()
    by_role = Counter()
    sites = Counter()
    for x, y, z, block, _, role in layout["blocks"]:
        p = x, y, z
        if p not in affected or p in probes:
            continue
        kind = activity._device(block)
        cost = activity.COST.get(kind, 0)
        if not cost:
            continue
        v = truth[p]
        changed = (v ^ (v >> 1)) & (all_high >> 1)
        if changed:
            by_role[role] += cost * changed.bit_count()
            factors[changed] += cost
            sites[role] += 1
    energy = np.zeros(count - 1, dtype=np.int64)
    for bits, weight in factors.items():
        wave = np.frombuffer(bits.to_bytes((count + 6) // 8, "little"), dtype=np.uint8)
        energy += np.unpackbits(wave, bitorder="little", count=count - 1).astype(np.int64) * weight
    per_cycle = np.add.reduceat(energy, first)
    require(
        int(energy.sum()) == sum(by_role.values()) and len(per_cycle) == len(samples),
        "double-counted downstream sensitivity",
    )
    return dict(
        word_changes=count - 1 - len(samples),
        sites=dict(sorted(sites.items())),
        modeled_calls_per_cycle=float(per_cycle.mean()),
        by_role={k: v / len(samples) for k, v in sorted(by_role.items())},
        correlation=activity._correlation(per_cycle[index], measured),
        by_edge=per_cycle.tolist(),
    )


def _permutation(section, pc, words, delay):
    tracks, excess, metrics = _steps(section, pc, words, delay)
    other, _, counts = _steps(section, pc, words, delay, reverse=True)
    require(metrics == counts and tracks == other, "order-sensitive receiver")
    return tracks, excess, metrics


def _phases(pins, timing):
    offset = [(p[2] - pins["address_probes"][0][2]) // 2 for p in pins["address_probes"]]
    origin = max(d - delta for d, delta in zip(timing, offset, strict=True))
    return [origin + t for t in offset]


def aligned_inlet(layout):
    """Price a physical arrival adjustment without modifying any signed file."""
    from rededa.pnr import hex_phase

    blocks = lvs.layout_blocks(layout)
    changes, before, after = hex_phase.plan(layout, blocks)
    pins = layout["program_rom"]
    require(list(after) == _phases(pins, before), "delay planner chose a different pressure target")
    plan = []
    for p, delay in sorted(changes.items()):
        raw = blocks[p]
        before_delay = int(raw.partition("delay=")[2][:1])
        require(1 <= before_delay < delay <= 4, "illegal retiming at the inlet")
        blocks[p] = raw.replace("delay=" + str(before_delay), "delay=" + str(delay))
        plan.append(dict(position=list(p), before=before_delay, after=delay))
    e = lvs.Extractor(layout, blocks)
    phy = e.extract()
    found = [e.arr[tuple(p)] for p in pins["address_probes"]]
    require(found == list(after), "retimed inlet cannot realize the requested arrival")
    cts = phy.stats["cts"]
    return dict(
        before_rt=list(before),
        requested_rt=list(after),
        actual_rt=found,
        edits=plan,
        feedback_rt=cts["feedback_rt"],
        max_readout_rt=cts["readout_rt"],
        min_half_rt=cts["min_half_rt"],
        setup_slack_rt=cts["setup_slack_rt"],
    )


def analyze(folder):
    """Binding plus a phase audit of the signed design and isolated alternatives."""
    folder = Path(folder)
    head = io.read(folder / "header.json")
    result = io.read(folder / "result.json")
    require(
        head["mode"] == "baseline" and digest(folder / "header.json") == result["header_sha256"],
        "expected the original baseline crossover",
    )
    edges, _ = boards.verify_anchor(folder / "A")
    root = folder / "B"
    pins = io.read(root / "program-rom.json")
    layout = io.read(root / "layout.json")
    words = [
        int(w, 16) for w in (root / "firmware/program.hex").read_text(encoding="ascii").splitlines()
    ]
    require(
        head["boards"]["B"]["layout_sha256"] == digest(root / "layout.json")
        and head["boards"]["B"]["image_sha256"] == digest(root / "firmware/program.hex")
        and head["edges"] == edges
        and layout["program_rom"] == pins,
        "altered placement, image or exposure",
    )
    main = [
        (folder / g["id"] / f"{i}B", r)
        for g in result["groups"]
        if g["valid"]
        for i, r in enumerate(g["runs"])
        if r["board"] == "B"
    ]
    require(len(main) == 4, "expected four scored hybrid takes")
    cases = []
    sequence = None
    for trial, row in main:
        metrics, samples, index, waves = activity._raw(trial, row)
        data = activity._csv(trial / "raw/rom-reads.csv")
        addresses = [0, *[int(d["address"]) for d in data]]
        names = [r["name"] for r in io.read(root / "osc.json")["registers"]]
        taps = [names.index(q) for q in pins["address_q"]]
        require(
            len(data) == len(samples) == edges
            and all(
                int(d["edge"]) == i
                and int(d["word"], 16) == words[addresses[i + 1]]
                and addresses[i + 1]
                == sum(int(samples[i][1][bit]) << j for j, bit in enumerate(taps))
                for i, d in enumerate(data)
            ),
            "unbound raw ROM observations",
        )
        require(sequence is None or (addresses, samples) == sequence, "different physical workload")
        sequence = addresses, samples
        cases.append(waves.sum(axis=1))
    measured = np.mean(cases, axis=0)
    original = _extract(layout)
    circuit = evidence_audit.Circuit(layout)
    aligned = _phases(pins, original[3])
    plans = {}
    for label, section in (
        ("signed", original),
        ("balanced", _extract(_tile(pins, words, balanced=True))),
        ("binary", _extract(_tile(pins, words, balanced=False))),
    ):
        for mode, delay in (("native", original[3]), ("aligned", aligned)):
            transitions, excess, metrics = _permutation(section, addresses, words, delay)
            plans[f"{label}-{mode}"] = dict(
                physical=metrics,
                extra_edge_correlation=activity._correlation(excess[index].sum(axis=1), measured),
                downstream=_pressure(
                    layout, circuit, samples, addresses, words, transitions, index, measured
                ),
            )
    ideal = [
        [(0, words[b])] if words[a] != words[b] else [] for a, b in zip(addresses, addresses[1:])
    ]
    return dict(
        format="minechip/receiver-pressure-1",
        scored=False,
        signed_crossover_sha256=digest(folder / "result.json"),
        layout_sha256=digest(root / "layout.json"),
        edges=edges,
        physical_inlet=aligned_inlet(layout),
        schedule=plans,
        simultaneous=_pressure(layout, circuit, samples, addresses, words, ideal, index, measured),
        measured_calls_per_cycle=result["metrics"]["B"]["calls_per_cycle"],
        scope="ROM-only GT plus settled downstream sensitivity. This omits inertial filtering, reconvergent hazards within the CPU, and physical integration costs.",
    )


def address_matrix(pins, words, *, perturb=False):
    """Cover every directed address pair once, including a hold for each address."""
    section = _extract(_tile(pins, words, balanced=True))
    path = _walk(len(words))
    target = _phases(pins, [0] * len(section[0]))
    checks = {}
    for key, delay in (("flat", [0] * len(target)), ("aligned", target)):
        _, extra, metrics = _permutation(section, path, words, delay)
        checks[key] = dict(**metrics, incorrect_pairs=int(np.any(extra, axis=1).sum()))
    if perturb:
        checks["perturbations"] = []
        for k in range(len(target)):
            for offset in (-1, 1):
                delay = target.copy()
                delay[k] += offset
                _, extra, metrics = _steps(section, path, words, delay)
                checks["perturbations"].append(
                    dict(
                        pin=k,
                        offset_rt=offset,
                        incorrect_pairs=int(np.any(extra, axis=1).sum()),
                        extra_edges=metrics["extra_output_edges"],
                    )
                )
    return dict(
        instructions_sha256=io.sha(words),
        walk_sha256=io.sha(path),
        directed_pairs=len(path) - 1,
        observations=checks,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--matrix", action="store_true", help="audit all directed address pairs")
    parser.add_argument("--image", type=Path, help="additional complete hex image for --matrix")
    parser.add_argument(
        "--perturb", action="store_true", help="try each inlet one RT early and late"
    )
    args = parser.parse_args(argv)
    if (args.image or args.perturb) and not args.matrix:
        parser.error("--image and --perturb require --matrix")
    report = analyze(args.folder)
    if args.matrix:
        root = args.folder / "B"
        pins = io.read(root / "program-rom.json")
        shape = program_rom.Shape.pins(pins)
        images = {"boot": root / "firmware/program.hex"}
        if args.image:
            images["additional"] = args.image
        records = {}
        for key, p in images.items():
            words = shape.validate([int(s, 16) for s in p.read_text(encoding="ascii").splitlines()])
            records[key] = address_matrix(pins, words, perturb=args.perturb)
        report["address_matrix"] = records
    io.freeze(args.out, report, args.out.exists())
    for key, d in report["schedule"].items():
        print(
            key,
            "extra edges",
            d["physical"]["extra_output_edges"],
            "settled downstream estimate",
            round(d["downstream"]["modeled_calls_per_cycle"], 2),
        )


if __name__ == "__main__":
    main()
