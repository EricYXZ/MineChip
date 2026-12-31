"""Independent boundary checks for an installed physical address hold.

Every hold electrode is first traced on the complete die. Its extra positive
pulse is verified as a separate phase domain before the four-RT write tree
is examined. No blocks are removed from the measured image. The ordinary
binary phase uses the true transparent data path. The delayed phase charges
each real output suffix from the verified simultaneous release time.
"""
from __future__ import annotations

from graphlib import TopologicalSorter
from hashlib import sha256
from types import SimpleNamespace

from rededa.pnr import near_bank_lvs, near_bank_proof
from rededa.verify import hybrid_timing, lvs

from . import address_capture_inspect, address_capture_proof, address_fast_source
from .address_capture_budget import _suffix
from .address_install import point
from .bank_guard_study import _json
from .short_bank_proof import check


def _emitter(e, terminal):
    source, = e.driven[terminal]
    return source


def _arrive(e, terminal, active, origin=None, *, roles=None):
    """Price a private electrically positive route from the measured socket."""
    node = _emitter(e, terminal)
    if origin is None:
        origin = node
    incoming = node
    chain, used, delay = [], set(), 0
    invert = False
    while node != origin:
        check(node in active and node not in used and e.kind(node) in lvs.TORCH | {"repeater"}
              and node not in e.locks, "external interface wire is shared or contains state")
        if roles is not None:
            roles.add(node)
        dt = int(e.prop(node, "delay", "1"))
        check(1 <= dt <= 4 and dt == e.delay[node], "wrong interface device delay")
        chain.append([*node, dt])
        used.add(node)
        delay += dt
        invert ^= e.kind(node) in lvs.TORCH
        node, = e.pin(node)
    check(not invert, "negative interface wire")
    return incoming, delay, chain


def _leads(e, design):
    active = set(map(tuple, design["service"]))
    used, read, replaced, control = set(), {}, {}, None
    for row in design["inputs"].values():
        initial = tuple(row["upstream"])
        check(_emitter(e, tuple(row["start"])) == initial, "unbound external source")
        end = tuple(row["end"])
        _, dt, _ = _arrive(e, end, active, initial, roles=used)
        check(dt == row["delay_rt"], "different inlet delay")
        if end == tuple(design["clock"]["end"]):
            control = _emitter(e, end)
    check(control is not None, "no common clock service found")
    if row := design.get("relocated"):
        driver, elapsed, _ = _arrive(e, tuple(row["end"]), active, tuple(row["upstream"]), roles=used)
        check(elapsed == row["delay_rt"], "lifted clock no longer has its real delay")
        replaced[tuple(row["former_driver"])] = driver
    for key, row in design["outputs"].items():
        prior = tuple(row["former_driver"])
        origin = _emitter(e, tuple(row["start"]))
        actual, delay, path = _arrive(e, tuple(row["end"]), active, origin, roles=used)
        check(delay == row["delay_rt"] and e.pin(tuple(row["load"])) == (actual,),
              "displaced output phase or first user")
        check(prior not in replaced and actual not in replaced.values(), "crossed or aliased outputs")
        read[key] = dict(path=path, delay_rt=delay)
        replaced[prior] = actual
    check(used == active.intersection(e.inputs_by_device), "hidden or unused active routing hardware")
    return read, replaced, control


