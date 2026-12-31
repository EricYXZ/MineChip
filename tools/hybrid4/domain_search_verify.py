"""Check anonymous cuts against the original reference and physical path evidence.

The frozen launch program and path names are used only for post-selection
diagnostics. Neither controls nor activity samples participate in discovery.
"""

from __future__ import annotations

from collections import Counter
import gzip
import hashlib
from pathlib import Path
from random import Random

from rededa import formal, patterns
from tools.weave3_micro.meter import digest, require

from . import domain_search_graph as graph
from . import lab_io as io


def _value(v, levels, mask):
    return levels[abs(v)] ^ (mask if v < 0 else 0)


def evaluate(g, inputs, mask):
    values = {1: mask, **inputs}
    for p, (op, args) in g.nodes.items():
        a, b = (_value(x, values, mask) for x in args[:2])
        if op == "AND":
            values[p] = a & b
        elif op == "OR":
            values[p] = a | b
        elif op == "XOR":
            values[p] = a ^ b
        else:
            require(op == "MUX", "unregistered function in anonymous graph")
            select = _value(args[2], values, mask)
            values[p] = (b & select) | (a & (mask ^ select))
    return values


def validate(g, ref, *, trials=64, seed=9341):
    """Independent Boolean execution including all D bits and distinct X occurrences."""
    rng = Random(seed)
    require(type(trials) is int and trials > 0, "invalid reference sample count")
    witnesses = []
    for _ in range(trials):
        source = {p: rng.getrandbits(1) for p in (*g.inputs, *g.state, *sorted(g.unknown))}
        other = evaluate(g, source, 1)
        values = {k: bool(v) for k, v in source.items() if k not in g.unknown}
        unknown = iter(sorted(g.unknown))

        def fetch(v):
            if v in ("x", "z"):
                return bool(source[next(unknown)])
            return bool(int(v)) if isinstance(v, str) else values[v]

        for p, op, args in ref.gates:
            values[p] = formal._gold_gate(patterns.Bool, op, [fetch(q) for q in args])
            if p in g.nodes:
                require(values[p] == other[p], "changed internal signed reference equation")
        actual = [fetch(ref.next_state[name]) for name in ref.state]
        actual.extend(fetch(q) for q in ref.outputs.values())
        normalized = [_value(q, other, 1) for q in (*g.next.values(), *g.outputs)]
        require(
            actual == normalized and next(unknown, None) is None,
            "normalization changed D or output",
        )
        witnesses.append("".join(str(v) for v in normalized))
    return dict(
        trials=trials,
        seed=seed,
        goals=len(g.outputs) + len(g.state),
        free_q=len(g.state),
        free_unknowns=len(g.unknown),
        witness_sha256=io.sha(witnesses),
    )


def _packed(words, i):
    return int("".join(row[i] for row in reversed(words)), 2)


def _toggled(data, mask):
    return ((data ^ (data >> 1)) & mask).bit_count()


def _changes(words, levels, mask):
    edits = 0
    for w in words:
        dirty = 0
        for v in w:
            value = levels[abs(v)]
            dirty |= value ^ (value >> 1)
        edits += (dirty & mask).bit_count()
    return edits


