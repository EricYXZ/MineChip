"""Small, deliberately anonymous open memories with conflicting shadow branches."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa.verify import gold
from tools.hybrid4 import domain_search_graph as dg
from tools.hybrid4 import storage_boundary as trial, storage_boundary_cells as cell
from tools.hybrid4 import storage_boundary_proof as proof, storage_boundary_negative as negative
from tools.hybrid4 import storage_boundary_topology as topology


class Logic:
    def __init__(self):
        self.ports, self.state, self.gates, self.writes = {}, {}, [], {}
        self.index = 1

    def new(self, table):
        self.index += 1
        table[f"anon_{self.index}"] = self.index
        return self.index

    def signals(self, n, *, state=False):
        return tuple(self.new(self.state if state else self.ports) for _ in range(n))

    def gate(self, op, *args):
        self.index += 1
        self.gates.append((self.index, op, tuple(args)))
        return self.index

    def mux(self, select, yes, no):
        return self.gate("MUX", no, yes, select)

    def decode(self, pins, code):
        terms = [v if code >> i & 1 else self.gate("NOT", v) for i, v in enumerate(pins)]
        active = terms[0]
        for term in terms[1:]:
            active = self.gate("AND", active, term)
        return active


def _source(shape, *, guarded=True, crossed=False, double=False, escape=False):
    b = Logic()
    n = shape.address_bits
    row_codes = tuple(reversed(shape.codes))
    bits = shape.width
    incoming = b.signals(bits)
    external = b.signals(bits)
    (write, override) = b.signals(2)
    masks = b.signals(shape.groups)
    address = b.signals(n)
    other = b.signals(n)
    if shape.groups > 1:
        wa = tuple(b.mux(override, x, address[n-1-i if crossed else i])
                   for i, x in enumerate(other))
    else:
        wa = other
    words = [b.signals(bits, state=True) for _ in row_codes]

    def read(pins):
        result = ["x"] * bits
        for code, word in zip(row_codes, words, strict=True):
            active = b.decode(pins, code)
            result = [b.mux(active, q, prev) for q, prev in zip(word, result, strict=True)]
        return result

    bus = read(address)
    visible = bus
    unused = set(range(1 << n)) - set(row_codes)
    if guarded and len(unused) == 1:
        disabled = b.decode(address, next(iter(unused)))
        visible = [b.mux(disabled, "0", v) for v in bus]
    if double:
        visible = [*visible, *read(b.signals(n))]
    data = incoming
    if shape.groups > 1:
        data = [b.mux(override, external[j], b.mux(masks[j // (bits // shape.groups)], v, bus[j]))
                for j, v in enumerate(incoming)]
    for code, word in zip(row_codes, words, strict=True):
        active = b.decode(wa, code)
        for j, q in enumerate(word):
            b.writes[q] = b.mux(write, b.mux(active, data[j], q), q)
    if escape:
        visible = [*visible, words[-1][0]]
    raw = gold.Reference(
        inputs=b.ports, outputs={f"z{i}": v for i, v in enumerate(visible)}, state=b.state,
        next_state={k: b.writes[p] for k, p in b.state.items()}, gates=b.gates, clock="sample",
        source_digest="", tool="anonymous gated memory", alias_matches={},
    )
    ref = dg.renumber(raw)
    return raw, ref, dg.anonymous(ref)


def _unit(shape, bits, *, physical=False):
    """A deliberately separate synthetic implementation for the small shell fixtures."""
    keys = [*cell._sources(shape, bits),
            *(("q", r, bit) for r in range(shape.depth) for bit in bits)]
    pins = {key: i+2 for i, key in enumerate(keys)}
    builder = proof.Builder(max(pins.values()))
    out = {}
    ra = [pins["ra", i] for i in range(shape.address_bits)]
    wa = [pins["wa", i] for i in range(shape.address_bits)]
    for j in bits:
        old, new = [], []
        for slot, code in enumerate(shape.codes):
            q = pins["q", slot, j]
            select = builder.match(ra, code)
            active = builder.add("AND", pins["pulse",], builder.match(wa, code),
                                 pins["enable", j // (shape.width // shape.groups)])
            if physical:
                d = builder.add("OR", builder.add("AND", -active, q),
                                builder.add("AND", active, pins["data", j]))
            else:
                d = builder.add("MUX", q, pins["data", j], active)
            out["next", slot, j] = d
            out["inhibit", slot, j] = -active
            out["suppress", slot, j] = -select
            out["arrival", slot, j] = pins["data", j]
            out["contribution", slot, j] = builder.add("AND", select, q)
            old.append(builder.add("AND", select, q))
            new.append(builder.add("AND", select, d))
        out["before", j] = builder.reduce("OR", old)
        out["after", j] = builder.reduce("OR", new)
    return cell.Circuit(pins, builder.nodes, out, tuple(out.values()))


def _array(shape):
    variants = {}
    for side in "AB":
        step = shape.width if side == "A" else 4
        units = []
        for offset in range(0, shape.width, step):
            positions = tuple(range(offset, offset+step))
            ordinal = offset // step
            expected = _unit(shape, positions)
            actual = _unit(shape, positions, physical=True)
            terms = {k: ((v, 1, ordinal), 0) for k, v in actual.sources.items()}
            units.append(cell.Unit(
                ordinal, terms, expected, actual,
                dict(goals=len(actual.observed) + shape.depth * step),
            ))
        variants[side] = tuple(units)
    return cell.Array(shape, variants, {})


def _assembly(shape, **options):
    raw, ref, g = _source(shape, **options)
    found = topology.discover(g, (shape,))
    assert len(found[0]) == 1, found[1]
    trial.permute(raw, (shape,), found)
    return proof.Assembly(ref, g, found[0], (_array(shape),))


def test_write_mask_preserves_independent_override_and_conditional_row_identity(tmp_path):
    shape = topology.Shape(16, 2, (0, 1, 2, 3))
    assembly = _assembly(shape)
    cut, = assembly.cuts
    assert len(cut.state) == len(set(cut.state)) == 64
    assert len({g.mask for g in cut.groups}) == 2
    assert len({g.override for g in cut.groups}) == 1 and cut.groups[0].override
    report = trial.prove(assembly, tmp_path, direct=True, timeout_ms=30_000)
    assert report == trial.prove(assembly, tmp_path, replay=True, direct=True, timeout_ms=30_000)
    assert report["original"] == 80
    for record in report["sides"].values():
        assert record["direct"]["status"] == record["composed"]["status"] == "PROVED"
        assert record["direct"]["free"] == report["source"]["free"] + 1
    _, _, wrong = _source(shape, crossed=True)
    choices, reasons = topology.discover(wrong, (shape,))
    assert not choices
    bad = negative.conflict(wrong, reasons, tmp_path / "conflict", replay=False, timeout_ms=30_000)
    assert bad["checks"][-1]["trial"]["status"] == "COUNTEREXAMPLE"


def test_uncovered_address_is_not_an_assumption_on_gold_x(tmp_path):
    shape = topology.Shape(4, 1, (2, 1, 3))
    for guard in (True, False):
        assembly = _assembly(shape, guarded=guard)
        assert len(assembly.g.unknown) == 4
        result = trial.prove(assembly, tmp_path / str(guard), direct=True, timeout_ms=30_000)
        for record in result["sides"].values():
            expected = "PROVED" if guard else "COUNTEREXAMPLE"
            assert record["composed"]["status"] == record["direct"]["status"] == expected
            if not guard:
                assert any(k.startswith("out") for k in record["composed"]["mismatches"])


def test_missing_read_column_or_two_readers_cannot_be_called_one_port(tmp_path):
    shape = topology.Shape(4, 1, (0, 1, 2, 3))
    _, _, dual = _source(shape, double=True)
    choices, why = topology.discover(dual, (shape,))
    assert not choices and "independent" in why["by_contract"][0]["rejected"][0]["reason"]
    first = negative.conflict(dual, why, tmp_path, replay=False, timeout_ms=30_000)
    assert first["checks"][0]["trial"]["status"] == "COUNTEREXAMPLE"
    assert first == negative.conflict(dual, why, tmp_path, replay=True, timeout_ms=30_000)
    _, _, exposed = _source(shape, escape=True)
    choices, why = topology.discover(exposed, (shape,))
    assert not choices and why["by_contract"][0]["rejected"][0]["witness"]["consumers"]


def test_readout_polarity_or_internal_driver_changed_after_local_certificate():
    c = _assembly(topology.Shape(4, 1, (3, 1, 2)))
    joined = c.assemble("B", physical=True)
    assert c.strip(joined) == c.frame
    bad = deepcopy(joined)
    drive = c.donors[0]["before", 2]
    bad.graph["nodes"][drive] = ("NOT", bad.graph["nodes"][drive][1])
    with pytest.raises(ValueError, match="changed donor"):
        c.strip(bad)
    _, _, own, _ = joined.local[0]
    site = next(iter(own.values()))
    joined.graph["nodes"][site] = ("BUF", (1,))
    with pytest.raises(ValueError, match="physical primitive"):
        c.strip(joined)


@pytest.mark.parametrize("mode", ["byte", "masked", "hole"])
def test_fault_is_falsified_at_the_real_unguarded_interface(tmp_path, mode):
    shape = topology.Shape(4, 1, (3, 1, 2)) if mode == "hole" else topology.Shape(16, 2, (1, 0, 3, 2))
    a = _array(shape)
    actual = negative.prove(a, mode, tmp_path, replay=False, timeout_ms=30_000)
    assert actual == negative.prove(a, mode, tmp_path, replay=True, timeout_ms=30_000)
    assert actual["reports"]["visible"]["status"] == "COUNTEREXAMPLE"
    if mode == "masked":
        assert actual["reports"]["omitted"]["status"] == "PROVED"
        assert actual["reports"]["visible"]["mismatches"] == ["inhibited_data"]


def test_nonzero_hole_is_aligned_by_signed_address_wiring(tmp_path):
    _, ref, g = _source(topology.Shape(4, 1, (0, 1, 2)))
    physical = topology.Shape(4, 1, (2, 3, 1))
    cuts, _ = topology.discover(g, (physical,))
    cut, = cuts
    assert all(v < 0 for v in (*cut.wa, *cut.ra))
    composition = proof.Assembly(ref, g, cuts, (_array(physical),))
    result = trial.prove(composition, tmp_path, direct=True, timeout_ms=30_000)
    assert all(side["direct"]["status"] == "PROVED" for side in result["sides"].values())


def test_duplicate_scope_does_not_allocate_one_bank_twice():
    shape = topology.Shape(4, 1, (0, 1, 2, 3))
    _, _, g = _source(shape)
    choices, trace = topology.discover(g, (shape, shape))
    assert not choices and trace["covers"] == 0


def test_strength_pins_have_unique_bitweights_but_one_common_control():
    shape = topology.Shape(4, 1, (3, 1, 2))
    b = SimpleNamespace(side="B", q={}, electrodes={})
    cells = []
    rows = []
    for r, code in enumerate(shape.codes):
        sample = b.q[r, 0] = (r, 0, 0)
        for k, (tag, role) in enumerate((("write_gate", "write_gate"), ("read_gate", "sense_gate"),
                                         ("data_in", "din"), ("previous_read", "read")), 1):
            p = b.electrodes[0, role, r] = (r, k, 0)
            rows.append((tag, p, len(rows)*4, 4, False))
        cells.append((code, sample, None, None, None, p, ()))
    paths = [dict(lane=0, cells=cells)]
    contacts, locations = cell._electrodes(shape, b, range(4), paths, 0)
    outputs = [(i, 9, 0) for i in range(4)]
    for role in ("before", "after"):
        for p in outputs:
            rows.append((role, p, len(rows)*4, 4, True))
    wire, n = cell._contacts(rows, outputs, range(4), contacts)
    assert len(wire) == (3*4 + 2)*4 and n == len(rows)*4
    assert {locations["arrival", 0, i][1] for i in range(4)} == set(range(4))
    assert {wire["suppress", 0, i] for i in range(4)} == {4}
    b.q[1, 0] = b.q[0, 0]
    with pytest.raises(ValueError, match="voltage sample"):
        cell._electrodes(shape, b, range(4), paths, 0)
