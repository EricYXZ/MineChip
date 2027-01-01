"""Falsify actual macro-interface miswirings under unrestricted boundary conditions."""

from __future__ import annotations

from tools.weave3_micro.meter import require

from . import lab_io as io, storage_boundary_proof as proof


def _instance(units, wires, builder, *, physical):
    leads = {}
    for unit in units:
        obj = unit.physical if physical else unit.oracle
        ids = {1: 1, **{n: wires[key] for key, n in obj.sources.items()}}
        for k, (op, args) in obj.nodes.items():
            ids[k] = builder.add(op, *(proof.signed(x, ids) for x in args))
        for key, local in obj.outputs.items():
            require(key not in leads, "duplicate negative control electrode")
            leads[key] = proof.signed(local, ids)
    return leads


def _select(array, mode):
    """A byte fault changes both nibbles at the one shared, actually existing WE."""
    units = array.members["B"]
    if mode == "byte":
        require(array.shape.groups >= 2, "byte fault needs independent strobes")
        return [u for u in units if ("enable", 0) in u.physical.sources]
    require(mode in ("hole", "masked"), "unknown memory fault")
    return [units[0]]


def _trial(array, mode):
    units = _select(array, mode)
    points = set().union(*(u.physical.sources.keys() for u in units))
    if mode == "byte":
        require(len(units) * 4 == array.shape.width // array.shape.groups
                and all(("enable", 1) not in u.physical.sources for u in units),
                "incomplete mask bus perturbation")
        points.add(("enable", 1))
    order = sorted(points)
    wires = dict(zip(order, range(2, 2 + len(order)), strict=True))
    free = {f"x{i}": wires[k] for i, k in enumerate(order)}
    highest = max(free.values())
    oracle = proof.Builder(highest)
    physical = proof.Builder(highest, proof.ports(free))
    bad = wires.copy()
    if mode == "hole":
        require(0 not in array.shape.codes and 1 in array.shape.codes,
                "no missing physical word zero")
        ra = [wires["ra", i] for i in range(array.shape.address_bits)]
        bad["ra", 0] = physical.add("OR", ra[0], -physical.reduce("OR", ra))
    elif mode == "byte":
        bad["enable", 0] = wires["enable", 1]
    else:
        bad["data", 0] = physical.add("XOR", wires["data", 0], -wires["enable", 0])
    source = _instance(units, wires, oracle, physical=False)
    assembled = _instance(units, bad, physical, physical=True)
    require(source.keys() == assembled.keys(), "wrong fault circuit")
    keep = {"byte": {"next"}, "hole": {"before"}, "masked": {"before", "after", "next"}}[mode]
    keys = [key for key in sorted(source) if key[0] in keep]

    def comparison(show):
        reference = {proof._tag(0, k): source[k] for k in keys}
        changed = {proof._tag(0, k): assembled[k] for k in keys}
        if show:
            reference["inhibited_data"] = wires["data", 0]
            changed["inhibited_data"] = bad["data", 0]
        return (proof.as_reference(free, reference, oracle.nodes),
                proof.circuit(free, changed, physical.nodes))

    return comparison, order, [u.index for u in units]


def prove(array, mode, folder, *, replay, timeout_ms):
    compare, names, units = _trial(array, mode)
    reports = {}
    if mode == "masked":
        reports["omitted"] = proof.check(folder / "omitted", *compare(False),
                                         replay=replay, timeout_ms=timeout_ms)
    dest = folder / "visible"
    row = reports["visible"] = proof.check(
        dest, *compare(mode == "masked"), replay=replay, timeout_ms=timeout_ms,
        expect="COUNTEREXAMPLE",
    )
    example = io.read(dest / "counterexample.json")
    bits = {k: example["inputs"][f"x{i}"] for i, k in enumerate(names)}
    require(row["mismatches"], "invalid matched negative trial")
    if mode == "byte":
        require(bits["enable", 0] != bits["enable", 1] and bits["pulse",]
                and all(k.startswith("p0_next_") for k in row["mismatches"]),
                "misconnected byte did not corrupt a physical D")
    elif mode == "hole":
        require(not any(bits["ra", i] for i in range(array.shape.address_bits))
                and all(not x["rtl"] and x["physical"] for x in example["mismatches"]),
                "missing-address perturbation failed to expose a nonzero donor")
    else:
        require(not bits["enable", 0] and row["mismatches"] == ["inhibited_data"],
                "failure did not isolate the masked input")
    return io.freeze(folder / "fault.json", dict(
        status="REJECT", injected=mode, scope="unrestricted inputs of the certified physical slices",
        units=units, assignments=list(bits.items()), reports=reports,
    ), replay)


def conflict(g, report, folder, *, replay, timeout_ms):
    """Try to falsify a tempting unsafe reduction without imposing a legal-program trace."""
    from . import domain_search_graph as dg

    stores = tuple(s for s in dg.storage(g) if s.depth > 1)
    cases = []
    for shape in report["by_contract"]:
        for failure in shape["rejected"]:
            for index in failure["indices"]:
                store = stores[index]
                if len(store.ports) > 1:
                    for second in store.ports[1:]:
                        cases.append(("concurrent", index, store.ports[0], second))
                bit = failure["witness"].get("bit")
                if bit is not None and "read_roots" in failure["witness"]:
                    for select, _, previous in g.select(store.data[bit]):
                        for port in store.ports:
                            if previous == port.roots[bit]:
                                cases.append(("hold", index, bit, (select,)))
                            for mask, _, held in g.select(previous):
                                if held == port.roots[bit]:
                                    cases.append(("hold", index, bit, (select, mask)))
    sources = {f"u{i}": p for i, p in enumerate((*g.inputs, *g.state, *sorted(g.unknown)))}
    limit = max(*sources.values(), *g.nodes, 1)
    attempts = []
    for mode, index, a, b in cases:
        builder = proof.Builder(limit, g.nodes.copy())
        if mode == "concurrent":
            active = builder.add("AND", *(builder.reduce("OR", p.controls) for p in (a, b)))
            wants, wired = [
                {f"read{k}": builder.add("AND", active, p) for k, p in enumerate(port.roots)}
                for port in (a, b)
            ]
        else:
            guard = builder.reduce("OR", b)
            bits = [row[a] for row in stores[index].rows]
            wants = {f"d{k}": g.next[q] for k, q in enumerate(bits)}
            wired = {f"d{k}": builder.add("MUX", q, g.next[q], guard) for k, q in enumerate(bits)}
        reference = proof.as_reference(sources, wants, builder.nodes)
        actual = proof.circuit(sources, wired, {**proof.ports(sources), **builder.nodes})
        record = proof.check(folder / f"test-{len(attempts):02d}", reference, actual,
                             replay=replay, timeout_ms=timeout_ms, expect=None)
        attempts.append(dict(mode=mode, store=index, trial=record))
        if record["status"] == "COUNTEREXAMPLE":
            return dict(reason="incompatible physical interface", checks=attempts)
    return dict(reason="no unique proven pin assignment", structural=report["by_contract"],
                checks=attempts)