def activity(project, g, ref, atoms, entries, *, take=None):
    """Exercise the frozen input and Q order. This is not Java timing."""
    project = Path(project)
    if not (project / "osc.json").is_file():
        return dict(scope="no-autonomous-exposure")
    spec = io.read(project / "osc.json")
    prefix = spec
    if take:
        from . import domain_search_modes as modes

        spec = modes.read_take(take)
        require(
            spec["inputs"] == prefix["inputs"] and spec.get("resetQ") == prefix.get("resetQ"),
            "different physical workload or reset",
        )
    net = io.read(project / "netlist.json")
    labels = [item["name"] for item in spec.get("registers", ())]
    if not labels:
        labels = list(io.read(project / "report.json")["clock_paths"])
    if take:
        base = [item["name"] for item in prefix.get("registers", ())] or list(ref.state)
        order = {name: i for i, name in enumerate(labels)}
        require(
            len(spec["expected"]) >= len(prefix["expected"])
            and all(
                row["out"] == source["out"]
                and "".join(row["q"][order[key]] for key in base) == source["q"]
                for row, source in zip(spec["expected"], prefix["expected"])
            ),
            "frozen aperture and measured trace do not share the boot prefix",
        )
    drive = [name for name in net["inputs"] if name != ref.clock]
    outputs = list(net["outputs"])
    require(
        len(labels) == len(g.state)
        and set(labels) == set(ref.state)
        and len(drive) == len(g.inputs)
        and set(drive) == set(ref.inputs)
        and len(outputs) == len(g.outputs)
        and set(outputs) == set(ref.outputs),
        "clock program and formal graph disagree on the interface",
    )
    first = spec.get("resetQ", "".join(str(ref.initial_state.get(name, 0)) for name in labels))
    qs = [first, *[r["q"] for r in spec["expected"]]]
    lamps = [r["out"] for r in spec["expected"]]
    edges = len(lamps)
    mask = (1 << edges) - 1
    all_bits = (mask << 1) | 1
    source = {ref.state[name]: _packed(qs, i) for i, name in enumerate(labels)}
    source.update(
        {
            ref.inputs[name]: all_bits * int(v)
            for name, v in zip(drive, spec["inputs"][:-1], strict=True)
        }
    )
    order = tuple(ref.outputs)
    checks = []
    for undefined in (0, all_bits):
        levels = evaluate(g, {**source, **dict.fromkeys(g.unknown, undefined)}, all_bits)
        for q, d in g.next.items():
            require(
                _value(d, levels, all_bits) & mask == levels[q] >> 1,
                "frozen trace disagrees with anonymous next state",
            )
        for name, v in zip(order, g.outputs, strict=True):
            require(
                _value(v, levels, all_bits) >> 1 == _packed(lamps, outputs.index(name)),
                "frozen trace disagrees with anonymous response",
            )
        checks.append(levels)
    active = checks[0]
    notes = []
    for i, entry in enumerate(entries):
        a = atoms[i]
        rows = dict(
            anchor=i,
            kind=a.kind,
            logical_input_changes=_changes(a.inputs, active, mask),
            logical_output_changes=_changes(a.outputs, active, mask),
            q_nibble_changes=_changes(a.storage, active, mask),
            q_bit_changes=sum(_toggled(active[q], mask) for w in a.storage for q in w),
        )
        if a.storage:
            granted = []
            for qualifiers in entry["write_qualifiers"]:
                enabled = mask
                for v in qualifiers:
                    enabled &= _value(v, active, all_bits)
                granted.append(enabled.bit_count())
            rows.update(
                row_write_events=sum(granted),
                written_rows=sum(v > 0 for v in granted),
                row_activation_histogram=dict(sorted(Counter(granted).items())),
            )
        if a.kind == "array":
            views = []
            for port in entry["read_ports"]:
                decoded = port["decode"]
                if not decoded:
                    continue
                hist = Counter(
                    sum(((active[v] >> j) & 1) << k for k, v in enumerate(decoded["address"]))
                    for j in range(edges)
                )
                views.append(
                    dict(
                        visited=len(hist),
                        uncovered_accesses=sum(
                            n for code, n in hist.items() if code not in decoded["codes"]
                        ),
                    )
                )
            rows["reads"] = views
        physical_data = {abs(v) for w in (*a.inputs, *a.outputs) for v in w}
        rows["x_sensitive_data_bits"] = sum(checks[0][p] != checks[1][p] for p in physical_data)
        notes.append(rows)
    return dict(
        scope="post-selection-raw-Q-check" if take else "post-selection-frozen-oracle-only",
        edges=edges,
        program_sha256=digest((take or project) / "osc.json"),
        netlist_sha256=digest(project / "netlist.json"),
        trace_sha256=digest(take / "run-trace.csv") if take else None,
        checked_endpoints=(len(g.state) + len(g.outputs)) * edges,
        undefined_polarities_checked=2,
        observed=notes,
    )


