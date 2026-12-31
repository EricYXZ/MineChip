"""Independent electrical checks for a staggered single-copy 1R1W master.

The original physical bank supplies the port correspondence only. The
reference uses the logical row codes, independent write and read addresses,
arbitrary old Q and one true write enable. It observes each actual data
inlet, write permission, read suppression and masked contribution, both
half collectors, the public sense outputs and every next-state bit.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from math import prod

from rededa import rtl
from rededa.pnr import near_bank_lvs
from rededa.synth.cluster_logic import _reference
from rededa.verify import lvs, redproof

from .bank_guard import Truth
from .bank_guard_study import _file


def check(ok, reason):
    if not ok:
        raise ValueError("interleaved binary array: " + reason)


@dataclass(frozen=True)
class Boundary:
    data: tuple
    enable: str
    read_address: tuple
    write_address: tuple
    outputs: tuple
    names: tuple
    rows: tuple


def boundary(master, pair):
    """Recover port roles and ordinal order from the old, independently wired master."""
    e, physical = pair
    measurement = near_bank_lvs._measure(master, e, physical)
    pins = measurement["inputs"]

    def role(kind):
        return sorted((n for n, p in pins.items() if p["kind"] == kind),
                      key=lambda n: master.inputs[n][0])

    data = tuple(role("data"))
    outputs = tuple(sorted(master.outputs, key=lambda n: master.outputs[n][0]))
    read = tuple(reversed(role("read")))
    write = set(role("control"))
    graph = physical.graph
    truth = Truth(physical)
    width = master.spec.width
    codes = master.spec.rows
    names = tuple(sorted(e.reg, key=lambda n: (e.reg[n]["q"][2], e.reg[n]["q"][0])))
    shared = set(graph["inputs"].values())
    for name in names[::width]:
        support, vector = truth.table(graph["write_enable"][name])
        check(vector.bit_count() == 1, "the native bank does not have one-hot write conditions")
        high = vector.bit_length() - 1
        shared &= {node for i, node in enumerate(support) if high >> i & 1}
    check(len(shared) == 1, "the original bank has no unique common positive write factor")
    enable, = (name for name, node in graph["inputs"].items() if node in shared)
    check(enable in write, "write factor is not an external control")
    write.remove(enable)
    write = tuple(sorted(write, key=lambda n: -master.inputs[n][0]))
    check(
        len(data) == len(outputs) == width
        and len(read) == len(write) == max(codes).bit_length()
        and len(names) == len(codes)*width
        and set(e.inputs.values()) == {e.clock, enable, *data, *read, *write},
        "incomplete port or row mapping",
    )
    return Boundary(data, enable, read, write, outputs, names, codes)


def _arm(e, q):
    """Find both operands of the output NOR at the true Q contact."""
    front = lvs.shift(q, e.dirs[q], -1)
    check(lvs.conductor(e.kind(front)) and e.driven[front] == [q], "shared Q socket")
    low = lvs.shift(front, lvs.UP)
    arm = lvs.shift(front, lvs.UP, 3)
    check(
        e.kind(low) == "redstone_torch" and e.pin(low) == (q,)
        and e.kind(arm) == "redstone_torch" and low in e.pin(arm)
        and len(e.pin(arm)) == 2,
        "read mask does not consume the real Q complement",
    )
    mismatch, = (p for p in e.pin(arm) if p != low)
    check(
        e.kind(mismatch) == "repeater" and mismatch not in e.locks and e.delay[mismatch] == 1,
        "read mismatch must go through one physical gate",
    )
    return mismatch, arm


def _merge(e, name):
    """Trace the true last merge, including any bidirectional top tap."""
    final = e.outputs[name]
    seen = set()
    inverted = False
    while True:
        check(final not in seen and e.kind(final) in {"repeater", "redstone_torch"}
              and final not in e.locks and e.delay[final] == 1, "unrestored output")
        seen.add(final)
        inverted ^= e.kind(final) == "redstone_torch"
        contact = lvs.shift(final, e.dirs[final])
        parents = e.pin(final)
        if len(parents) != 1:
            break
        final, = parents
    check(
        not inverted and lvs.conductor(e.kind(contact)) and len(parents) in (2, 3)
        and set(e.driven[contact]) == set(parents),
        "missing or shared half-bank merge",
    )
    a, *rest = sorted(parents, key=lambda p: (p[1], p[2]))
    check(
        a == lvs.shift(contact, lvs.DOWN) and e.kind(a) in lvs.TORCH
        and all(e.kind(q) == "repeater" and e.dirs[q][2]
                and lvs.shift(q, e.dirs[q], -1) == contact for q in rest),
        "the two read arms have exchanged decks or polarity",
    )
    return contact, a, rest


def miter(contract, pair, *, internal=True):
    e, physical = pair
    actual = physical.graph
    spec = contract
    width = len(spec.outputs)
    check(
        set(e.reg) == set(spec.names)
        and set(e.outputs) == set(spec.outputs)
        and set(actual["inputs"]) == {spec.enable, *spec.data, *spec.write_address, *spec.read_address}
        and len(e.locks) == len(spec.names) == len(set(e.locks.values())),
        "missing, extra or aliased state or terminal",
    )
    g = rtl.Graph()
    g.clock = actual["clock"]
    g.inputs = {name: g.make("IN", name) for name in actual["inputs"]}
    g.state_bits = {name: g.make("IN", name) for name in actual["state"]}
    net = dict(actual, outputs=actual["outputs"].copy())
    taps = {}

    def observe(label, expected, node, point):
        if internal:
            check(label not in net["outputs"] and label not in taps, "duplicated internal goal")
            g.outputs[label], net["outputs"][label], taps[label] = expected, node, point

    def decode(bus, code):
        pins = tuple(g.inputs[n] for n in bus)
        return g.make("AND", *(n if code >> i & 1 else -n for i, n in enumerate(pins)))

    halves = [[[], []] for _ in range(width)]
    for ri, address in enumerate(spec.rows):
        reading = decode(spec.read_address, address)
        writing = g.make("AND", g.inputs[spec.enable], decode(spec.write_address, address))
        for bit, data_name in enumerate(spec.data):
            index = ri * width + bit
            key = spec.names[index]
            r = e.reg[key]
            q = r["q"]
            check(
                e.kind(q) == "repeater" and q == r["slave"] and r["lock"] == e.locks[q]
                and r["close_rt"] - r["open_rt"] == 4
                and e.pin(q) == (r["d"],) and e.delay[q] == 1,
                "cell is not an independently side-locked one-bit register",
            )
            old, d = g.state_bits[key], g.inputs[data_name]
            g.next_bits[key] = g.make("OR", g.make("AND", writing, d),
                                      g.make("AND", -writing, old))
            active = g.make("AND", old, reading)
            halves[bit][ri % 2].append((q[2] + 1, active))
            mismatch, arm = _arm(e, q)
            observe(f"data_{index}", d, physical.ids[r["d"]], r["d"])
            observe(f"enable_{index}", writing, actual["write_enable"][key], r["lock"])
            observe(f"suppress_{index}", -reading, physical.ids[mismatch], mismatch)
            observe(f"sense_{index}", active, physical.ids[arm], arm)
    for bit, name in enumerate(spec.outputs):
        pair_bits = [g.make("OR", *(v for _, v in items)) for items in halves[bit]]
        g.outputs[name] = g.make("OR", *pair_bits)
        if internal:
            merge, low, upper = _merge(e, name)
            observe(f"deck_{bit}_0", pair_bits[0], physical.ids[low], low)
            count = 0
            for i, contact in enumerate(upper, 1):
                sensed = [v for z, v in halves[bit][1] if (z - merge[2]) * e.dirs[contact][2] > 0]
                check(bool(sensed), "read arm has no eligible cells")
                count += len(sensed)
                observe(f"deck_{bit}_{i}", g.make("OR", *sensed), physical.ids[contact], contact)
            check(count == len(halves[bit][1]), "lost upper row or double-counted tap")
    return _reference(g), net, taps


def prove(contract, pair, folder, *, replay=False, expected="PROVED", internal=True):
    gold, net, taps = miter(contract, pair, internal=internal)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    hashes = {
        k: _file(folder / k, v, replay)
        for k, v in (("reference.json", asdict(gold)), ("physical.json", net),
                     ("contacts.json", taps))
    }
    if not replay:
        redproof.prove(gold, net, folder, lemmas=True, timeout_ms=180000)
    report = redproof.replay(gold, net, folder, timeout_ms=180000)
    check(report["status"] == expected, "unexpected physical equivalence verdict")
    if expected == "PROVED":
        check(
            len(contract.names) == report["state_bits"] and report["checked_bits"]
            == len(contract.names) + len(contract.outputs) + len(taps),
            "incomplete output, state or branch proof",
        )
    for name in ("redproof.json", "redproof.trace", "counterexample.json"):
        path = folder / name
        if path.is_file():
            hashes[name] = sha256(path.read_bytes()).hexdigest()
    return dict(
        status=report["status"], state_bits=report["state_bits"],
        checked_bits=report["checked_bits"], internal=len(taps),
        graph_sha256=report["physical_graph_sha256"], miter_sha256=report["miter_sha256"],
        hashes=hashes,
    )


def metrics(master, pair):
    e, physical = pair
    time = near_bank_lvs._measure(master, e, physical)
    check(
        time["clock_delay_rt"] == master.clock_delay_rt and time["width_rt"] == 4
        and physical.stats["cts"]["skew_rt"] == 0
        and len(physical.stats["cts"]["bank_pulses"]) == 1,
        "the nominal timing or pulse count differs from actual latch timing",
    )
    starts = list(time["inputs"].values())
    rise = Counter(e.kind(p) for p in e.clocks)
    dims = tuple(max(p[i] for p in master.blocks)-min(p[i] for p in master.blocks)+1
                 for i in range(3))
    materials = Counter(e.kind(p) for p in master.blocks)
    return dict(
        blocks=len(master.blocks), volume=prod(dims), xz=dims[0]*dims[2], size=dims,
        materials=dict(sorted(materials.items())),
        physical_clock=dict(sorted(rise.items())),
        chunks=len({(x//16, z//16) for x, _, z in master.blocks}),
        clock_rt=time["clock_delay_rt"], q_read_min_rt=time["q_read_min_rt"],
        q_read_max_rt=time["q_read_max_rt"],
        address_read_max_rt=max(p["max_rt"] for p in starts if p["kind"] == "read"),
        d_max_rt=max(p["max_rt"] for p in starts if p["kind"] == "data"),
        setup_rt=max(p.get("setup_rt", 0) for p in starts),
        hold_rt=max(p.get("hold_rt", 0) for p in starts),
        max_settle_gt=physical.stats["settle_gt"], width_rt=time["width_rt"],
        skew_rt=physical.stats["cts"]["skew_rt"], memory_bits=len(e.reg),
        clock_sinks=physical.stats["cts"]["sinks"],
    )
