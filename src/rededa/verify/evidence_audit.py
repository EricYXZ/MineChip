"""Replay the Java harness's settled probes and its coordinate-bound events.

This is an observation check. A settled logic graph does not determine neighbor
call counts, CPU time or all internal glitches. Only instrumented endpoints get
an exact transition check. Activity outside them has necessary lower bounds.
"""

from __future__ import annotations

from collections import Counter
from graphlib import TopologicalSorter

from .. import anvil, lvs


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def required_chunks(commands):
    """LabPlan uses floor division on both axes, including reversed fills."""
    chunks = set()
    for line in commands:
        if line.startswith("setblock "):
            _, x, _, z, _ = line.split(" ", 4)
            chunks.add((int(x) // 16, int(z) // 16))
        elif line.startswith("fill "):
            _, x, _, z, a, _, b, _ = line.split(" ", 7)
            x, a = sorted((int(x) // 16, int(a) // 16))
            z, b = sorted((int(z) // 16, int(b) // 16))
            _require((a - x + 1) * (b - z + 1) <= 65536, "oversized chunk rectangle")
            chunks.update((i, j) for i in range(x, a + 1) for j in range(z, b + 1))
    _require(chunks, "no construction chunks")
    return chunks


def check_tickets(commands, tickets):
    """Verify persisted Java 26.4 forced tickets, before any reload can top them up."""
    needed = required_chunks(commands)
    found = set()
    for row in tickets:
        coord = tuple(map(int, row["chunk_pos"]))
        _require(
            str(row["type"]) == "minecraft:forced"
            and int(row["level"]) == 31
            and len(coord) == 2
            and coord not in found,
            f"invalid or duplicate forced chunk ticket {coord}",
        )
        found.add(coord)
    _require(
        needed == found,
        f"forced chunk tickets differ at {min(needed ^ found, default=None)} "
        f"({len(needed - found)} missing, {len(found - needed)} extra)",
    )
    return len(needed)


def _columns(words):
    # The least-significant bit is the earliest vector in each packed lane.
    return [int("".join(reversed(col)), 2) for col in zip(*words, strict=True)]


def _hold(data, edges, mask, initial):
    """Evaluate a physical sampler through all rising edges, including idle gaps."""
    writes = edges | 1
    values = data & edges
    if not edges & 1:
        values |= initial
    shift = 1
    while shift < mask.bit_length():
        values |= (values << shift) & ~writes & mask
        writes |= (writes << shift) & mask
        shift *= 2
    return values


def _block(raw):
    name, props = anvil._parse(raw)
    return name, {**anvil._defaults(name), **props}


def _boolean(value):
    return "true" if value else "false"


class Circuit:
    """Recover the device DAG once. Keep clock cones omitted from the SAT miter."""

    def __init__(self, layout):
        extract = lvs.Extractor(layout)
        phy = extract.extract()
        self.deps = phy.deps
        self.order = tuple(TopologicalSorter(self.deps).static_order())
        self.kinds = extract.kinds
        self.subtract = extract.subtract
        self.hybrid_rom=extract.hybrid_rom
        self.pulses = {
            p for p, node in phy.ids.items() if phy.graph["nodes"][node][0] == "TRUE"
            and not (self.hybrid_rom and p in self.hybrid_rom.devices)
        }
        self.mixed = bool(phy.stats["cts"].get("bank_pulses"))
        self.captures = tuple(extract.sample_pins)
        self.inputs = [tuple(pos) for pos in layout["inputs"].values()]
        self.clock = self.inputs[-1] if layout.get("clock") else None
        self.paths = [phy.stats["clock_paths"][k] for k in layout["registers"]]
        self.masters = {p["master"]: p["q"] for p in self.paths if "master" in p}
        self.trunk = phy.graph.get("clock_link", {})
        self.probes = [tuple(c["pos"]) for c in layout["cells"]]
        self.taps = [
            p["q"] if "lock" in p or p.get("storage")=="copper_bulb" else extract.rec[p.get("receiver", p["q"])][0]
            for p in self.paths
        ]
        taps = set(self.taps)
        self.shared_taps = {i for i, pos in enumerate(self.probes) if pos in taps}
        self.devices = {
            pos: _block(extract.b[pos])
            for pos in self.taps + ([self.clock] if self.clock else [])
            + [watch["pos"] for watch in self.trunk.get("probes", ())]
        }
        self.probe_types = []
        copies = {link["receiver"] for link in extract.toggle_copies.values()}
        for p in self.probes:
            kind = self.kinds[p]
            binary_comparator = (p in self.subtract or p in extract.bulb_reads or p in extract.rec
                                 or (self.hybrid_rom and p in self.hybrid_rom.devices and kind=="comparator"))
            _require(
                p in self.deps and (kind in lvs.TORCH | {"repeater"} or binary_comparator or p in copies),
                f"unsupported settled probe {kind} at {p}",
            )
            self.probe_types.append("torch" if kind in lvs.TORCH else "bulb" if p in copies else kind)
        _require(len(set(self.probes)) == len(self.probes), "duplicate settled probe")

    def levels(self, drives, states, mask, *, during_write=False, captured=None, strengths=None):
        """At settle a one-shot is low. During a write it is a positive pulse.

        A locked high-phase master holds the captured D, which equals the new
        slave Q. For SRAM, the sampler D substitution is only valid at setup.
        """
        v = dict(zip(self.inputs, drives, strict=True))
        for p, state in zip(self.paths, states, strict=True):
            v[p["q"]] = state
            if "slave" in p:
                v[p["slave"]] = state
        if during_write:
            v.update(dict.fromkeys(self.pulses, mask))
        if captured is not None:
            v.update(captured)
        if self.hybrid_rom:
            from .hybrid_levels import Packed
            hybrid=Packed(self.hybrid_rom,mask)
        for p in self.order:
            if p in v:
                continue
            if self.hybrid_rom and p in self.hybrid_rom.devices:
                v[p]=hybrid.evaluate(p,v)
                continue
            if p in self.subtract:
                rear, side = self.deps[p]
                v[p] = v[rear] & ~v[side]
                continue
            value = 0
            for q in self.deps[p]:
                value |= v[q]
            if self.kinds[p] in lvs.TORCH:
                value ^= mask
            if p in self.masters:
                high = v[self.clock]
                value = (value & ~high) | (v[self.masters[p]] & high)
            v[p] = value
        if strengths is not None and self.hybrid_rom:
            strengths.update((p, hybrid.words[p]) for p in self.probes if p in hybrid.words)
        return v

    def predict(self, cases, initial, *, retained=None):
        return Prediction(self, cases, initial, retained)


class Prediction:
    """Packed replay of one complete settled program, reusable across reloads."""

    def __init__(self, circuit, cases, initial, retained=None):
        self.circuit = circuit
        self.cases = cases
        self.initial = initial
        count = len(cases)
        mask = (1 << count) - 1
        drives = _columns([row[0] for row in cases])
        states = _columns([row[2] for row in cases])
        high = drives[-1] if circuit.clock else 0
        self.rising = high & ~(high << 1)
        self.unlocks = []
        before = [
            ((s << 1) & mask) | int(q) for s, q in zip(states, initial[2], strict=True)
        ]
        self.retained = {}
        captured = {}
        if circuit.pulses:
            setup = circuit.levels(drives, before, mask, during_write=True)
            for p in circuit.captures:
                value = _hold(
                    setup[p], self.rising, mask, 0 if retained is None else retained[p]
                )
                captured[p] = value
                self.retained[p] = value >> (count - 1)
            for p in circuit.paths:
                if "lock" in p:
                    grant = ~setup[p["lock"]]
                elif p.get("storage") == "copper_bulb":
                    grant = setup[p["gate"]]
                else:
                    _require("master" in p, "unknown synchronous storage cut")
                    grant = mask
                self.unlocks.append(self.rising & grant)
        else:
            self.unlocks = [self.rising] * len(states)
        for n, (old, new, grant) in enumerate(
            zip(before, states, self.unlocks, strict=True)
        ):
            _require(
                not (old ^ new) & ~grant,
                f"Q probe {n} changed without a physical write",
            )
            if circuit.mixed:
                p = circuit.paths[n]
                if p.get("storage") == "copper_bulb":
                    _require(grant == old ^ new, f"Q probe {n} differs from pulsed copper gate")
                elif "lock" in p:
                    _require(not (new ^ setup[p["d"]]) & grant,
                             f"Q probe {n} differs from selected D")
        self.copper_power={}
        for n,path in enumerate(circuit.paths):
            if path.get("storage")=="copper_bulb" and not circuit.mixed:
                setup = circuit.levels(drives, before, mask)
                grant = self.rising & ~setup[path["mask"]] if "mask" in path else self.rising
                _require(grant == before[n] ^ states[n], f"Q probe {n} differs from copper gate")
                power = _hold(grant, self.rising, mask, 0) & high
                self.copper_power[n] = (power, (power ^ (power << 1)) & mask)
        strengths = {}
        settled = circuit.levels(drives, states, mask, captured=captured, strengths=strengths)
        readings = []
        for p in circuit.probes:
            if p in strengths:
                # Probe.read reports the block entity's output, including
                # differences between two nonzero comparator strengths.
                planes = [format(v, f"0{count}b")[::-1] for v in reversed(strengths[p])]
                readings.append("".join(
                    format(int("".join(bits), 2), "x") for bits in zip(*planes, strict=True)
                ))
            else:
                readings.append(format(settled[p], f"0{count}b")[::-1].replace("1", "f"))
        self.samples = (
            ["".join(row) for row in zip(*readings, strict=True)]
            if readings
            else [""] * count
        )

    def events(self, i):
        """Expected device changes by GT relative to DRIVE. Equal-GT order is free."""
        circuit = self.circuit
        old = self.cases[i - 1] if i else self.initial
        new = self.cases[i]
        events = {}

        def add(tick, signal, pos, **dynamic):
            block, props = circuit.devices[pos]
            events[tick, signal] = pos, block, {**props, **dynamic}

        if circuit.clock and old[0][-1] != new[0][-1]:
            add(0, "clock", circuit.clock, powered=_boolean(new[0][-1] == "1"))
            if circuit.trunk:
                from ..verify.clockline import transitions
                for gt, signal, pos, props in transitions(circuit.trunk, new[0][-1] == "1"):
                    add(gt, signal, pos, **props)
        for n,(power,change) in self.copper_power.items():
            if change & (1 << i):
                add(2*circuit.paths[n]["gate_rt"], f"Q{n}",circuit.taps[n],
                    powered=_boolean(power & (1 << i)),lit=_boolean(new[2][n]=="1"))
        if self.rising & (1 << i):
            for n, path in enumerate(circuit.paths):
                if n in self.copper_power:
                    continue
                if not (self.unlocks[n] & (1 << i)):
                    continue
                pos = circuit.taps[n]
                signal = f"Q{n}"
                q0 = _boolean(old[2][n] == "1")
                q1 = _boolean(new[2][n] == "1")
                if path.get("storage") == "copper_bulb":
                    # A masked one-shot always drops during the rising STEP
                    # vector. Its falling power edge leaves the new LIT value.
                    add(2 * path["open_rt"], signal, pos, lit=q1, powered="true")
                    add(2 * path["close_rt"], signal, pos, lit=q1, powered="false")
                elif "lock" in path:
                    opened = 2 * path["open_rt"]
                    add(opened, signal, pos, powered=q0, locked="false")
                    if q0 != q1:
                        add(opened + 2, signal, pos, powered=q1, locked="false")
                    add(2 * path["close_rt"], signal, pos, powered=q1, locked="true")
                elif q0 != q1:
                    # Slave, output repeater, then one observer per column level
                    # (one observer for a wall). A Java observer pulses for 2 GT.
                    arrival = 2 * (
                        path["slave_rt"] + 2 + path.get("column_height", 1)
                        + path.get("return_shift_rt", 0)
                    )
                    add(arrival, signal, pos, lit=q1, powered="true")
                    add(arrival + 2, signal, pos, lit=q1, powered="false")
        return events

    def check_probe(self, i, observed, label):
        expected = self.samples[i]
        if observed != expected:
            if len(observed) != len(expected):
                raise ValueError(f"{label}: invalid internal probe count")
            j = next(j for j, (a, b) in enumerate(zip(observed, expected)) if a != b)
            raise ValueError(
                f"{label}: internal probe {j} at {self.circuit.probes[j]} "
                f"reads {observed[j]!r}, expected {expected[j]!r}"
            )

    def check_activity(self, i, counts, label):
        """Bound counters using distinct sampled devices and recorded changes."""
        previous = self.cases[i - 1] if i else self.initial
        inputs, outputs, _ = self.cases[i]

        def changes(a, b):
            return sum(x != y for x, y in zip(a, b, strict=True))

        switches = changes(inputs, previous[0])
        lamps = changes(outputs, previous[1])
        transitions = self.events(i)
        times = Counter(t for t, k in transitions if k != "clock")
        known = Counter(
            block for (_, key), (_, block, _) in transitions.items() if key != "clock"
        )
        # A repeater used as both a Q sensor and a cell probe contributes
        # through its exact Q events only, never twice.
        changed = Counter()
        if i:
            changed.update(
                self.circuit.probe_types[j]
                for j, (a, b) in enumerate(zip(self.samples[i - 1], self.samples[i]))
                # Meter.changed counts block-state writes. A nonzero voltage
                # change alone may only update the comparator block entity.
                if (a == "0") != (b == "0") and j not in self.circuit.shared_taps
            )
        total = counts["changes"]
        peak = counts["max_changes_per_gt"]
        last = counts["until_last_change_gt"]
        classified = sum(v for k, v in counts.items() if k.endswith("_changes"))
        _require(
            total >= classified + switches + lamps
            and total <= peak * (last + 1)
            and peak >= max(switches, max(times.values(), default=0))
            and last >= max(times, default=-1)
            and counts["repeater_changes"] >= known["repeater"] + changed["repeater"]
            and counts["torch_changes"] >= changed["torch"]
            and counts.get("observer_changes", 0) >= known["observer"]
            and counts.get("comparator_changes", 0) >= known["comparator"] + changed["comparator"]
            and counts["bulb_changes"]
            >= sum(v for k, v in known.items() if k.endswith("copper_bulb")) + 2 * changed["bulb"],
            f"{label}: activity counters contradict measured transitions",
        )


def check_events(rows, prediction, scheduled, initial, chunks, run):
    """Consume each mandatory event exactly once, allowing equal-GT permutations."""
    tick = int(initial["tick"])
    elapsed = int(initial["settled_gt"])
    quiet = int(initial["quiet_gt"])
    ready = tick - elapsed
    expected_start = [
        (ready, -1, "READY", f"{chunks} chunks at BLOCK_TICKING"),
        (ready, -1, "WAIT", "RELOAD"),
        (tick, -1, "SETTLED", f"elapsed={elapsed}, quiet={quiet}, writes=0"),
    ]
    _require(ready >= 0 and quiet == elapsed, f"{run}: unexpected startup activity")
    step = 0
    previous = -1
    pending = {}
    done = False
    start = None
    for row in rows:
        kind, detail = row["kind"], row["detail"]
        tick, i = int(row["tick"]), int(row["vector"])
        _require(
            tick >= previous and not done, f"{run}: event outside the trial timeline"
        )
        previous = tick
        if expected_start:
            _require(
                (tick, i, kind, detail) == expected_start.pop(0),
                f"{run}: incorrect startup event",
            )
        elif kind == "COMPLETE":
            _require(
                step == len(scheduled)
                and i == len(prediction.cases) - 1
                and row["tick"] == scheduled[-1][1]
                and detail == "all vectors",
                f"{run}: premature completion",
            )
            done = True
        elif kind in {"DRIVE", "SAMPLE"}:
            _require(
                step < len(scheduled)
                and scheduled[step] == (row["vector"], row["tick"], kind, detail),
                f"{run}: drive/sample event log differs",
            )
            if kind == "DRIVE":
                start = tick
                pending = prediction.events(i)
            elif pending:
                missed = min(pending)
                raise ValueError(
                    f"{run}: missing CLK or Q probe event {missed} at vector {i}"
                )
            step += 1
        else:
            label = f"{run}: incorrect CLK or Q probe event {kind} at vector {i}"
            _require(step % 2 == 1 and i == step // 2 and start is not None, label)
            expected = pending.pop((tick - start, kind), None)
            _require(expected is not None, label)
            pos, sep, raw = detail.partition(" Block{minecraft:")
            name, sep2, attrs = raw.partition("}")
            _require(sep and sep2 and attrs.startswith("["), label)
            device = (
                tuple(map(int, pos.split(", "))),
                name,
                anvil._parse(name + attrs)[1],
            )
            _require(device == expected, label)
    _require(done, f"{run}: incomplete event log")
