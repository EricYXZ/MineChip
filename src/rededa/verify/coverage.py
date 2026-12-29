"""SRAM activity measured at Q and output probes, with independent RTL replay.

A selected address, a nominal write request, and a storage transition are
different events. Read sensitivity is a counterfactual property of the gold
netlist at a sampled state. The game need not expose an internal read strobe.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import reduce
from operator import and_, or_
from pathlib import Path
from types import SimpleNamespace

from .. import formal, patterns
from .clockaudit import _bits, _match, _pin, _require, _unique


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)


def _bus(name, n):
    return [name] if n == 1 else [f"{name}[{i}]" for i in range(n)]


def _column(rows):
    return [int("".join(reversed(col)), 2) for col in zip(*rows, strict=True)]


def _set(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def _word(packed, i):
    return sum(((value >> i) & 1) << j for j, value in enumerate(packed))


@dataclass(frozen=True)
class _Bank:
    name: str
    depth: int
    width: int
    state: tuple
    we: int
    addr: tuple
    din: tuple
    read_addr: tuple=()
    read_addr1: tuple=()


class _Taps:
    """Find actual voltage sources by coordinates. Net labels are not input data."""

    def __init__(self, raw, instances, oracle, memory=None):
        self.g = g = formal._read_graph(raw)
        self.order = list(oracle.c.inputs)
        self.qnames = list(oracle.c.state)
        _require(
            set(self.order) == g.inputs.keys()
            and set(self.qnames) == g.state.keys()
            and g.clock == oracle.clock,
            "physical memory interface differs from gold",
        )
        self.inputs = [g.inputs[name] for name in self.order]
        self.states = [g.state[name] for name in self.qnames]
        qidx = {name: i for i, name in enumerate(self.qnames)}
        bypos = defaultdict(list)
        for k, p in raw["positions"].items():
            if g.nodes[int(k)][0] == "BUF":
                bypos[_pin(p)].append(int(k))
        self.banks = []
        owned = set()
        if memory is not None:
            instances = [
                {
                    "kind": "sram",
                    "name": "mem",
                    "depth": memory["depth"],
                    "width": memory["width"],
                }
            ]
        for inst in instances:
            if inst["kind"] not in ("sram","sram_1r1w","sram_2r1w"):
                continue
            name, depth, w = inst["name"], inst["depth"], inst["width"]
            _require(
                type(depth) is int
                and type(w) is int
                and 2 <= depth
                and 1 <= w
                and depth * w <= len(qidx),
                f"{name} invalid SRAM dimensions",
            )
            if memory is not None:
                bindings = memory.get("binding", {})
                port = (
                    {k: g.inputs[v] for k, v in bindings.items() if v in g.inputs}
                    if bindings
                    else g.inputs
                )
            else:
                port = {}
                for pin in inst["pins"]:
                    if pin["direction"] != "input" or pin["use"] == "clock":
                        continue
                    x, y, z = _pin(pin["position"])
                    dx, dz = {
                        "north": (0, -1),
                        "south": (0, 1),
                        "east": (1, 0),
                        "west": (-1, 0),
                    }[pin["face"]]
                    drivers = bypos[x + dx, y, z + dz]
                    _require(
                        len(drivers) == 1 and pin["name"] not in port,
                        f"{name}.{pin['name']} missing or duplicate physical lead",
                    )
                    port[pin["name"]] = drivers[0]
            rows = []
            for row in range(depth):
                cols = []
                for local in _bus(f"mem[{row}]", w):
                    if memory is not None:
                        state = memory["state_order"][row * w + len(cols)]
                    else:
                        state = inst.get("state_map", {}).get(local, f"{name}.{local}")
                        canonical = (
                            name + local[3:]
                            if inst.get("inferred")
                            else f"{name}.{local}"
                        )
                        _require(
                            state == canonical, f"wrong state binding at {name}.{local}"
                        )
                    _require(
                        state in qidx and state not in owned,
                        f"missing or duplicate memory Q {state}",
                    )
                    owned.add(state)
                    cols.append(qidx[state])
                rows.append(tuple(cols))
            independent = inst["kind"] != "sram"
            two_reads = inst["kind"] == "sram_2r1w"
            def address(net):
                return tuple(port[k] for k in _bus(net,(depth-1).bit_length()))
            self.banks.append(
                _Bank(
                    name,
                    depth,
                    w,
                    tuple(rows),
                    port["we"],
                    address("waddr" if independent else "addr"),
                    tuple(port[k] for k in _bus("din", w)),
                    address("raddr0" if two_reads else "raddr") if independent else (),
                    address("raddr1") if two_reads else (),
                )
            )
        _require(
            len({b.name for b in self.banks}) == len(self.banks), "duplicate bank names"
        )
        self.owned = owned
        # Slice to the pin cones before evaluating. A decoded RAM can have
        # thousands of repeaters after its sockets that do not affect the drives.
        needed = {i for b in self.banks for i in (b.we, *b.addr, *b.din, *b.read_addr, *b.read_addr1)}
        for k in reversed(g.order):
            if k in needed:
                needed.update(abs(i) for i in g.nodes[k][1])
        self.ops = [
            (k, *g.nodes[k])
            for k in g.order
            if k in needed and g.nodes[k][0] not in ("IN", "STATE")
        ]

    def eval(self, data, q, mask):
        vals = dict(zip(self.inputs, data, strict=True))
        vals.update(zip(self.states, q, strict=True))
        for k, op, args in self.ops:
            fan = [vals[i] if i > 0 else vals[-i] ^ mask for i in args]
            if op == "BUF":
                value = fan[0]
            elif op == "NOT":
                value = mask ^ fan[0]
            elif op == "OR":
                value = reduce(or_, fan)
            elif op == "FALSE":
                value = 0
            elif op == "TRUE":
                value = mask
            else:
                raise ValueError(f"unsupported physical memory driver {op}")
            vals[k] = value
        return vals

    def support(self):
        """Primary input masks. Negative support denotes a state dependency."""
        used = {v: 1 << i for i, v in enumerate(self.inputs)}
        used.update(dict.fromkeys(self.states, -1))
        for k, _, ins in self.ops:
            used[k] = reduce(or_, (used[abs(i)] for i in ins), 0)
        return used

    def probe(self, words):
        data = [
            sum(((word >> i) & 1) << j for j, word in enumerate(words))
            for i in range(len(self.inputs))
        ]
        return self.eval(data, [0] * len(self.states), (1 << len(words)) - 1)


class _Logic:
    """Each Python integer packs many independent samples, least-significant first."""

    def __init__(self, mask):
        self.mask = mask

    def And(self, *a):
        return reduce(and_, a)

    def Or(self, *a):
        return reduce(or_, a)

    def Not(self, x):
        return self.mask ^ x

    def If(self, s, a, b):
        return b ^ ((a ^ b) & s)

    def gate(self, op, args):
        if op in ("XOR", "XNOR"):
            return args[0] ^ args[1] ^ (self.mask if op == "XNOR" else 0)
        return formal._gold_gate(self, op, args)


@dataclass
class _Track:
    name: str
    data: list
    q: list
    lamps: list
    start: str
    edges: int
    repetitions: int = 1


def _track(name, rows, initial, oracle, *, automatic=False, repetitions=1):
    t = _Track(name, [], [], [], initial, 0, repetitions)
    prev = "0"
    for i, (drive, lamp, q) in enumerate(rows):
        _bits(drive, oracle.n + 1, f"{name} data")
        _bits(q, oracle.m, f"{name} Q")
        _bits(lamp, len(oracle.out), f"{name} lamps")
        data, clk = drive[:-1], drive[-1]
        if automatic:
            _require(clk == "0", "automatic trace with manual CLK high")
        if automatic or (clk, prev) == ("1", "0"):
            _require(
                automatic or (t.data and t.data[-1] == data),
                f"{name} edge without setup sample",
            )
            t.edges |= 1 << i
        t.data.append(data)
        t.q.append(q)
        t.lamps.append(lamp)
        prev = clk
    _require(t.q, f"{name} is empty")
    return t


class _Replay:
    def __init__(self, oracle, taps, tracks):
        n = sum(len(t.q) for t in tracks)
        self.n = n
        self.mask = mask = (1 << n) - 1
        self.edges = 0
        self.ranges = {}
        i = 0
        for t in tracks:
            self.ranges[t.name] = ((1 << len(t.q)) - 1) << i
            self.edges |= t.edges << i
            i += len(t.q)
        data = _column([d for t in tracks for d in t.data])
        self.before = before = _column(
            [q for t in tracks for q in [t.start, *t.q[:-1]]]
        )
        self.after = after = _column([q for t in tracks for q in t.q])
        observed = _column([y for t in tracks for y in t.lamps])
        # Lower half compares post-settle lamps. Upper half compares D at
        # the edge's setup state. Campaign boundaries never create a toggle.
        full = (1 << (2 * n)) - 1
        self.logic = _Logic(full)
        v = {"0": 0, "1": full, "x": 0, "z": 0}
        ext = [a | (a << n) for a in data]
        qboth = [a | (b << n) for a, b in zip(after, before, strict=True)]
        v.update(zip(oracle.ins, ext, strict=True))
        v.update(zip(oracle.states, qboth, strict=True))
        self.taps = taps.eval(ext, qboth, full)
        self.fan = defaultdict(list)
        self.ops = oracle.ops
        self.outputs = set(oracle.out)
        self.dests = defaultdict(set)
        for j, node in enumerate(oracle.d):
            self.dests[node].add(j)
        for j, (k, op, pins) in enumerate(self.ops):
            v[k] = self.logic.gate(op, [v[p] for p in pins])
            for p in pins:
                self.fan[p].append(j)
        self.v = v
        self.state = oracle.states
        for j, k in enumerate(oracle.out):
            self.same(
                (v[k] & mask) ^ observed[j], f"gold lamp {list(oracle.c.outputs)[j]}"
            )
        for j, k in enumerate(oracle.d):
            expected = before[j] ^ (((v[k] >> n) ^ before[j]) & self.edges)
            self.same(expected ^ after[j], f"gold state {taps.qnames[j]}")

    def same(self, delta, what):
        if delta:
            i = next(_set(delta))
            for name, region in self.ranges.items():
                if region & (1 << i):
                    raise ValueError(
                        f"{name} sample {i - next(_set(region))}: incorrect {what}"
                    )
            raise ValueError(f"unexpected transition at {what}")

    def influence(self, index):
        # Invert one Q in every lane. Re-evaluate only its transitive fanout,
        # not the whole memory per stored bit. Re-evaluation handles paths
        # that cancel on reconvergence. A bit's own hold mux is never a read.
        source = self.state[index]
        needed = set()
        todo = [source]
        while todo:
            for gate in self.fan[todo.pop()]:
                if gate not in needed:
                    needed.add(gate)
                    todo.append(self.ops[gate][0])
        alt = {source: self.logic.Not(self.v[source])}
        for gate in sorted(needed):
            k, op, pins = self.ops[gate]
            value = self.logic.gate(op, [alt.get(p, self.v[p]) for p in pins])
            if value != self.v[k]:
                alt[k] = value
        lamps = other = 0
        for p, value in alt.items():
            diff = self.v[p] ^ value
            if p in self.outputs:
                lamps |= diff & self.mask
            if p in self.dests and (
                len(self.dests[p]) > 1 or index not in self.dests[p]
            ):
                other |= (diff >> self.n) & self.edges
        return lamps, other


def _rows(path, count):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        keys = reader.fieldnames or []
        _require(keys and len(keys) == len(set(keys)), f"{path.name} malformed header")
        n = 0
        for row in reader:
            _require(
                n < count and None not in row and None not in row.values(),
                f"{path.name} row {n}",
            )
            _match(row, f"{path.name} row {n}", status="PASS")
            yield row
            n += 1
        _require(n == count, f"incomplete {path.name} ({n}/{count})")


def _observed(folder, run, count, start, oracle):
    _match(
        _read(folder / (run + "_status.json")),
        run,
        status="PASS",
        phase="FINISHED",
        errors=0,
        total_vectors=count,
        q_bits=len(start),
    )
    (initial,) = _rows(folder / (run + "_initial.csv"), 1)
    _match(initial, run + " initial", clock="0", observed_q=start, pending_ticks="0")
    drive = _bits(initial["inputs"], oracle.n + 1, run + " initial switches")
    _require(drive[-1] == "0", run + " initial clock high")
    _match(initial, run + " initial lamps", observed=oracle.step(drive[:-1], start)[0])
    previous = int(initial["tick"])
    states = _rows(folder / (run + "_states.csv"), count)
    lamps = _rows(folder / (run + ".csv"), count)
    for i, (sr, yr) in enumerate(zip(states, lamps, strict=True)):
        inp, q, y = sr["inputs"], sr["observed_q"], yr["observed"]
        _match(
            sr,
            f"{run} state {i}",
            vector=str(i),
            clock=inp[-1],
            expected_q=q,
            q_checked="true",
        )
        _match(yr, f"{run} lamps {i}", inputs=inp, tick=sr["tick"], expected=y)
        current = int(sr["tick"])
        _require(current > previous, f"{run} time order at {i}")
        previous = current
        yield inp, y, q


def _tracks(out, report, layout, oracle, game):
    initial = layout.get("idle_state", {})
    _require(not (initial.keys() - layout["registers"].keys()), "unknown initial state")
    start = "".join(str(initial.get(k, 0)) for k in layout["registers"])
    _bits(start, oracle.m, "power-on state")
    planned = [
        (a, y, q)
        for (a, y), q in zip(
            _read(out / "vectors.json"), _read(out / "states.json"), strict=True
        )
    ]
    _require(len(planned) == report["vectors"] > 0, "wrong manual vector count")
    if report.get("return_to_initial", report.get("return_to_zero")):
        planned.append(planned[0])
    if game or (out / "test.txt").exists():
        lines = (out / "test.txt").read_text(encoding="utf-8-sig").splitlines()
        for role, positions in [
            ("in", layout["inputs"].values()),
            ("out", layout["outputs"].values()),
            ("clock", [layout["inputs"][layout["clock"]]]),
            ("state", [reg["q"] for reg in layout["registers"].values()]),
        ]:
            _require(
                [line for line in lines if line.startswith(role + " ")]
                == [role + " " + " ".join(map(str, p)) for p in positions],
                f"Java {role} probe order or position differs",
            )
        _require(
            [line for line in lines if line.startswith("test ")]
            == ["test " + " ".join(row) for row in planned],
            "Java test program differs",
        )
    actual = planned
    runs = []
    if game:
        g = report["game"]
        _match(g, "Java release", status="PASS", vectors_per_run=len(planned))
        runs = g["runs"]
        _require(
            1 <= len(runs) <= 20
            and runs
            == [
                "reloaded"
                if i == len(runs) - 1
                else "placed"
                if not i
                else f"repeat_{i}"
                for i in range(len(runs))
            ],
            "incomplete Java run list",
        )
        present = {
            p.stem
            for p in out.glob("*.csv")
            if re.fullmatch(r"placed|reloaded|repeat_\d+", p.stem)
        }
        _require(set(runs) == present, "unreported or missing game samples")
        for run in runs:
            actual = list(_observed(out, run, len(planned), start, oracle))
            _require(
                actual == planned,
                f"{run} Q, lamps or stimulus disagree with saved program",
            )
    manual = _track("manual", actual, start, oracle, repetitions=max(1, len(runs)))
    _require(
        manual.edges.bit_count() == report["clock_edges"], "wrong manual edge count"
    )
    tracks = [manual]
    if layout.get("oscillator"):
        s = _read(out / "osc.json")
        _match(s, "automatic clock", mode="aperture")
        expected = [(s["inputs"], r["out"], r["q"]) for r in s["expected"]]
        if game:
            _match(
                _read(out / "osc-status.json"),
                "automatic trial",
                status="PASS",
                mode="aperture",
                errors=0,
                qualified_edges=len(expected),
                root_rises=len(expected),
            )
            measured = []
            for i, r in enumerate(_rows(out / "run-trace.csv", len(expected))):
                _match(
                    r,
                    "automatic trace",
                    edge=str(i),
                    clock="0",
                    expected_q=r["observed_q"],
                    expected=r["observed"],
                    segment="run" if i < s["pauseAfter"] else "resume",
                )
                measured.append((r["inputs"], r["observed"], r["observed_q"]))
            _require(expected == measured, "automatic samples disagree with program")
            expected = measured
        tracks.append(_track("autonomous", expected, start, oracle, automatic=True))
    if game:
        g = report["game"]
        cold = g.get("cold_reload") if layout.get("memories") else g.get("retention")
        if cold:
            final = manual.q[-1]
            _match(
                cold,
                "cold readback",
                status="PASS",
                final_q=final,
                set_bits=final.count("1"),
                clock_edges=0,
                writes=0,
                identical_snapshots=True,
            )
            _require(
                re.fullmatch(r"(?:cold|retention)/[a-zA-Z0-9_-]+", cold["evidence"]),
                "bad cold evidence path",
            )
            stage = (out / cold["evidence"]).resolve()
            _require(stage.is_relative_to(out.resolve()), "nonlocal cold evidence")
            rows = list(_observed(stage, "retained", cold["vectors"], final, oracle))
            _require(
                rows and all(a[-1] == "0" and q == final for a, _, q in rows),
                "clock or Q changed during cold readback",
            )
            if layout.get("memories"):
                test = _read(out / "cold-program.json")
                _match(
                    test,
                    "retained stimulus",
                    final_q=final,
                    samples=[list(r) for r in rows],
                )
            tracks.append(_track("cold", rows, final, oracle))
    return tracks


def _select(columns, row, mask):
    score = mask
    for i, c in enumerate(columns):
        score &= c if row & (1 << i) else (mask ^ c)
    return score


def _bank_report(bank, sim, names, cold):
    volt = sim.taps
    mask = sim.mask
    pre = [volt[i] >> sim.n for i in bank.addr]
    read_pre = [volt[i] >> sim.n for i in bank.read_addr] if bank.read_addr else pre
    post = [volt[i] & mask for i in (bank.read_addr or bank.addr)]
    read_pre1 = [volt[i] >> sim.n for i in bank.read_addr1]
    post1 = [volt[i] & mask for i in bank.read_addr1]
    we = sim.edges & (volt[bank.we] >> sim.n)
    rows = []
    invalid = we
    for row, cols in enumerate(bank.state):
        addressed = _select(post, row, mask)
        reading = _select(read_pre,row,mask)
        if bank.read_addr1:
            # A shared cell can influence either physical read path. Only
            # the write decoder owns the unique update of this state bit.
            addressed |= _select(post1,row,mask)
            reading |= _select(read_pre1,row,mask)
        setup = _select(pre, row, mask)
        request = we & setup
        invalid &= ~setup
        changed = lamps = other = 0
        cells = []
        for i, j in enumerate(cols):
            a, b = sim.before[j], sim.after[j]
            d = volt[bank.din[i]] >> sim.n
            sim.same(
                (a ^ b) ^ ((a ^ d) & request),
                f"{names[j]} from spatial WE/ADDR/DIN leads",
            )
            rise = (~a) & b
            fall = a & (~b)
            changed |= rise | fall
            visible, registered = sim.influence(j)
            sim.same(visible & ~addressed, f"{names[j]} output outside selected row")
            sim.same(registered & ~reading, f"{names[j]} transferred from unselected row")
            lamps |= visible
            other |= registered
            cells.append(
                {
                    "name": names[j],
                    "bit": i,
                    "rise": rise.bit_count(),
                    "fall": fall.bit_count(),
                    "lamp_sensitive_samples": visible.bit_count(),
                    "next_sensitive_edges": registered.bit_count(),
                    "after_reload": int(cold[j]) if cold is not None else None,
                }
            )
        rows.append(
            {
                "row": row,
                "changed_edges": changed.bit_count(),
                "addressed_samples": addressed.bit_count(),
                "requested_edges": request.bit_count(),
                "unchanged_requests": (request & ~changed).bit_count(),
                "lamp_sensitive_samples": lamps.bit_count(),
                "next_sensitive_edges": other.bit_count(),
                "after_reload": sum(int(cold[j]) << i for i, j in enumerate(cols))
                if cold is not None
                else None,
                "bits": cells,
            }
        )
    cells = [c for row in rows for c in row["bits"]]
    untouched = [r["row"] for r in rows if not r["changed_edges"]]
    unread = [
        r["row"]
        for r in rows
        if not (r["lamp_sensitive_samples"] or r["next_sensitive_edges"])
    ]
    summary = {
        "rows": bank.depth,
        "storage_bits": bank.depth * bank.width,
        "changed_rows": bank.depth - len(untouched),
        "unchanged_rows": len(untouched),
        "read_sensitive_rows": bank.depth - len(unread),
        "changed_word_edges": sum(r["changed_edges"] for r in rows),
        "requested_word_edges": sum(r["requested_edges"] for r in rows),
        "unchanged_requests": sum(r["unchanged_requests"] for r in rows),
        "invalid_write_addresses": invalid.bit_count(),
        "bits_01": sum(c["rise"] > 0 for c in cells),
        "bits_10": sum(c["fall"] > 0 for c in cells),
        "bits_both": sum(bool(c["rise"] and c["fall"]) for c in cells),
        "changes_01": sum(c["rise"] for c in cells),
        "changes_10": sum(c["fall"] for c in cells),
        "read_sensitive_bits": sum(
            bool(c["lamp_sensitive_samples"] or c["next_sensitive_edges"])
            for c in cells
        ),
        "post_reload_ones": sum(c["after_reload"] for c in cells)
        if cold is not None
        else None,
    }
    access={}
    if bank.read_addr:
        valid_r=valid_w=same=0
        for row in range(bank.depth):
            rd=_select(read_pre,row,mask);wr=_select(pre,row,mask)
            valid_r|=rd;valid_w|=wr;same|=rd&wr
        access=dict(port_mode="1R1W",same_row_write_edges=(we&same).bit_count(),
                    other_row_write_edges=(we&valid_r&valid_w&~same).bit_count(),
                    invalid_read_edges=(sim.edges&~valid_r).bit_count())
        if bank.read_addr1:
            valid1=same1=matching=0
            for row in range(bank.depth):
                a=_select(read_pre,row,mask)
                b=_select(read_pre1,row,mask)
                valid1|=b
                same1|=b&_select(pre,row,mask)
                matching|=a&b
            reads = [{k:v for k,v in access.items() if k!="port_mode"},
                     dict(same_row_write_edges=(we&same1).bit_count(),
                          other_row_write_edges=(we&valid1&valid_w&~same1).bit_count(),
                          invalid_read_edges=(sim.edges&~valid1).bit_count())]
            access=dict(port_mode="2R1W",read_ports=reads,
                        same_read_row_edges=(sim.edges&matching).bit_count(),
                        distinct_read_row_edges=(sim.edges&valid_r&valid1&~matching).bit_count(),
                        three_distinct_row_edges=(we&valid_w&valid_r&valid1&~matching&~same&~same1).bit_count())
    return {
        **access,
        "name": bank.name,
        "depth": bank.depth,
        "width": bank.width,
        "summary": summary,
        "untouched_rows": untouched,
        "no_read_influence": unread,
        "rows": rows,
    }


def _check_captures(layout, report, raw):
    """A sample-and-commit pipeline still has one architectural edge."""
    captures = layout.get("captures", {})
    paths = report.get("capture_paths", {})
    _require(
        len(captures) == layout["memories"].get("capture_bits", 0)
        and captures.keys() == paths.keys()
        and not (captures.keys() & layout["registers"].keys()),
        "temporary capture taps overlap or differ from architectural state",
    )
    if not captures:
        return
    commit = report["clock_paths"]
    _require(
        commit.keys() == layout["registers"].keys(),
        "incomplete architectural commit paths",
    )
    last = max(p["close_rt"] for p in paths.values())
    first = min(p["open_rt"] for p in commit.values())
    _match(
        report["cts"],
        "sample and commit",
        capture_bits=len(paths),
        sinks=len(paths) + len(commit),
        last_sample_close_rt=last,
        first_commit_rt=first,
    )
    _require(last < first, "commit overlaps capture")
    bypos = defaultdict(list)
    for key, p in raw["positions"].items():
        bypos[_pin(p)].append(raw["nodes"][key][0])
    seen = set()
    for name, tap in captures.items():
        p = _pin(tap["q"])
        _match(paths[name], name, q=tap["q"], slave=tap["q"], lock=tap["lock"])
        _require(
            p not in seen and bypos[p] == ["BUF"], f"unbound capture buffer {name}"
        )
        seen.add(p)


def _analyze(out, mode):
    _require(mode in {"auto", "offline", "game"}, "mode must be auto, offline or game")
    layout = _read(out / "layout.json")
    report = _read(out / "report.json")
    if not (layout.get("memories") or layout.get("sram")):
        return {
            "format": "rededa/coverage-1",
            "status": "NOT_APPLICABLE",
            "top": layout["top"],
            "reason": "no mapped SRAM",
            "banks": {},
        }
    game = mode == "game" or (mode == "auto" and report["game"]["status"] == "PASS")
    top = layout["top"]
    _match(
        report,
        "report",
        top=top,
        clock=layout["clock"],
        registers=len(layout["registers"]),
    )
    _require(
        layout["clock"] and list(layout["inputs"])[-1] == layout["clock"],
        "missing final clock pin",
    )
    circuit = SimpleNamespace(
        clock=layout["clock"],
        inputs=list(layout["inputs"])[:-1],
        outputs=list(layout["outputs"]),
        state=layout["registers"],
    )
    with (out / "formal/gold.json").open("rb") as f:
        ref = hashlib.file_digest(f, "sha256").hexdigest()
    oracle = patterns.Oracle(out, top, circuit)
    raw = _read(out / "physical.json")
    memory = _read(out / "memory.json") if layout.get("sram") else None
    taps = _Taps(raw, layout.get("instances", []), oracle, memory)
    _require(taps.banks, "no mapped SRAM")
    g = taps.g
    digest = hashlib.sha256(
        json.dumps(
            [g.inputs, g.outputs, g.state, g.next_state, g.clock, g.nodes],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    _match(
        report["formal"],
        "proof",
        status="PROVED",
        top=top,
        state_bits=oracle.m,
        reference_json_sha256=ref,
        physical_graph_sha256=digest,
    )
    if layout.get("memories"):
        _check_captures(layout, report, raw)
        _match(layout["memories"], "memory cuts", bits=oracle.m, banks=len(taps.banks))
        _require(
            layout["memories"].get("peripheral_bits", 0) == oracle.m - len(taps.owned),
            "unbound peripheral state bits",
        )
        _require(
            _read(out / "netlist.json")["instances"] == layout["instances"],
            "different placed pin list",
        )
    elif memory:
        _match(
            memory,
            "SRAM order",
            input_order=list(layout["inputs"]),
            output_order=circuit.outputs,
            state_order=taps.qnames,
            state_bits=oracle.m,
        )
    for key, node in g.state.items():
        _match(layout["registers"][key], key, q=raw["positions"][str(node)])
    tracks = _tracks(out, report, layout, oracle, game)
    sim = _Replay(oracle, taps, tracks)
    cold = next((t.q[0] for t in tracks if t.name == "cold"), None)
    banks = {b.name: _bank_report(b, sim, taps.qnames, cold) for b in taps.banks}
    first = next(iter(banks.values()))["summary"]
    summary = {
        k: (sum(b["summary"][k] for b in banks.values()) if v is not None else None)
        for k, v in first.items()
    }
    campaigns = {
        t.name: {
            "samples": len(t.q),
            "rising_edges": t.edges.bit_count(),
            "runs_checked": t.repetitions,
        }
        for t in tracks
    }
    return {
        "format": "rededa/coverage-1",
        "status": "PASS",
        "top": top,
        "mode": "game" if game else "offline",
        "measured": game,
        "bank_count": len(banks),
        "register_bits": oracle.m,
        "peripheral_bits": oracle.m - len(taps.owned),
        "campaigns": campaigns,
        "summary": summary,
        "banks": banks,
        "transition_basis": "observed Java Q"
        if game
        else "planned Q replayed against independent RTL",
        "read_basis": "single-bit RTL sensitivity of settled lamps or other next-state bits",
        "request_basis": "decoded physical pins at the sampled setup state, not measured write strobes",
        "physical_graph_sha256": digest,
        "reference_json_sha256": ref,
    }


def analyze(out: Path, *, mode="auto"):
    """Return per-bank, per-row and per-bit coverage. Never modifies the project."""
    try:
        return _analyze(Path(out), mode)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        csv.Error,
    ) as exc:
        raise ValueError(f"SRAM coverage: {exc}") from exc


class _ComplexAddress(Exception):
    """Request the bounded, gold-guided search for a state-dependent bus."""


def _assign(mapping, value):
    """Set an arbitrary permutation of inverted or non-inverted package bits."""
    return sum(bit for j, (bit, inv) in enumerate(mapping) if ((value >> j) & 1) ^ inv)


def _choices(mask, rng, maximum=256):
    """Bounded local truth table, independent of total top-level bus width."""
    bits = [1 << j for j in _set(mask)]
    if (1 << len(bits)) <= maximum:
        values = [0]
        for v in bits:
            values.extend([a | v for a in values])
        return values
    return list(
        dict.fromkeys(
            [
                0,
                mask,
                *bits[: maximum // 2],
                *(
                    rng.getrandbits(mask.bit_length()) & mask
                    for _ in range(maximum // 2 - 2)
                ),
            ]
        )
    )


@dataclass(frozen=True)
class _Access:
    index: int
    width: int
    base: int
    off: int | None
    mapping: tuple | None
    candidates: dict | None

    def drive(self, desired):
        if self.mapping is not None:
            return self.base | _assign(self.mapping, desired)
        # A ROM or a mask can limit the reachable words. Prefer a close
        # nonzero signature when possible. No claim of arbitrary writability.
        options = self.candidates
        best = min(
            options,
            key=lambda x: (bool(desired and not x), (desired ^ x).bit_count(), x),
        )
        return options[best]

    def repair(self):
        """Cover additional feasible transitions when neither rail is reachable."""
        if self.candidates is None:
            return
        values = {drive: datum for datum, drive in self.candidates.items()}
        ones = values[self.drive((1 << self.width) - 1)]
        current = values[self.drive(0)]
        rose, fell = ones | current, ones & ~current
        while True:

            def gain(word, current=current, rose=rose, fell=fell):
                return ((word & ~rose) | (current & ~word & ~fell)).bit_count()

            pick = max(self.candidates, key=gain)
            if not gain(pick):
                return
            yield self.candidates[pick]
            rose |= pick
            fell |= current & ~pick
            current = pick


def _directed(taps, count, rng):
    support = taps.support()
    n = len(taps.inputs)
    all_inputs = (1 << n) - 1
    initial = taps.probe([0, all_inputs])
    banks = taps.banks
    ctrls = reduce(or_, (support[b.we] for b in banks), 0)
    if ctrls < 0:
        raise _ComplexAddress

    def bind(pins):
        leaves = [support[p] for p in pins]
        if not all(
            v > 0 and v.bit_count() == 1 and initial[k] in (1, 2)
            for k, v in zip(pins, leaves, strict=True)
        ) or len(set(leaves)) != len(leaves):
            return None
        return tuple((v, initial[p] & 1) for v, p in zip(leaves, pins, strict=True))

    table = []
    invalid = []
    for bank_id, b in enumerate(banks):
        addr = bind(b.addr)
        if not addr:
            raise _ComplexAddress
        pins = sum(bit for bit, _ in addr)
        fixed = pins | ctrls
        din = bind(b.din)
        if din and any(bit & fixed for bit, _ in din):
            din = None
        sources = reduce(or_, (support[p] for p in b.din), 0)
        if sources < 0:
            raise _ComplexAddress
        read=bind(b.read_addr) if b.read_addr else None
        if read and any(bit & (fixed|sources) for bit,_ in read):read=None
        read1=bind(b.read_addr1) if b.read_addr1 else None
        used=fixed|sources|sum(bit for bit,_ in (read or ()))
        if read1 and any(bit & used for bit,_ in read1):read1=None
        controls = _choices(ctrls & ~pins, rng)
        cache = {}

        def selects(word, cache=cache, controls=controls, bank_id=bank_id):
            key = word & ctrls
            if key not in cache:
                probes = taps.probe([word | choice for choice in controls])
                states = [
                    _word([probes[bank.we] for bank in banks], j)
                    for j in range(len(controls))
                ]
                enabled = [
                    v
                    for v, s in zip(controls, states, strict=True)
                    if s == 1 << bank_id
                ]
                disabled = [v for v, s in zip(controls, states, strict=True) if not s]
                if not enabled:
                    raise _ComplexAddress
                on = min(enabled, key=lambda v: (v.bit_count(), v))
                off = (
                    min(disabled, key=lambda v: ((v ^ on).bit_count(), v))
                    if disabled
                    else None
                )
                cache[key] = on, off
            return cache[key]

        bank_rows = []
        for row in range(b.depth):
            rowcode = _assign(addr, row)
            # Exercise reads of a different, known row on each write.
            if read:rowcode|=_assign(read,(row+1)%b.depth)
            if read1:rowcode|=_assign(read1,(row+2)%b.depth)
            on, off = selects(rowcode)
            base = rowcode | on
            options = None
            if din is None:
                # A partially constrained data path (e.g. ROM XOR mask).
                # One-hot differences reveal independently adjustable lanes.
                free = sources & ~fixed
                basis = [1 << i for i in _set(free)]
                words = list(
                    dict.fromkeys(
                        [
                            base,
                            *[base | v for v in basis],
                            *[base | v for v in _choices(free, rng, 64)],
                        ]
                    )
                )
                values = taps.probe(words)
                actual = [
                    _word([values[p] for p in b.din], i) for i in range(len(words))
                ]
                options = dict(zip(actual, words, strict=True))
                independent = {}
                for j, v in enumerate(basis):
                    delta = actual[0] ^ actual[j + 1]
                    if delta.bit_count() == 1:
                        independent[delta] = v
                if len(independent) == b.width:
                    trials = [
                        base
                        | sum(independent[1 << k] for k in _set(target ^ actual[0]))
                        for target in (0, (1 << b.width) - 1, rng.getrandbits(b.width))
                    ]
                    check = taps.probe(trials)
                    for j, v in enumerate(trials):
                        options[_word([check[p] for p in b.din], j)] = v
            bank_rows.append(
                _Access(
                    row,
                    b.width,
                    base,
                    None if off is None else rowcode | off,
                    din,
                    options,
                )
            )
        table.append(bank_rows)
        if b.depth < 1 << len(addr):
            # One invalid code is sufficient to exercise the address guard.
            # Retain bank select even when that guard suppresses WE.
            invalid.append(
                _assign(addr, b.depth)
                | (bank_rows[0].base & ~pins)
                | (sources & ~fixed)
            )
    # Interleave banks so even a constrained cycle budget reaches each bank.
    cells = [
        bank[i] for i in range(max(map(len, table))) for bank in table if i < len(bank)
    ]
    rows = len(cells)
    phases = []
    for which in (1, 0):
        phases.extend(cell.drive(((1 << cell.width) - 1) * which) for cell in cells)
    if count > 2 * rows:
        slack = max(0, count - 3 * rows)
        extras = [drive for cell in cells for drive in cell.repair()]
        extras.extend(invalid)
        for j in range(slack):
            cell = cells[j % rows]
            if j < len(extras):
                word = extras[j]
            elif j % 4 == 1 and cell.off is not None:
                word = cell.off
            else:
                word = cell.drive(rng.getrandbits(cell.width))
            phases.append(word)
        # Leave an address-dependent nonzero signature for cold reload.
        for i, cell in enumerate(cells):
            width = cell.width
            value = ((i * 0x9E3779B1) ^ 0xA5A5A5A5) & ((1 << width) - 1)
            phases.append(cell.drive(value or 1))
    readback = [cell.off for cell in cells if cell.off is not None]
    return phases[:count], readback


def _guided(oracle, taps, count, rng):
    """Rank simultaneous counterfactual writes without enumerating an input bus."""
    n, m = oracle.n, oracle.m
    state = had_one = had_zero = 0
    actions = []
    rows = [sum(1 << j for j in row) for b in taps.banks for row in b.state]
    untouched = set(rows)
    candidates = max(8, min(64, 16384 // max(1, n, m)))
    lanes = (1 << candidates) - 1
    logic = _Logic(lanes)
    for tick in range(count):
        data = [rng.getrandbits(candidates - 2) << 2 | 2 for _ in range(n)]
        v = {"0": 0, "1": lanes, "x": 0, "z": 0}
        v.update(zip(oracle.ins, data, strict=True))
        v.update(
            (k, lanes if state & (1 << i) else 0) for i, k in enumerate(oracle.states)
        )
        for k, op, pins in oracle.ops:
            v[k] = logic.gate(op, [v[p] for p in pins])
        d = [v[k] for k in oracle.d]
        scored = []
        for j in range(candidates):
            new = _word(d, j)
            change = new ^ state
            newly = ((new & ~had_one) | (state & ~new & ~had_zero)).bit_count()
            fresh = sum(bool(change & r) for r in untouched)
            scored.append(
                (
                    (
                        fresh,
                        newly,
                        bool(new and tick == count - 1),
                        rng.getrandbits(16),
                    ),
                    j,
                    new,
                )
            )
        _, chosen, new = max(scored)
        actions.append(_word(data, chosen))
        untouched = {r for r in untouched if not r & (state ^ new)}
        had_one |= new
        had_zero |= state & ~new
        state = new
    return (
        had_zero.bit_count(),
        had_one.bit_count(),
        -len(untouched),
        bool(state),
    ), actions


def generate(out: Path, oracle, *, limit=512, cycles=None, trace=None, seed=2604):
    """Return a directed patterns.Program for a pure SRAM assembly, else None.

    Call before the ordinary oracle.generate fallback. A supplied trace or
    any non-memory state always retains the compiler's normal program.
    """
    if trace is not None or not oracle.clock:
        return None
    out = Path(out)
    if not (out / "netlist.json").is_file():
        return None
    instances = _read(out / "netlist.json").get("instances", [])
    total = sum(m["depth"] * m["width"] for m in instances if m["kind"] in ("sram","sram_1r1w","sram_2r1w"))
    if not total or total != oracle.m:
        return None
    if any(
        k.lower() in {"rst", "reset", "i_rst", "reset_n", "rst_n"}
        for k in oracle.c.inputs
    ):
        return None
    taps = _Taps(_read(out / "physical.json"), instances, oracle)
    if len(taps.owned) != oracle.m:
        return None
    _require(
        type(limit) is int and limit >= 1 and type(seed) is int,
        "invalid SRAM test budget or seed",
    )
    count = (
        cycles
        if cycles is not None
        else min(limit, max(64, 3 * sum(b.depth for b in taps.banks)))
    )
    _require(type(count) is int and count >= 1, "invalid SRAM cycle count")
    try:
        edges, reads = _directed(taps, count, random.Random(seed))
        label = "SRAM address sweep"
    except _ComplexAddress:
        # Deterministic restarts are bounded. Stop as soon as both polarities
        # have been reached on every storage bit, including indirect addresses.
        best = None
        for attempt in range(4):
            score, candidate = _guided(
                oracle, taps, count, random.Random(seed + attempt)
            )
            if best is None or score > best:
                best, edges = score, candidate
            if best[0] == oracle.m:
                break
        reads = []
        label = "SRAM directed search"
    zero = "0" * (oracle.n + 1)
    words = [zero]
    for value in edges:
        data = patterns.word(value, oracle.n)
        words.extend((data + "0", data + "1", data + "0"))
    for value in reads:
        words.append(patterns.word(value, oracle.n) + "0")
    if words[-1] != zero:
        words.append(zero)
    result = oracle.drive(words)
    _require(result.edges == count, "incomplete directed clock sequence")
    result.coverage = "directed SRAM transitions"
    result.label = label
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--mode", choices=("auto", "game", "offline"), default="auto")
    p.add_argument("--summary", action="store_true", help="omit per-bit details")
    opt = p.parse_args(argv)
    try:
        result = analyze(opt.out, mode=opt.mode)
    except ValueError as exc:
        p.exit(1, str(exc) + "\n")
    if opt.summary:
        for bank in result["banks"].values():
            bank.pop("rows")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    main()