def external(e, area, *, old=None, bind=None):
    """Hash every external timing arc after replacing only the cut's driver symbols."""
    names = frozenset(e.layout["near_banks"][area]["names"].values())
    if bind is not None:
        ports = {v: u for u, v in bind.items()}
    else:
        ports = {}
    digest = sha256()
    count = 0
    for q in sorted(e.inputs_by_device):
        if q in old:
            continue
        sources = tuple(ports.get(p, p) for p in e.inputs_by_device[q])
        check(not any(p in old and p not in ports for p in e.inputs_by_device[q]),
              "external electrical loading on a private bank or connector")
        digest.update(_json([q, sources, e.delay.get(q), e.locks.get(q)]))
        count += 1
    registers = {}
    for name, r in e.reg.items():
        if name not in names:
            registers[name] = {k: ports.get(r[k], r[k])
                               for k in ("q", "d", "lock", "gate", "slave", "master") if k in r}
    return dict(
        loaded_nodes=count, graph_sha256=digest.hexdigest(),
        register_sha256=sha256(_json(registers)).hexdigest(),
        pins_sha256=sha256(_json([sorted(e.inputs.items()), e.outputs])).hexdigest(),
    )


def prior(e, area, body, design):
    """Record the signed external graph before changing any read path."""
    private = {point(tuple(row[:3]), design["offset"]) for row in body["blocks"]}
    prior = {}
    if row := design.get("relocated"):
        private.update(map(tuple, row["old_steps"]))
        driver = tuple(row["former_driver"])
        prior[driver] = driver
    for route in design["outputs"].values():
        private.update(map(tuple, route["retired"]))
        key = tuple(route["former_driver"])
        prior[key] = key
    # Keep only the last driver symbol. We compare its user, not its
    # private incoming wire, in both the old and new electrical graph.
    private.update(prior)
    return external(e, area, old=private, bind=prior)


def _phase(e, area, design, standalone, guarded, contract, bounds):
    """Audit every electrical arc of the auxiliary domain before separating it."""
    check(design["reflection"] is None, "the measured hold is not available reflected")
    master, pair = standalone
    bare, timing = address_capture_inspect.inspect(master, guarded, pair, contract, bounds)
    offset = tuple(design["offset"])
    info = e.layout["near_banks"][area]
    delta = near_bank_proof._translation(guarded, e, info["names"])
    check(offset == delta, "a placed Q contact moved")
    identified = set(bare.inputs_by_device) - set(pair[0].inputs_by_device)
    gate = {point(q, offset): point(side, offset) for q, side in timing["address_locks"]}
    extra = {point(p, offset) for p in identified}
    clock_pin, = (q for q, k in bare.inputs.items() if k == bare.clock)
    actual_clock = _emitter(e, tuple(info["inputs"][bare.clock]))
    check(all(e.locks[q] == v for q, v in gate.items()),
          "installed address contact lost its exact driver")
    for q in identified:
        actual = point(q, offset)
        reference = {actual_clock if p == clock_pin else point(p, offset)
                     for p in bare.inputs_by_device[q]}
        check(e.kind(actual) == bare.kind(q) and set(e.pin(actual)) == reference
              and e.delay[actual] == bare.delay[q] and actual not in e.locks,
              "another device drives the control aperture")
    check(not any(q not in extra and any(p in extra for p in deps)
                  for q, deps in e.inputs_by_device.items()),
          "auxiliary control drives an unpriced external load")
    check({q: p for q, p in e.locks.items() if p in extra} == gate,
          "undeclared secondary use of the address lock")
    check(all(e.b[point(q, offset)] == v for q, v in guarded.blocks.items()),
          "a measured master device differs from its phase proof")
    # Only the non-writing clock domain is removed from the conventional
    # aperture analysis. Its equations, side loads and actual device levels
    # remain available for independent readback and pulse analysis.
    memory = {q: e.inputs_by_device.pop(q) for q in extra}
    for q in gate:
        del e.locks[q]
    return bare, timing, memory, gate


def _static(e, standalone, guarded, local, area):
    master, pair = standalone
    old, _ = pair
    guarded_bare = SimpleNamespace(
        inputs=old.inputs, outputs=old.outputs, reg=old.reg, locks=local.locks,
        inputs_by_device=dict(old.inputs_by_device),
    )
    guarded_bare.inputs_by_device.update({
        p: deps for p, deps in local.inputs_by_device.items() if p not in old.inputs_by_device
    })
    info = e.layout["near_banks"][area]
    binding = near_bank_proof._binding(guarded, guarded_bare, e, tuple(info["offset"]))
    check(binding["names"] == info["names"] and master.inputs == guarded.inputs,
          "an installed array storage index or pin moved")
    return binding