def physical(project, path, g, ref, atoms, entries):
    """Name-blind after the I/O lookup. Do not infer route ownership from labels."""
    if path is None:
        return None
    project, path = Path(project), Path(path)
    data = io.read(path)
    with gzip.open(project / "layout.json.gz", "rb") as stream:
        layout_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    require(
        data["format"] == "minechip/clock-path-study-1"
        and data["sha256"]["report.json"] == digest(project / "report.json")
        and data["sha256"]["layout.json"] == layout_sha256,
        "path report is from a different physical chip",
    )
    cases = [("feedback", p) for p in data["feedback"]["independent_examples"]]
    cases.extend(
        (s["scenario"], s["residual_feedback"])
        for s in data["sensitivities"]
        if "residual_feedback" in s
    )
    witnesses = []
    for scenario, route in cases:
        if route["source"] not in ref.state or route["sink"] not in ref.state:
            continue
        src, dest = ref.state[route["source"]], ref.state[route["sink"]]
        reach = {src}
        for p, (_, args) in g.nodes.items():
            if any(abs(x) in reach for x in args):
                reach.add(p)
        cone = set()
        pending = [abs(g.next[dest])]
        while pending:
            p = pending.pop()
            if p in cone:
                continue
            cone.add(p)
            pending.extend(abs(v) for v in g.nodes.get(p, (None, ()))[1])
        line = cone & reach
        anchors = []
        for i in range(len(entries)):
            a = atoms[i]
            roles = dict(
                controls=sum(abs(v) in line for v in a.controls),
                internal=len(a.gates & line),
                ingress=sum(abs(v) in line for word in a.inputs for v in word),
                egress=sum(abs(v) in line for word in a.outputs for v in word),
            )
            if any(roles.values()) and (roles["internal"] or any(dest in w for w in a.storage)):
                anchors.append(dict(anchor=i, **roles))
        straight = []
        for leg in route["groups"]:
            start, end = leg["first"], leg["last"]
            displacement = [abs(a - b) for a, b in zip(start, end, strict=True)]
            if (
                leg["role"] in ("x", "z")
                and not displacement[1]
                and sum(bool(v) for v in displacement) == 1
            ):
                straight.append(dict(start=start, end=end, length=max(displacement), rt=leg["rt"]))
        witnesses.append(
            dict(
                scenario=scenario,
                source=src,
                q_destination=dest,
                path_rt=route["rt"],
                role_rt=route["role_rt"],
                horizontal_legs=sorted(straight, key=lambda x: -x["length"])[:8],
                intersects_reference=src in line,
                reference_path_nodes=len(line),
                crossed_anchors=anchors,
            )
        )
    return dict(
        scope="post-selection-structural-support-only",
        sha256=digest(path),
        actual=data["actual"],
        budget=data["budget"],
        witnesses=witnesses,
    )


def rename(ref, g):
    """Rerun the search input through an independent injective name permutation."""
    from dataclasses import replace

    rng = Random(1781)
    pool = sorted(
        set(ref.inputs) | set(ref.state) | set(ref.outputs) | ({ref.clock} if ref.clock else set())
    )
    ids = list(range(len(pool)))
    rng.shuffle(ids)
    alias = {k: f"v{n}" for k, n in zip(pool, ids, strict=True)}

    def mapping(table):
        return {alias[k]: v for k, v in table.items()}

    recoded = replace(
        ref,
        inputs=mapping(ref.inputs),
        outputs=mapping(ref.outputs),
        state=mapping(ref.state),
        next_state=mapping(ref.next_state),
        initial_state=mapping(ref.initial_state),
        clock=alias.get(ref.clock),
    )
    size = len(ref.inputs) + len(ref.state) + len(ref.gates)
    numeric = list(range(100, 100 + size))
    rng.shuffle(numeric)
    check = graph.anonymous(graph.renumber(graph.renumber(recoded, numeric)))
    require(check == g, "anonymous reference depends on signal spellings or raw net IDs")
    return dict(
        renamed=len(pool),
        permuted_ids=size,
        scope="in-memory-interface-not-an-RTL-recompile",
        graph_sha256=check.digest(),
    )
