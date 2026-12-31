"""Streaming independent replay of post-GT level changes and latch events."""

from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache

from rededa.export import anvil
from tools.weave3_micro.meter import _csv, digest, require

from . import cold

PHASES = ("setup", "sample_rise", "sample_fall", "commit_rise", "commit_fall")


def _commit(front):
    n = len(front) // 2
    data = front[n:]
    product = "".join(str(int(x == t == "1")) for x, t in zip(front[:n], data, strict=True))
    return data + product + str(int("1" in product))


def _taps(drive):
    n = (len(drive) - 3) // 2
    a, b = drive[:n], drive[n : 2 * n]
    chosen = b if drive[-3] == "1" else a
    return a + chosen, dict(packed_a=a, packed_i=b, bus_x=a, bus_t=chosen)


def _schedule(board):
    active = set()
    require(board.group == 5 and len(board.vectors) % 5 == 0, "incomplete transfer group")
    for i in range(0, len(board.vectors), 5):
        pins = [d for d, _ in board.vectors[i : i + 5]]
        if all(d == "0" * len(board.inputs) for d in pins):
            continue
        require(
            [d[-2:] for d in pins] == ["00", "10", "00", "01", "00"]
            and len({d[:-2] for d in pins}) == 1,
            "unregistered control waveform",
        )
        active.add(i // 5)
    require(active, "empty transfer witness")
    return active


@lru_cache(maxsize=1024)
def _flags(s):
    kind, props = anvil._parse(s)
    require(
        kind in {"comparator", "repeater"} and props.get("powered") in ("false", "true"),
        "unreadable probe state",
    )
    return 15 * int(props["powered"] == "true") + 16 * int(props.get("locked") == "true")


def _physical(value):
    return (value & 16) | (15 if value & 15 else 0)


def _frame(rows, tick, vector, values, count, cmp_count):
    row = next(rows, None)
    require(
        row is not None
        and set(row) == {"gt", "vector", "delta", "calls"}
        and row["gt"] == str(tick)
        and row["vector"] == str(vector),
        f"missing or reordered GT level witness {tick}",
    )
    calls = list(map(int, row["calls"].split()))
    require(
        len(calls) == count and min(calls) >= 0 and row["calls"] == " ".join(map(str, calls)),
        "invalid section call counters",
    )
    edits = []
    previous = -1
    for item in row["delta"].split():
        key, raw = item.split("=")
        index, value = int(key), int(raw, 16)
        require(
            previous < index < len(values)
            and item == f"{index}={value:x}"
            and (0 <= value <= 15 if index < cmp_count else value in (0, 15, 16, 31))
            and values[index] != value,
            "invalid, repeated or redundant level delta",
        )
        edits.append((index, values[index], value))
        previous = index
        values[index] = value
    if vector < 0:
        require(not any(calls) and len(edits) == len(values), "incomplete startup probe image")
    return edits, calls


class Tracker:
    """Fold the level sidecar into the same ordered watch, GT and phase stream."""

    def __init__(self, path, board, spec, probes, config):
        from .bridge_trace import _adc_outputs, _holds

        self.path, self.board, self.spec = path, board, spec
        self.active = _schedule(board)
        cmps, locks = cold._pins(board)
        mode = config["levelTrace"]["mode"]
        self.standalone = mode == "observe"
        require(
            config["levelTrace"] == spec.settings(board, cmps, locks, mode)
            and probes == cmps + locks,
            "changed physical trace contract",
        )
        self.probes = probes
        self.ids = {p: i for i, p in enumerate(probes)}
        self.cmp_count = len(cmps)
        self.values = [-1] * len(probes)
        self.banks = {
            name: tuple(self.ids[p] for p in getattr(spec, name)) for name in ("sample", "commit")
        }
        self.regs = {j: k for k, idx in self.banks.items() for j in idx}
        self.holds = {self.ids[p]: self.ids[q] for p, q in _holds(board, locks).items()}
        self.buses = {
            self.ids[p]: (name, i)
            for name, points in spec.buses.items()
            for i, p in enumerate(points)
        }
        self.guarded = set(self.regs) | set(self.buses) | set(self.holds.values())
        self.adc = (
            {self.ids[p]: i for i, p in enumerate(_adc_outputs(board, spec.sample))}
            if self.buses
            else {}
        )
        self.sections = ["unassigned", *spec.sections]
        self.zone = {p: k for k, points in spec.sections.items() for p in points}
        self.regions = {
            k: {name: [0] * 5 for name in ("calls", "block_writes", "probe_edits", "last_gt")}
            for k in self.sections
        }
        self.deltas = _csv(path / "levels.csv")
        self.clock = _csv(path / "wallclock.csv")
        self.observed = defaultdict(dict)
        self.raw_edges = Counter()
        self.raw_writes = Counter()
        self.last_change = {}
        self.light_edges = []
        self.timings = defaultdict(Counter)
        self.all_calls = 0
        self.ticks = 0
        self.total_edits = self.analog_edits = 0
        self.all_phases = 0
        self.ports = Counter()
        self.strobes = Counter()
        self.cover = {k: [set() for _ in v] for k, v in spec.buses.items()}
        self.combinations = [set() for _ in range(spec.width // 4)]
        self.lamps = set(board.outputs)

    def start(self, states, tick, expected):
        require(states.keys() == self.board.blocks.keys(), "incomplete startup trace geometry")
        _frame(self.deltas, tick, -1, self.values, len(self.sections), self.cmp_count)
        for j, p in enumerate(self.probes):
            value = self.values[j]
            require(
                _physical(value) == _flags(states[p])
                and (expected is None or expected[p] == value & 15),
                "initial probe or lock mismatch",
            )
            if j < self.cmp_count and not self.buses:
                require(value in (0, 15), "unregistered analog signal in binary bridge")
        require(
            all(self.values[j] & 16 for j in self.regs)
            and all(self.values[j] == 15 for j in self.holds.values())
            and all(not self.values[j] for j in self.buses),
            "live bridge at startup",
        )
        self.front, self.back = (
            "".join(str(int(bool(self.values[j] & 15))) for j in self.banks[k])
            for k in ("sample", "commit")
        )
        require(
            _commit(self.front) == self.back
            and (not self.standalone or "1" not in self.front + self.back),
            "inconsistent initial words",
        )

    def note(self, p, tick, before, after):
        zone = self.zone.get(p, "unassigned")
        self.raw_writes[zone] += 1
        self.last_change[zone] = tick
        if p in self.lamps:
            self.light_edges.append((tick, anvil._parse(after)[1]["lit"] == "true"))
        j = self.ids.get(p)
        if j is None:
            return
        old, new = _flags(before), _flags(after)
        if old != new:
            self.observed[tick][j] = new
            if j in self.guarded:
                if j in self.regs and (old ^ new) & 15:
                    require(not new & 16, f"sub-GT glitch on locked contact {p}, GT {tick}")
                for bit in (15, 16):
                    if (old ^ new) & bit:
                        self.raw_edges[j, bit] += 1
                        require(self.raw_edges[j, bit] <= 1, f"sub-GT glitch at {p}, GT {tick}")

    def _targets(self, drive, lights):
        data, taps = _taps(drive)
        if drive[-2] == "1":
            self.front = data
        if drive[-1] == "1":
            self.back = _commit(self.front)
        require(lights == self.back, "independent masked transfer mismatch")
        targets = {}
        for name, bits, enabled in (
            ("sample", self.front, drive[-2]),
            ("commit", self.back, drive[-1]),
        ):
            closed = enabled == "0"
            for j, bit in zip(self.banks[name], bits, strict=True):
                targets[j] = 16 * closed + 15 * int(bit)
                side = self.holds[j]
                require(
                    targets.setdefault(side, 15 * closed) == 15 * closed,
                    "shorted aperture controls",
                )
        for j, (name, lane) in self.buses.items():
            targets[j] = int(taps[name][4 * lane : 4 * lane + 4][::-1], 2)
        return targets

    def _delay(self, key, gt):
        require(gt >= 0, "negative domain delay")
        t = self.timings[key]
        t["min_gt"] = min(gt, t.get("min_gt", gt))
        t["max_gt"] = max(gt, t["max_gt"])
        t["sum_gt"] += gt
        t["events"] += 1

    def sample(self, index, timing, drive, lights, image, levels):
        phase = index % 5
        active = index // 5 in self.active
        start, end = int(timing["start_tick"]), int(timing["sample_tick"])
        targets = self._targets(drive, lights)
        port_times = {}
        converted = {}
        for tick in range(start, end + 1):
            edits, calls = _frame(
                self.deltas, tick, index, self.values, len(self.sections), self.cmp_count
            )
            official = next(self.clock, None)
            require(
                official
                and int(official["gt"]) == tick
                and int(official["segment"]) == index
                and int(official["neighbor_calls"]) == sum(calls),
                f"misattributed neighbor calls at GT {tick}",
            )
            self.all_calls += sum(calls)
            self.ticks += 1
            if active:
                for k, n in zip(self.sections, calls, strict=True):
                    self.regions[k]["calls"][phase] += n
            flags = self.observed.pop(tick, {})
            for j, old, new in edits:
                p = self.probes[j]
                require(
                    _physical(old) == _physical(new) or j in flags,
                    f"unwitnessed powered or lock transition {p} at GT {tick}",
                )
                zone = self.zone.get(p, "unassigned")
                self.total_edits += 1
                self.last_change[zone] = max(tick, self.last_change.get(zone, tick))
                if active:
                    self.regions[zone]["probe_edits"][phase] += 1
                if j < self.cmp_count and old and new:
                    self.analog_edits += 1
                if j < self.cmp_count and not self.buses:
                    require(new in (0, 15), "unregistered analog signal in binary bridge")
                if j in self.adc and bool(old) != bool(new):
                    converted[self.adc[j]] = tick
                if j not in self.guarded:
                    continue
                if (old ^ new) & 16:
                    require(
                        j in self.regs and new & 16 == targets[j] & 16,
                        f"unexpected lock movement at {p}, GT {tick}",
                    )
                    if active:
                        self._delay(
                            self.regs[j] + ("_close" if new & 16 else "_open"), tick - start
                        )
                if (old ^ new) & 15:
                    require(new & 15 == targets[j] & 15, f"glitch or wrong level at {p}, GT {tick}")
                    if j in self.buses:
                        name, lane = self.buses[j]
                        require(
                            phase == 0 and (name, lane) not in port_times,
                            f"non-setup or repeated analog edge at {p}, GT {tick}",
                        )
                        port_times[name, lane] = tick
                        if active:
                            self.ports[name] += 1
                            self._delay(name, tick - start)
                    if j in self.regs:
                        name = self.regs[j]
                        require(
                            not new & 16 and phase == (1 if name == "sample" else 3),
                            f"unclocked register edge at {p}, GT {tick}",
                        )
                        self.strobes[name] += 1
                        self._delay(name + "_data", tick - start)
            for j, value in flags.items():
                require(
                    _physical(self.values[j]) == value,
                    f"probe disagrees with block watch at {self.probes[j]}, GT {tick}",
                )
        require(not self.observed, "level witness outside phase interval")
        for j, p in enumerate(self.probes):
            require(
                self.values[j] & 15 == levels[p]
                and _physical(self.values[j]) == _flags(image[p])
                and (j not in targets or self.values[j] == targets[j]),
                f"incorrect final probe at {p} in phase {index}",
            )
        if active:
            for name, n in self.raw_writes.items():
                self.regions[name]["block_writes"][phase] += n
            for name, last in self.last_change.items():
                bucket = self.regions[name]["last_gt"]
                bucket[phase] = max(bucket[phase], last - start)
            for tick, on in self.light_edges:
                self._delay("commit_lamp", tick - start - (0 if on else 4))
            if phase == 0:
                data, _ = _taps(drive)
                for lane, observed in enumerate(self.combinations):
                    s = 4 * lane
                    t = self.spec.width + s
                    observed.add((drive[s : s + 4], drive[t : t + 4], drive[-3]))
                for j, bit in self.adc.items():
                    require(
                        bool(self.values[j]) == (data[bit] == "1"),
                        f"wrong settled ADC bit {bit} at setup {index}",
                    )
                    if bit in converted:
                        label = "x" if bit < self.spec.width else "t"
                        lane = (bit % self.spec.width) // 4
                        landed = converted[bit]
                        self._delay("setup_to_adc_" + label, landed - start)
                        bus = "bus_" + label, lane
                        if bus in port_times:
                            self._delay(
                                "bus_" + label + "_to_adc_" + label, landed - port_times[bus]
                            )
                for j, (name, lane) in self.buses.items():
                    self.cover[name][lane].add(targets[j])
                for (name, lane), tick in port_times.items():
                    if name in {"bus_x", "bus_t"}:
                        origin = "packed_i" if name == "bus_t" and drive[-3] == "1" else "packed_a"
                        if (origin, lane) in port_times and port_times[origin, lane] <= tick:
                            self._delay(origin + "_to_" + name, tick - port_times[origin, lane])
        self.observed.clear()
        self.raw_edges.clear()
        self.raw_writes.clear()
        self.light_edges.clear()
        self.last_change.clear()
        self.all_phases += 1

    def result(self, official):
        require(
            self.all_phases == len(self.board.vectors)
            and self.all_calls == official
            and next(self.deltas, None) is None
            and next(self.clock, None) is None,
            "partial trace or unmatched neighbor totals",
        )
        for region in self.regions.values():
            region["calls_per_transfer"] = sum(region["calls"]) / len(self.active)
        transfers = sum(sum(region["calls"]) for region in self.regions.values())
        distinct = [len(v) for v in self.combinations]
        return dict(
            format="minechip/bridge-trace-1",
            scored=False,
            levels_sha256=digest(self.path / "levels.csv"),
            phases=PHASES,
            transfers=len(self.active),
            traced_gt=self.ticks,
            probes=len(self.probes),
            adc_outputs=[self.probes[j] for j in self.adc],
            total_probe_changes=self.total_edits,
            nonzero_strength_changes=self.analog_edits,
            measured_neighbor_calls=self.all_calls,
            active_neighbor_calls=transfers,
            parking_neighbor_calls=self.all_calls - transfers,
            calls_per_transfer=transfers / len(self.active),
            pair_selector_coverage=distinct,
            all_combinations=all(count == 512 for count in distinct),
            sections=self.regions,
            boundary_levels={k: [sorted(x) for x in lanes] for k, lanes in self.cover.items()},
            boundary_edges=dict(self.ports),
            register_edges=dict(self.strobes),
            extra_analog_edges=0,
            extra_register_edges=0,
            delay={
                k: dict(**v, mean_rt=v["sum_gt"] / v["events"] / 2, max_rt=v["max_gt"] / 2)
                for k, v in self.timings.items()
            },
        )
