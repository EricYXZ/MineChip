"""Offline falsification and measured cost of a guarded write-data master."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from rededa import rtl
from rededa.pnr import near_bank_lvs
from rededa.synth.cluster_logic import _reference
from rededa.verify import levels, preview, redproof, ticks
from rededa.verify.memory_ticks import WordMonitor

from . import bank_guard
from .bank_guard import require


def _json(value):
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    )


def _file(file, data, replay):
    raw = _json(data)
    if not replay:
        with file.open("xb") as stream:
            stream.write(raw)
    require(
        not file.is_symlink() and file.read_bytes() == raw, "different evidence in " + file.name
    )
    return sha256(raw).hexdigest()


def _contract(before, after, columns, *, interior=True):
    """Prove all prior arbitrary Q, reads, next Q, and physical mask contacts."""
    old, reference = before
    trial, physical = after
    raw = reference.graph
    net = dict(physical.graph, outputs=physical.graph["outputs"].copy())
    g = rtl.Graph()
    g.clock = raw["clock"]
    g.inputs = {key: g.make("IN", key) for key in raw["inputs"]}
    g.state_bits = {key: g.make("IN", key) for key in raw["state"]}
    literal = {raw["inputs"][key]: n for key, n in g.inputs.items()}
    literal.update({raw["state"][key]: n for key, n in g.state_bits.items()})
    for n in reference.order:
        if n in literal:
            continue
        op, pins = raw["nodes"][n]
        args = [literal[q] for q in pins]
        if op == "OR":
            literal[n] = g.make("OR", *args)
        elif op in ("NOT", "BUF"):
            literal[n] = -args[0] if op == "NOT" else args[0]
        else:
            require(op in ("TRUE", "FALSE"), "unsupported reference operator")
            literal[n] = 1 if op == "TRUE" else -1
    g.next_bits = {k: literal[v] for k, v in raw["next"].items()}
    g.outputs = {k: literal[v] for k, v in raw["outputs"].items()}
    if interior:
        assignments = {q: c for c in columns for q in c.storage}
        for i, (key, r) in enumerate(sorted(trial.reg.items(), key=lambda item: item[1]["q"])):
            c = assignments[r["q"]]
            d = g.inputs[old.inputs[c.data]]
            mask = g.inputs[old.inputs[c.enable]]
            goals = (
                (g.make("AND", d, mask), physical.ids[r["d"]]),
                (literal[raw["write_enable"][key]], net["write_enable"][key]),
            )
            for j, (value, node) in enumerate(goals):
                role = f"guard_{i}_{j}"
                require(role not in g.outputs, "name collision with observation port")
                g.outputs[role] = value
                net["outputs"][role] = node
    return _reference(g), net


def _proof(before, after, columns, folder, replay, *, interior=True, expected="PROVED"):
    gold, net = _contract(before, after, columns, interior=interior)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    hashes = {
        name: _file(folder / name, body, replay)
        for name, body in (("reference.json", asdict(gold)), ("physical.json", net))
    }
    if not replay:
        redproof.prove(gold, net, folder, lemmas=True, timeout_ms=180000)
    report = redproof.replay(gold, net, folder, timeout_ms=180000)
    require(report["status"] == expected, "unexpected equivalence verdict")
    for name in ("redproof.json", "redproof.trace", "counterexample.json"):
        path = folder / name
        if path.is_file():
            hashes[name] = sha256(path.read_bytes()).hexdigest()
    return dict(
        hashes=hashes,
        **{
            k: report[k]
            for k in (
                "status",
                "state_bits",
                "checked_bits",
                "physical_graph_sha256",
                "miter_sha256",
            )
        },
    )


def _activity_cases(e, columns, count, seed, mode):
    controls = sorted({c.enable for c in columns})
    pins = sorted(p for p, n in e.inputs.items() if n != e.clock)
    data = Random(seed)
    masks = Random(seed + 1)
    for i in range(count):
        row = {p: data.getrandbits(1) for p in pins}
        for j, p in enumerate(controls):
            choices = {
                "idle": False,
                "sparse": masks.randrange(8) == 0,
                "burst": (i + 3 * j) % 16 < 4,
                "mixed": bool(masks.getrandbits(1)),
                "busy": True,
            }
            row[p] = int(choices[mode])
        yield row


def _oracle(before, rows):
    e, circuit = before
    q = dict.fromkeys(e.reg, 0)
    edges = []
    for i, row in enumerate(rows):
        pins = {e.inputs[p]: v for p, v in row.items()}
        nxt = circuit.values(pins, q)["next"]
        for key in q:
            if nxt[key] != q[key]:
                edges.append((i, e.reg[key]["q"], int(nxt[key])))
        q = nxt
    return sorted(edges), {e.reg[k]["q"]: int(bit) for k, bit in q.items()}


class _Meter:
    """Count changes and an irreducible settled-phase floor at actual device sites."""

    def __init__(self, e, phy, devices, horizon):
        self.watch = WordMonitor(phy.stats, devices, {}, 65536, ())
        self.horizon = horizon
        self.q = {r["q"] for r in e.reg.values()}
        self.data = {r["d"] for r in e.reg.values()}
        require(len(self.q) == len(self.data), "a D endpoint is shared between bits")
        self.edges = []
        self.taps = 0
        self.phase = None
        self.flips = set()
        self.minimum = 0

    def changed_at(self, network, site, value):
        self.watch.changed_at(network, site, value)
        if network.devices[site].kind == "source":
            return
        step = network.now // self.horizon
        if self.phase != step:
            self.minimum += len(self.flips)
            self.flips.clear()
            self.phase = step
        if site in self.flips:
            self.flips.remove(site)
        else:
            self.flips.add(site)
        if site in self.q:
            require(step % 3 == 1, "Q transition outside the write phase")
            self.edges.append((step // 3, site, int(bool(value))))
        if site in self.data:
            self.taps += 1


def simulate(pair, columns, rows, oracle, horizon, *, guarded):
    e, phy = pair
    (clock,) = (q for q, name in e.inputs.items() if name == e.clock)
    initial = levels.settled(e, {}, {})
    levels.passive_levels(e, initial)
    devices = preview.devices_for(e, initial)
    meter = _Meter(e, phy, devices, horizon)
    network = ticks.Network(devices, monitor=meter, event_limit=10_000_000)
    drives = []
    last = dict.fromkeys((c.data for c in columns), 0)
    necessary = 0
    for i, row in enumerate(rows):
        epoch = i * 3 * horizon
        drives.extend((epoch, p, 15 * value) for p, value in row.items())
        drives.extend(((epoch + horizon, clock, 15), (epoch + 2 * horizon, clock, 0)))
        for c in columns:
            target = row[c.data] & (row[c.enable] if guarded else 1)
            if target != last[c.data]:
                necessary += len(c.storage)
            last[c.data] = target
    observed = network.run(drives, len(rows) * 3 * horizon)
    require(
        not observed["pending"] and not observed["warning_counts"] and not meter.watch.active,
        "unstable, late or overlapping writes: " + str(observed["warning_counts"]),
    )
    edges, q = oracle
    require(
        sorted(meter.edges) == edges
        and all(bool(network.values[p]) == bit for p, bit in q.items()),
        "observed storage does not follow the old binary master",
    )
    require(
        meter.taps >= necessary and meter.watch.closed == meter.watch.opened,
        "missing local transition or unclosed write gate",
    )
    return dict(
        input_assignments=len(rows),
        changes=observed["predicted_changes"],
        phase_floor=meter.minimum + len(meter.flips),
        peak=observed["peak_changes_per_gt"],
        events_by_kind=observed["changes_by_kind"],
        opened=meter.watch.opened,
        closed=meter.watch.closed,
        changed_q=len(meter.edges),
        d_endpoint_changes=meter.taps,
        d_endpoint_floor=necessary,
        d_extra=meter.taps - necessary,
        trace_sha256=sha256(_json(sorted(meter.edges))).hexdigest(),
    )


def compare(
    source,
    *,
    count=32,
    seed=4681,
    profiles=("idle", "sparse", "burst", "mixed", "busy"),
    folder=None,
    replay=False,
    negative=False,
    balance=False,
):
    require(type(count) is int and count >= 2, "at least two complete cycles required")
    old = near_bank_lvs._probe(source)
    trial, columns, new = bank_guard.build(source, balance=balance)
    a = bank_guard.metrics(source, old)
    b = bank_guard.metrics(trial, new)
    model = bank_guard.estimate(source, old[0], columns, balance=balance)
    bank_guard.check_estimate(a, b, model)
    profile = {}
    horizon = 2 * max(old[1].stats["delay_rt"], new[1].stats["delay_rt"]) + 16
    sources = {c.enable for c in columns}
    destination = {name: p for p, name in new[0].inputs.items()}
    remap = {p: destination[name] for p, name in old[0].inputs.items()}
    mapped = bank_guard.rebind(columns, old[0], new[0])
    for mode in profiles:
        rows = list(_activity_cases(old[0], columns, count, seed, mode))
        oracle = _oracle(old, rows)
        before = simulate(old, columns, rows, oracle, horizon, guarded=False)
        matching = [{remap[p]: v for p, v in row.items()} for row in rows]
        after = simulate(new, mapped, matching, oracle, horizon, guarded=True)
        require(
            all(before[k] == after[k] for k in ("opened", "closed", "changed_q", "trace_sha256")),
            "guard changed write selection",
        )
        low = sum(not row[c] for c in sources for row in rows)
        profile[mode] = dict(
            disabled=low,
            group_cycles=len(sources) * len(rows),
            baseline=before,
            guard=after,
            delta=after["changes"] - before["changes"],
            delta_fraction=after["changes"] / before["changes"] - 1,
        )
    result = dict(
        format="minechip/write-bitline-screen-1",
        scope="offline binary master; no JVM",
        status="MEASURED",
        baseline=a,
        guard=b,
        groups=len(sources),
        profiles=profile,
        columns=len(columns),
        seed=seed,
        phase_gt=horizon,
        analytical=model,
    )
    spec = source.spec
    result["master"] = dict(
        rows=spec.rows,
        width=spec.width,
        groups=spec.groups,
        q_y=spec.q_y,
        clock_pad_rt=spec.clock_pad_rt,
        south_read=spec.south_read,
        south_data=spec.south_data,
        read_taps=spec.read_taps,
    )
    result["cycles"] = count
    if balance:
        result["balanced"] = balance
    result["profile_order"] = list(profiles)
    if folder is not None:
        folder = Path(folder)
        if not replay:
            folder.mkdir(parents=True, exist_ok=False)
        for label, master in (("baseline", source), ("guard", trial)):
            body = dict(
                inputs=master.inputs,
                outputs=master.outputs,
                registers=master.registers,
                clock=master.clock,
                blocks=[[*p, raw] for p, raw in sorted(master.blocks.items())],
            )
            result[label]["geometry_sha256"] = _file(folder / (label + ".json"), body, replay)
        result["bindings_sha256"] = _file(
            folder / "columns.json", [asdict(c) for c in columns], replay
        )
        result["proof"] = _proof(old, new, columns, folder / "proof", replay)
        if negative:
            c = columns[0]
            bad = deepcopy(trial)
            (branch,) = (q for q in new[0].driven[c.junction] if q not in source.blocks)
            del bad.blocks[branch]
            faulty = near_bank_lvs._probe(bad)
            result["missing_guard"] = dict(
                point=branch,
                public=_proof(
                    old, faulty, columns, folder / "unguarded-public", replay, interior=False
                ),
                full=_proof(
                    old,
                    faulty,
                    columns,
                    folder / "unguarded-full",
                    replay,
                    expected="COUNTEREXAMPLE",
                ),
            )
        _file(folder / "summary.json", result, replay)
    return result


def replay(folder):
    """Regenerate both native masters and check timing, vectors, cones and witnesses."""
    from rededa.pnr import near_bank

    folder = Path(folder)
    data = json.loads((folder / "summary.json").read_bytes())
    require(data["format"] == "minechip/write-bitline-screen-1", "wrong experiment format")
    source = near_bank.make(**data["master"])
    return compare(
        source,
        count=data["cycles"],
        seed=data["seed"],
        profiles=data["profile_order"],
        folder=folder,
        replay=True,
        negative="missing_guard" in data,
        balance=data.get("balanced", False),
    )


def main(argv=None):
    from argparse import ArgumentParser
    from rededa.pnr import near_bank

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--rows", type=int, default=16)
    parser.add_argument("--width", type=int, default=32)
    parser.add_argument("--groups", type=int, default=4)
    parser.add_argument("--cycles", type=int, default=32)
    parser.add_argument("--seed", type=int, default=4681)
    parser.add_argument("--first-row", type=int, default=0)
    parser.add_argument("--south-read", action="store_true")
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--balance", action="store_true")
    parser.add_argument("--fold", action="store_true")
    parser.add_argument("--replay", action="store_true")
    opts = parser.parse_args(argv)
    if opts.replay:
        result = replay(opts.folder)
    else:
        master = near_bank.make(
            range(opts.first_row, opts.rows + opts.first_row),
            opts.width,
            opts.groups,
            south_read=opts.south_read,
        )
        result = compare(
            master,
            count=opts.cycles,
            seed=opts.seed,
            folder=opts.folder,
            negative=opts.negative,
            balance="fold" if opts.fold else opts.balance,
        )
    print("master", result["master"])
    for side in ("baseline", "guard"):
        print(side, {k: v for k, v in result[side].items() if k != "inputs"})
    print("proof", result["proof"]["status"], result["proof"]["checked_bits"], "bits")
    for key, row in result["profiles"].items():
        print(
            key,
            "changes",
            row["baseline"]["changes"],
            row["guard"]["changes"],
            "ratio",
            round(row["delta_fraction"], 5),
            "extra D",
            row["guard"]["d_extra"],
        )
    if "missing_guard" in result:
        print(
            "missing guard:",
            result["missing_guard"]["public"]["status"],
            result["missing_guard"]["full"]["status"],
        )


if __name__ == "__main__":
    main()
