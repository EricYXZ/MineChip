"""Place proved values on both signed wiring decks and count private voxels.

The boundary is fixed at existing mesh electrodes. A launch read externally
stays in place. A shared segment is credited once iff all consuming cells
are retired. No RAM, clock, instruction array, external terminal, crossover
between decks or unassigned support is assumed available.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from rededa.pnr.checkpoint import _directions
from tools.weave3_micro.meter import require
from . import lab_io as io, mesh_rescue_budget as budget, mux_island as mesh
from . import mux_island_material as materials, mux_island_screen
from . import proof
from .extract import Extracted


def _coord(p, offset):
    return p[0] + offset[0], p[1], p[2] + offset[1]


def _first(deck, source, terminal, moves, directions):
    """A repeater preserves the launch phase. The first rising torch inverts it."""
    for point, kind in materials._path(deck, source, terminal, moves, directions):
        if kind == "rise":
            return point, -1
        if kind.startswith("diode_"):
            return point, 1
    raise ValueError("empty outgoing electrical branch")


def _observations(deck, offset):
    probes, directions = defaultdict(set), _directions()
    for n in deck.net.gates:
        x, z = deck.net.positions[n][:2]
        y = deck.planes[2 * deck.net.rank[n]]
        probes[n].add((_coord((x, y-1, z), offset), 1))
    free = set(deck.net.free)
    for (a, b), moves in deck.edges.items():
        if a in free:
            point, phase = _first(deck, a, b, moves, directions)
            probes[a].add((_coord(point, offset), phase))
    return probes


def _conjunction(nodes, actual, args, inverted):
    """Discharge the physical De Morgan tree, including opposite unary phases."""
    expected = {-v for v in args}
    seen, used = set(), set()
    pending = [actual if inverted else -actual]
    while pending:
        v = pending.pop()
        if v in seen:
            continue
        seen.add(v)
        if v in expected:
            used.add(v)
            continue
        op, parents = nodes[abs(v)]
        if op != "OR" or v < 0:
            return False
        pending.extend(parents)
    return expected == used


def launches(deck, circuit, offset):
    probes = _observations(deck, offset)
    needed = {p for points in probes.values() for p, _ in points}
    positions = defaultdict(list)
    for n, p in enumerate(circuit.positions):
        if p in needed:
            positions[p].append(n)
    data, errors, details = {}, {}, {}
    for n in sorted(probes):
        pairs = sorted(probes[n])
        if any(len(positions[p]) != 1 for p, _ in pairs):
            errors[n] = "absent_or_expanded_electrode"
            continue
        keys = [(positions[p][0], sign) for p, sign in pairs]
        equivalence = {circuit.aliases[q] * sign for q, sign in keys}
        if len(equivalence) != 1 or 0 in equivalence:
            errors[n] = "nonuniform_physical_launch"
            continue
        data[n] = equivalence.pop()
        details[n] = dict(samples=keys, physical=data[n], pose=_pose(deck, n, offset))
    for n, gate in deck.net.gates.items():
        if n not in data:
            continue
        if not all(p in data for p in gate.args):
            errors[n] = "missing_predecessor"
        elif not _conjunction(circuit.nodes, data[n], [data[p] for p in gate.args], gate.inv):
            errors[n] = "different_physical_collector"
    return data, errors, details


def _pose(deck, n, offset):
    x, z = deck.net.positions[n][:2]
    return _coord((x, deck.planes[2*deck.net.rank[n]], z), offset)


def contact_map(data, signals):
    inverse = defaultdict(list)
    for n, v in data.items():
        inverse[v].append(n)
        inverse[-v].append(-n)
    return {key: sorted({q for p in codes for q in inverse[p]}, key=lambda n: (abs(n), n))
            for key, codes in signals.items()}


def _union(signal, labels):
    return {abs(v) for label in labels for v in signal[label]}


def _parents(net, sources, stop):
    reached = set()
    stack = list(sources)
    while stack:
        v = stack.pop()
        if v not in reached and v not in stop:
            reached.add(v)
            if v in net.gates:
                stack.extend(net.gates[v].args)
    return reached


@dataclass(frozen=True)
class Ownership:
    roots: dict
    inputs: frozenset
    exits: frozenset
    cone: frozenset
    protected: frozenset
    private: frozenset
    incomplete: dict
    envelope: frozenset
    obligations: frozenset


def ownership(net, matched, width):
    ingress = ["select", *(f"{side}/{i}" for side in ("a", "b") for i in range(width))]
    inputs = _union(matched, ingress)
    exits = _union(matched, (k for k in matched if k.startswith(("source/", "sink/"))))
    # Stop before logic which must still be available to a comparison. Its
    # observed value is a legal boundary, never a credit for the replacement.
    stops = inputs | exits
    coherent = set(stops)
    for n, gate in net.gates.items():
        if coherent.issuperset(gate.args):
            coherent.add(n)
    roots, incomplete = {}, {}
    for i in range(width):
        candidates = matched[f"result/{i}"]
        same = set(map(abs, candidates))
        # The first launch producing this bit is the cut. A relay or separate
        # inversion of the same signal beyond that point is not a new result.
        first = [n for n in candidates if abs(n) not in net.gates or
                 same.isdisjoint(net.gates[abs(n)].args)]
        roots[i] = tuple(n for n in first if abs(n) in coherent)
        if not first:
            incomplete[i] = "no_result_launch"
        elif len(roots[i]) != len(first):
            incomplete[i] = "outside_declared_boundary"
    donors = {abs(n) for pins in roots.values() for n in pins}
    cone = _parents(net, donors, stops)
    require(cone <= net.gates.keys(), "arithmetic cut included an unidentified source")
    uses = net.uses()
    retained = {n for n in cone - donors if n in net.ports or not cone.issuperset(uses[n])}
    # At a result launch the replacement provides the same level. A second
    # result may therefore feed any retained binary branch without the old fanin.
    protected = _parents(net, retained, (net.rank.keys() - cone) | donors)
    private = cone - protected
    require(all(uses[n] and set(uses[n]) <= private and n not in net.ports
                for n in private - donors), "retained branch needs a retired driver")
    # Much looser comparison. Grant a free replacement for every gate that
    # depends exclusively on these fixed sources, even unrelated functions.
    # A shared origin or an externally routed output is still indispensable.
    envelope = coherent - stops
    obligations = {n for n in envelope if n in net.ports or not envelope.issuperset(uses[n])}
    require(private <= envelope, "fixed-operand relaxation omitted an owned gate")
    return Ownership(roots, frozenset(inputs), frozenset(exits), frozenset(cone),
                     frozenset(protected), frozenset(private), incomplete,
                     frozenset(envelope), frozenset(obligations))


def _latency(deck, ownership, m1):
    """Compare measured-in-layout paths for simultaneous boundary arrivals."""
    directions = _directions()
    arrivals = dict.fromkeys(ownership.inputs | ownership.exits, 0)
    for n, gate in deck.net.gates.items():
        if n not in ownership.cone:
            continue
        candidates = []
        for a in gate.args:
            delay = sum(role == "rise" or role.startswith("diode_") for _, role in
                        materials._path(deck, a, n, deck.edges[a, n], directions))
            candidates.append(arrivals[a] + delay)
        arrivals[n] = max(candidates) + 1 + int(gate.inv)
    slots = []
    for i, old in ownership.roots.items():
        for target in old:
            n = abs(target)
            if n not in ownership.private:
                continue
            slots.append(dict(bit=i, receiver=n, inverted=target < 0, old_rt=arrivals[n],
                              m1_rt=m1["lane_rt"][i], allowance_rt=arrivals[n]-m1["lane_rt"][i]))
    return dict(receivers=slots, minimum_allowance_rt=min((r["allowance_rt"] for r in slots), default=None),
                scope="Simultaneous launch at fixed inputs and protected branches. No adapter delay "
                      "or phase correction. This is not the chip's feedback slack.")


def cost_cell(trial):
    """Exclude flags, old lock state, the test interface and every untraced bed."""
    board = proof.load_board(trial / "proofs/B")
    e = Extracted(board)
    sinks = [eq[1][0] for eq in e.locks.values()][:e.width]
    touched, stack = set(), list(sinks)
    while stack:
        n = stack.pop()
        if n not in touched:
            touched.add(n)
            stack.extend(e.eq[n][1])
    require(touched.isdisjoint(e.locks) and e.inputs[-1] not in touched,
            "the CPU boundary passed through the fixture lock")
    variable = set(e.inputs[:-2])  # carry-in is tied low, capture is decoupled
    arrivals = dict.fromkeys(variable, 0)
    for n in e.order:
        if n not in touched or n in variable:
            continue
        _, parents, _, delay = e.eq[n]
        terms = [arrivals[p] for p in parents if p in arrivals]
        if terms:
            arrivals[n] = max(terms) + delay
    lanes = [arrivals[p] for p in sinks]
    active = {n for n in touched - set(e.inputs) if n in arrivals}
    return dict(contacts_sha256=e.digest, width=e.width, full_fixture_blocks=len(board.blocks),
                variable_cone_blocks=len(active), cone_sha256=io.sha(sorted(active)), lane_rt=lanes,
                included=dict(Counter(e.eq[n][0] for n in sorted(active))),
                scope="Fixed, unresynthesized M1 data cone only. Grant free ingress, tied constants, "
                      "beds not in the electrical cone, outputs and all wiring beyond the interface.")


def physical_decks(project):
    layout = project / "layout.json"
    book = io.read(project / "route.json")
    placements = io.read(project / "report.json")["core"]
    offset = tuple(placements.get("chunk_fit", {}).get("offset", (0, 0)))
    electrodes = mux_island_screen._electrodes(layout)
    decks = {label: mesh.extract(table, list(budget.rows(layout, key)), electrodes=electrodes,
                                 offset=offset) for label, table, key in (
                                     ("compute", book, "stages"),
                                     ("ingress", book["ingress"], "ingress_stages"))}
    return decks, offset, electrodes


def _binding(deck, circuit, matches, offset, m1):
    values, errors, details = launches(deck, circuit, offset)
    pins = contact_map(values, matches)
    ownership_map = ownership(deck.net, pins, m1["width"])
    removed = set(ownership_map.private)
    envelope = set(ownership_map.envelope)
    footprint = envelope | {q for n in envelope for q in deck.net.gates[n].args}
    uncertain = sorted(footprint & errors.keys())
    if uncertain:
        envelope.clear()
    roots = {abs(v) for group in ownership_map.roots.values() for v in group}
    connected = removed | {q for n in removed for q in deck.net.gates[n].args}
    uncertified = sorted(connected & errors.keys())
    if uncertified:
        removed.clear()
    reserved = roots & removed
    record = dict(gates=len(deck.net.gates), inputs=len(deck.net.free), observed=len(values),
                  mismatches=errors, contact_map=pins,
                  launches={n: details[n] for n in sorted(_union(pins, pins))},
                  roots=ownership_map.roots, cone=sorted(ownership_map.cone),
                  protected=sorted(ownership_map.protected), private=sorted(removed),
                  incomplete=ownership_map.incomplete, blocked_collectors=uncertified,
                  relaxed=dict(eligible=sorted(envelope), blocked=uncertain,
                               fixed_outputs=sorted(ownership_map.obligations & envelope)),
                  clocks=_latency(deck, ownership_map, m1), preserved_launches=sorted(reserved))
    return record, materials.catalogue(deck, removed | envelope)


def price(project, physical, matches, cell_cost, pins, geometry_count):
    """Reconcile the multi-owner material ledger with the unchanged signed raster."""
    from rededa.pnr.hex_program import contacts

    decks, offset, electrodes = physical_decks(project)
    excluded = {tuple(p) for _, _, p in contacts(pins)}
    for row in electrodes:
        for key in ("feedback", "q", "d", "branch", "master", "slave", "gate", "lock"):
            if isinstance(row.get(key), list) and len(row[key]) == 3:
                excluded.add(tuple(row[key]))
    layout = project / "layout.json"
    for pad in budget.rows(layout, "pads"):
        excluded.update((tuple(pad["socket"]), tuple(pad["contact"])))
    palette = io.read(project / "process.json")["palette"]
    details, sites = {}, {}
    for key, deck in decks.items():
        report, table = _binding(deck, physical, matches, offset, cell_cost)
        # Shield actual storage, pins and ROM electrodes even if they occupy
        # a jointly supported launch or passive bed in this mesh.
        shield = [p for p in table if _coord(p, offset) in excluded]
        for p in shield:
            table[p].add(-1, table[p].role)
        report["reserved_contacts"] = sorted(shield)
        details[key], sites[key] = report, table
    total, accounts = materials.bind(sites, budget.rows(layout), offset, palette)
    require(total == geometry_count, "unbound implementation material")
    for key, report in details.items():
        account = accounts[key]
        result = account.exclusive(report["private"], report["preserved_launches"])
        relaxed = report["relaxed"]
        if not relaxed["blocked"]:
            quantities = account.exclusive(relaxed["eligible"], relaxed["fixed_outputs"])
            relaxed.update(material=quantities, credit=sum(quantities.values()))
            require(relaxed["credit"] >= sum(result.values()), "invalid fixed-contact upper envelope")
        report.update(exclusive_material=result, charged_once=sum(result.values()),
                      inspected=account.seen, inventory=dict(account.bound),
                      shared_or_reserved=account.seen - sum(result.values()))
    return dict(offset=offset, outside_contacts=len(excluded), boards=details)
