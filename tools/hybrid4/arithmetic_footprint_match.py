"""Correspond signed arithmetic signals to the opened, voxel-derived circuit.

Only the public input/Q correspondence crosses the two graph namespaces.
Samples can refute a match, but every credited equality is proved. Equating
two node values also does not imply that one feeds the other. For each
original load we independently perturb the receiving pin and all candidate
copies of its driver at the physical boundary, then prove that cofactor.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from random import Random
from types import SimpleNamespace

from rededa.pnr import near_rom
from rededa.verify import redproof
from tools.weave3_micro.meter import digest, require

from . import arithmetic_boundary_topology as topo, lab_io as io
from .arithmetic_boundary_proof import _Reference, _graph, _ports, _signed


@dataclass
class Circuit:
    ports: dict
    nodes: dict
    aliases: list
    positions: list
    outputs: tuple
    next: dict
    live: frozenset
    binding: dict


def _fingerprint(raw):
    return redproof._digest([raw[k] for k in ("inputs", "outputs", "state", "next", "clock", "nodes")])


def _reduce(raw, ref, g, binding):
    """Contract only identity and inversion. An OR is never silently merged."""
    nodes = raw["nodes"]
    count = len(nodes)
    require(set(raw["inputs"]) == ref.inputs.keys() and set(raw["state"]) == ref.state.keys()
            and set(raw["outputs"]) == ref.outputs.keys() and set(raw["next"]) == ref.state.keys(),
            "open voxel graph does not have the independent reference interface")
    links = {}
    for group in ("inputs", "state"):
        labels = getattr(ref, group)
        for key, number in raw[group].items():
            require(number not in links and nodes[number][0] == ("IN" if group == "inputs" else "STATE"),
                    "aliased open interface or wrong physical source")
            links[number] = labels[key]
    active = bytearray(count + 1)
    for v in (*raw["next"].values(), *raw["outputs"].values()):
        active[abs(v)] = 1
    for i in range(count, 0, -1):
        if active[i]:
            for p in nodes[i][1]:
                require(0 < abs(p) < i, "voxel graph is not in signed extraction order")
                active[abs(p)] = 1
    free = (*g.inputs, *g.state, *sorted(g.unknown))
    ports = {f"v{i}": v for i, v in enumerate(free)}
    reduced = _ports(free)
    aliases = [0] * (count + 1)
    positions = [None] * (count + 1)
    assigned = max(*g.nodes, *free)
    for i in range(1, count + 1):
        if not active[i]:
            continue
        positions[i] = tuple(raw["positions"][i])
        op, args = nodes[i]
        args = tuple(_signed(p, aliases) for p in args)
        if op in ("IN", "STATE"):
            require(i in links and not args, "unmapped physical input or Q")
            aliases[i] = links[i]
        elif op in ("TRUE", "FALSE"):
            require(not args, "driven constant")
            aliases[i] = 1 if op == "TRUE" else -1
        elif op in ("BUF", "NOT"):
            require(len(args) == 1 and args[0], "ambiguous unary chain")
            aliases[i] = args[0] if op == "BUF" else -args[0]
        else:
            require(op in ("OR", "AND", "XOR", "MUX") and args and 0 not in args,
                    f"unaccounted physical operation {op!r}")
            assigned += 1
            aliases[i] = assigned
            reduced[assigned] = op, args
    visible = frozenset(abs(v) for v in aliases if v)
    require(set(g.unknown).isdisjoint(visible), "an arbitrary X/Z source was physically invented")
    binding.update(raw_nodes=count, live_positions=sum(active), collapsed_values=len(visible),
                   alias_sha256=io.sha(aliases), reduced_sha256=io.sha(reduced))
    return Circuit(ports, reduced, aliases, positions,
                   tuple(_signed(raw["outputs"][k], aliases) for k in ref.outputs),
                   {ref.state[k]: _signed(raw["next"][k], aliases) for k in ref.state},
                   visible, binding)


def open_board(project, ref, g, pins):
    """Verify both the factory graph and the unrestricted ROM miter fingerprint."""
    project = Path(project)
    sign = io.read(project / "signoff.json")
    proof = io.read(project / "firmware/socket/redproof.json")
    saved = io.read(project / "physical.json")
    stamp = digest(project / "physical.json")
    require(sign["bindings"]["physical.json"] == stamp and sign["lvs"] == "PASS"
            and sign["program_rom"]["socket"]["miter"] == proof["miter_sha256"]
            and proof["status"] == "PROVED", "unbound physical or open-instruction graph")
    for key in ("nodes", "positions"):
        saved[key] = {int(k): v for k, v in saved[key].items()}
    closed = _fingerprint(saved)
    require(closed == sign["physical_graph_sha256"], "incorrect closed physical graph")
    needed = [tuple(p) for p in (*pins["rails"], *pins["address_probes"])]
    wanted = set(needed)
    ids = {}
    for n, point in saved["positions"].items():
        p = tuple(point)
        if p in wanted:
            require(p not in ids, "ambiguous ROM electrode in the proof graph")
            ids[p] = n
    require(len(ids) == len(wanted) == len(needed), "missing ROM electrode")
    spec = dict(address=pins["address_q"], data=pins["data_signals"],
                probe_signals=pins["address_signals"])
    opened = near_rom._cut(SimpleNamespace(graph=saved, ids=ids), pins, spec)
    live = _fingerprint(opened)
    require(live == proof["physical_graph_sha256"], "unrestricted physical miter differs")
    return _reduce(opened, ref, g, dict(closed=closed, opened=live, file=stamp,
                                      interface_contacts=needed, miter=proof["miter_sha256"]))


def _evaluate(nodes, sources, mask):
    values = {1: mask, **sources}

    def get(v):
        return values[abs(v)] ^ (mask if v < 0 else 0)

    for node, (op, args) in nodes.items():
        if node in values:
            continue
        first, *rest = map(get, args)
        if op == "MUX":
            second, select = rest
            value = (first & (mask ^ select)) | (second & select)
        else:
            require(op in ("OR", "AND", "XOR"), "unsupported probe primitive")
            value = first
            for b in rest:
                value = value | b if op == "OR" else value & b if op == "AND" else value ^ b
        values[node] = value
    return values


def _targets(g, cut):
    """Keep the two gated arms as independent diagnostic definitions."""
    signals = {"select": cut.select}
    additions = {}
    supply = max(*g.nodes, *g.state, *g.inputs, *g.unknown)
    for i, (x, y, a, b, result) in enumerate(zip(cut.a, cut.b, cut.addition.sum,
                                                  cut.subtraction.sum, cut.roots, strict=True)):
        for key, v in (("a", x), ("b", y), ("add", a), ("sub", b), ("result", result),
                       ("propagate", cut.addition.propagated[i])):
            signals[f"{key}/{i}"] = v
        for key, v, guard in (("add_arm", a, -cut.select), ("sub_arm", b, cut.select)):
            supply += 1
            additions[supply] = "AND", (v, guard)
            signals[f"{key}/{i}"] = supply
    for j, edge in enumerate(cut.external):
        v = topo.external_pin(g, edge)
        signals[f"source/{j}"] = v
        signals[f"sink/{j}"] = edge[2] if edge[1] == "gate" else v
    return signals, additions


def screen(g, physical, signals, additions, *, width=2048, seed=0x440B):
    """Test both phases of *every* live node. Equal samples only nominate proofs."""
    require(width >= 64 and width % 8 == 0, "invalid deterministic discriminator width")
    rng, mask = Random(seed), (1 << width) - 1
    sources = {}
    for ident in physical.ports.values():
        base = rng.getrandbits(width-2)
        sources[ident] = 1 | (base << 2)
    golden = _evaluate({**g.nodes, **additions}, sources, mask)
    measured = _evaluate(physical.nodes, sources, mask)
    witness = defaultdict(list)
    for n in sorted(physical.live):
        witness[measured[n]].append(n)
        witness[measured[n] ^ mask].append(-n)
    tests, proposed, excluded = {}, {}, {}
    for v in sorted(set(signals.values())):
        fingerprint = golden[abs(v)] ^ (mask if v < 0 else 0)
        tests[v] = fingerprint.to_bytes(width // 8, "little").hex()
        candidates = tuple(witness.get(fingerprint, ()))
        if candidates:
            proposed[v] = candidates
        else:
            # Each physical polarity differs on at least one valid assignment.
            # Retain its first disagreement distribution, including constants.
            bad = Counter()
            for sample, nodes in witness.items():
                delta = fingerprint ^ sample
                bad[(delta & -delta).bit_length()-1] += len(nodes)
            require(sum(bad.values()) == 2 * len(physical.live) and min(bad) >= 0,
                    "gap in the non-match certificate")
            excluded[v] = dict(sorted(bad.items()))
    stipulation = dict(width=width, seed=seed, variables=len(sources), samples_sha256=io.sha(tests),
                       polarities=2 * len(physical.live), assignments_sha256=io.sha(sources),
                       proposals=sum(map(len, proposed.values())), exclusions=excluded)
    return proposed, stipulation


def _gold(nodes, ports, high):
    a = _Reference(ports, high)
    for n, (op, args) in nodes.items():
        a.gates.append((n, op, tuple(a.bit(x) for x in args)))
    return a


def _prove(golden, physical, folder, *, replay, timeout_ms):
    """Keep every collision witness, then reprove all remaining candidates."""
    pending = dict(golden.outputs)
    invalid, reports = set(), []
    require(pending.keys() == physical["outputs"].keys(), "probe correspondence changed")
    while pending:
        path = Path(folder) / f"round-{len(reports):03d}"
        actual = dict(physical, outputs={k: physical["outputs"][k] for k in pending})
        from dataclasses import replace
        ref = replace(golden, outputs=pending.copy())
        settings = dict(top="physical_arithmetic_correspondence", timeout_ms=timeout_ms)
        if not replay:
            saved = redproof.prove(ref, actual, path, lemmas=True, **settings)
            require(saved["status"] in ("PROVED", "COUNTEREXAMPLE"),
                    f"inconclusive correspondence proof: {saved.get('reason')}")
        report = redproof.replay(ref, actual, path, **settings)
        require(report["checked_bits"] == len(pending) and not report["undef_sources"]
                and report["symbolic_variables"] == len(ref.inputs), "incomplete correspondence proof")
        bad = [m["name"] for m in report.get("counterexample", {}).get("mismatches", ())]
        require((not bad and report["status"] == "PROVED")
                or (bool(bad) and report["status"] == "COUNTEREXAMPLE" and set(bad) <= pending.keys()),
                "mislabelled equality witness")
        reports.append(dict(status=report["status"], endpoints=len(pending),
                            miter=report["miter_sha256"], report=digest(path / "redproof.json"),
                            trace=digest(path / "redproof.trace"), refuted=bad))
        if not bad:
            break
        for k in bad:
            invalid.add(k)
            del pending[k]
    return set(pending), invalid, reports


def correspondence(g, physical, cut, folder, *, replay=False, timeout_ms=240_000):
    signals, additions = _targets(g, cut)
    proposed, screening = screen(g, physical, signals, additions)
    definitions = {**g.nodes, **additions}
    base = _gold(definitions, physical.ports, max(*physical.nodes, *definitions, *physical.ports.values()))
    offers, endpoints = {}, {}
    for v, matches in proposed.items():
        for p in matches:
            key = f"match{len(offers)}"
            offers[key] = v, p
            base.outputs[key] = base.bit(v)
            endpoints[key] = p
    proof = _graph(physical.ports, endpoints, physical.nodes)
    kept, false, reports = _prove(base.result(), proof, Path(folder)/"levels", replay=replay,
                                  timeout_ms=timeout_ms)
    accepted = defaultdict(list)
    for key, (v, p) in offers.items():
        if key in kept:
            accepted[v].append(p)
    require(len(kept) + len(false) == len(offers), "unclassified level match")
    named = {key: tuple(accepted[v]) for key, v in signals.items()}
    return named, dict(requests=signals, accepted=named, screening=screening,
                       offers=offers, proofs=reports, rejected=len(false))


def _cofactor(nodes, switches, targets, changed, fresh):
    """Copy only the affected subgraph between a driver class and observed sinks."""
    pending = list(map(abs, targets))
    cone = set()
    while pending:
        n = pending.pop()
        if n in cone or n in switches:
            continue
        cone.add(n)
        pending.extend(abs(v) for v in nodes[n][1])
    table = dict(switches)
    for n in sorted(cone):
        op, args = nodes[n]
        if not any(abs(v) in table for v in args):
            continue
        fresh += 1
        changed[fresh] = op, tuple(_signed(v, table) if abs(v) in table else v for v in args)
        table[n] = fresh
    return {v: _signed(v, table) for v in targets if abs(v) in table}, fresh


def loads(g, physical, cut, matched, folder, *, replay=False, timeout_ms=240_000):
    """One independent perturbation for every individual receiving incidence."""
    start = max(*g.nodes, *physical.nodes, *physical.ports.values())
    ports = {**physical.ports, **{f"test{i}": start+i+1 for i in range(len(cut.external))}}
    fresh = start + len(cut.external)
    oracle = _gold(g.nodes, ports, fresh)
    changed = {**physical.nodes, **_ports(ports.values())}
    out, rows = {}, []
    for i, edge in enumerate(cut.external):
        s = matched[f"source/{i}"]
        sinks = matched[f"sink/{i}"]
        atom = ports[f"test{i}"]
        _, role, target, slot = edge
        if role == "gate":
            op, args = g.nodes[target]
            expected = oracle.append(op, (atom if j == slot else oracle.bit(v)
                                          for j, v in enumerate(args)))
        else:
            actual = physical.next[target] if role == "D" else physical.outputs[target]
            sinks = (actual,) if actual in sinks else ()
            expected = atom
        substitutions = {abs(n): atom if n > 0 else -atom for n in s}
        # A terminal can directly read a wire. A claimed gate must be a
        # separate receiving operation, not the very same collapsed literal.
        distinct = tuple(t for t in sinks if role != "gate" or abs(t) not in substitutions)
        reached, fresh = _cofactor(physical.nodes, substitutions, distinct, changed, fresh)
        checks = {}
        for terminal, v in reached.items():
            k = f"load{i}_{len(checks)}"
            oracle.outputs[k] = expected
            out[k] = v
            checks[k] = terminal
        rows.append(dict(incidence=edge, sources=s, sinks=sinks, distinct=distinct, checks=checks))
    mapped = _graph(ports, out, changed)
    accepted, _, reports = _prove(oracle.result(), mapped, Path(folder)/"incidences", replay=replay,
                                 timeout_ms=timeout_ms)
    for row in rows:
        row["matched"] = [v for key, v in row["checks"].items() if key in accepted]
        row["status"] = ("PROVED" if row["matched"] else
                         "NO_STANDALONE_SOURCE" if not row["sources"] else
                         "NO_STANDALONE_SINK" if not row["sinks"] else
                         "COLLAPSED_TO_SAME_SIGNAL" if not row["distinct"] else
                         "NO_DRIVER_PATH" if not row["checks"] else "FUSED_OR_SHARED_INCIDENCE")
    groups = defaultdict(list)
    for i, r in enumerate(rows):
        if r["matched"]:
            groups[(tuple(r["sources"]), tuple(r["matched"]))].append(i)
    return dict(total=len(rows), observations=rows, proofs=reports,
                counts=dict(Counter(r["status"] for r in rows)),
                distinct_cofactors=len(groups), shared_cofactors=[v for v in groups.values() if len(v) > 1],
                scope="Pointwise cofactor of all equivalent source copies. No one-to-one fanout claim.")