def _tail(e, outlets, epoch):
    deps, costs, _, _ = hybrid_timing._contacts(e)
    order = tuple(TopologicalSorter(deps).static_order())
    windows, _, origin, launch = hybrid_timing._capture(e, order, deps, costs)
    targets = []
    for r in e.reg.values():
        if "master" in r:
            targets.append((r["d"], 2))
        elif "gate" in r:
            targets.append((r["gate"], 0))
        else:
            targets.extend(((r["d"], 1), (r["lock"], 0)))
    public = list(e.outputs.values()) + [v["relay"] for v in e.toggle_copies.values()]
    suffix = _suffix(e, order, deps, costs, targets, [(q, launch-origin) for q in public], outlets)
    peaks = []
    for category, row in suffix.items():
        for i, (cost, terminal) in enumerate(zip(row["delay_rt"], epoch, strict=True)):
            if cost is not None:
                peaks.append((cost + terminal, category, i, terminal, cost))
    latest, family, bit, delivered, dt = max(peaks)
    return dict(
        paths=suffix, latest_rt=latest, path=family, bit=bit, terminal_rt=delivered,
        suffix_rt=dt, clock_epoch_rt=launch, windows=len(windows),
    )


def audit(e, area, design, standalone, guarded, contract, source, limits, previous,
          *, proof_folder, replay=False):
    """Jointly bind all 992 memory states, five temporary holds and the external CPU."""
    e.trace_devices()
    leads, mapping, clock_board = _leads(e, design)
    local, timing, controls, gates = _phase(
        e, area, design, standalone, guarded, contract, limits,
    )
    physical = near_bank_lvs.extract(e)
    timing_all = hybrid_timing.audit(e, physical)
    tree = physical.stats["cts"]
    pins = [point(standalone[1][0].outputs[key], design["offset"]) for key in contract.outputs]
    suffix = _tail(e, pins, timing["output_rt"])
    check(timing_all["launch_rt"] == source["launch_rt"]
          and timing_all["launch_rt"] == e.arr[clock_board] + timing["clock_rt"],
          "the real clock stem or write epoch is not conserved")
    # This graph is taken at the quiescent cut. The following suffix is
    # charged again from the later real hold-release event for every bit.
    address = address_fast_source._slice(e, source)
    check(_json(address) == _json(source["devices"]), "the routed source projection moved")
    e.inputs_by_device.update(controls)
    e.locks.update(gates)
    binding = _static(e, standalone, guarded, local, area)
    private = {point(p, design["offset"]) for p in guarded.blocks}
    private.update(map(tuple, design["service"]))
    after = external(e, area, old=private, bind=mapping)
    check(previous == after, "a service wire or moved read terminal disturbed the CPU")
    phase = address_capture_proof.prove(
        proof_folder, local, standalone[1], contract, timing, replay=replay,
    )
    check(phase["state_bits"] == len(design["mapped_registers"]), "missing state phase goal")
    combined = max(tree["feedback_rt"], suffix["latest_rt"])
    return dict(
        status="SCREENED", sample_phase=phase,
        clock=dict(insertion_rt=tree["insertion_rt"], skew_rt=tree["skew_rt"],
                   min_bank_hold_rt=tree["min_bank_hold_rt"], half_rt=tree["min_half_rt"],
                   quiescent_feedback_rt=tree["feedback_rt"], complete_rt=combined,
                   required_half_rt=max(tree["min_half_rt"], (combined + 13)//2)),
        activation=timing, measured=timing_all, actual_suffix=suffix,
        state_bits=len(e.reg), body_binding=sha256(_json(binding)).hexdigest(),
        service=leads, external=after,
    )
