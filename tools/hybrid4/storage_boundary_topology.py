"""Match anonymous hold muxes and read reductions to signed physical memory ports."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from itertools import combinations

from tools.weave3_micro.meter import require

from . import byte_rf_ports, domain_search_graph as dg, domain_search_regions as regions


@dataclass(frozen=True)
class Shape:
    width: int
    groups: int
    codes: tuple

    @property
    def depth(self):
        return len(self.codes)

    @property
    def address_bits(self):
        return max(self.codes).bit_length()

    def __post_init__(self):
        require(self.width > 0 and self.groups > 0 and not self.width % (4 * self.groups)
                and len(self.codes) > 1 and min(self.codes) >= 0
                and len(set(self.codes)) == len(self.codes), "invalid physical memory port")


@dataclass(frozen=True)
class Group:
    common: tuple
    qualifiers: tuple
    mask: int | None
    override: int | None


@dataclass(frozen=True)
class Read:
    root: int
    controls: tuple
    default: int
    guard: tuple
    chain: tuple


@dataclass(frozen=True)
class Column:
    original: int
    state: tuple
    holds: tuple
    data: int
    alternative: int | None
    reads: tuple


@dataclass(frozen=True)
class Cut:
    shape: Shape
    stores: tuple
    wa: tuple
    ra: tuple
    groups: tuple
    columns: tuple

    def index(self, bit):
        return bit // (self.shape.width // self.shape.groups)

    @property
    def state(self):
        return tuple(q for c in self.columns for q in c.state)

    @property
    def roots(self):
        return {read.root for c in self.columns for read in c.reads}

    @property
    def retired(self):
        holds = {p for c in self.columns for row in c.holds for p in row}
        reads = {p for c in self.columns for r in c.reads for p in r.chain}
        return holds | reads


class Unsupported(ValueError):
    """A specific connection cannot be represented by the supplied isolated interface."""

    def __init__(self, reason, **witness):
        self.reason, self.witness = reason, witness
        super().__init__(reason)


def _need(ok, reason, **witness):
    if not ok:
        raise Unsupported(reason, **witness)


def _write_layout(decoded, shape):
    n = shape.address_bits
    _need(decoded is not None and len(decoded["address"]) == n,
          "write code is not an exact physical address cube", decoded=decoded)
    missing = set(range(1 << n)) - set(decoded["codes"])
    holes = set(range(1 << n)) - set(shape.codes)
    _need(len(holes) == len(missing) <= 1, "incompatible missing write slots",
          missing=sorted(missing), supported=sorted(holes))
    # Normalize an absent address by phase only. Never allocate storage
    # for it, use a comparator table or assume the corresponding Q is zero.
    flip = next(iter(missing), 0) ^ next(iter(holes), 0)
    wires = tuple(-p if flip >> i & 1 else p for i, p in enumerate(decoded["address"]))
    codes = tuple(code ^ flip for code in decoded["codes"])
    _need(set(codes) == set(shape.codes), "unrepresentable row permutation", codes=codes)
    return wires, codes, tuple(codes.index(c) for c in shape.codes)


def _read_layout(decoded, shape, target):
    """A read pin can only be permuted or inverted, never silently decoded a second way."""
    n = shape.address_bits
    _need(decoded is not None and len(decoded["address"]) == n,
          "non-cubic read selector", decoded=decoded)
    result = []
    for shift in range(n):
        variants = [
            -p if sign else p for i, p in enumerate(decoded["address"]) for sign in (0, 1)
            if all(((r >> i) & 1) ^ sign == ((w >> shift) & 1)
                   for r, w in zip(decoded["codes"], target, strict=True))
        ]
        _need(len(variants) == 1, "read rows cannot match write slots by pin phase",
              read=decoded, target=target, bit=shift, candidates=variants)
        result.append(variants[0])
    _need(len(set(map(abs, result))) == n, "aliased row address", pins=result)
    return tuple(result)


def _opportunities(g, store, bit, write):
    """Only a self-read is a hold. A bypass has priority over every local mask."""
    candidates = set()
    for port in store.ports:
        read = dg.cubes(g, port.controls)
        prior = port.roots[bit]
        for active, new, old in g.select(store.data[bit]):
            if old == prior and regions._same_selected_rows(g, write, read):
                candidates.add((None, active, new, None))
            for mask, data, back in g.select(old):
                if back == prior and regions._same_selected_rows(g, write, read, active):
                    candidates.add((active, mask, data, new))
    return candidates


def _cut(g, store, index, shape):
    _need(store.ports, "missing complete asynchronous read", q=store.rows[0])
    loose = byte_rf_ports._uncovered(g, store)
    _need(not loose, "unroutable private Q or partial read consumer", consumers=loose)
    for r, holds in enumerate(store.holds):
        for bit, chain in enumerate(holds):
            for i, node in enumerate(chain):
                allowed = ("gate", chain[i-1]) if i else ("D", store.rows[r][bit])
                other = [use for use in g.fan(node) if use[:2] != allowed]
                _need(not other, "a retired hold drives another receiver", gate=node,
                      row=r, column=bit, consumers=other)
    # Startup material is checked here only. No initial-state restriction
    # is imposed on the simultaneous comparison of arbitrary prior states.
    _need(not any(g.initial[p] for row in store.rows for p in row),
          "nonzero cold state would require a separate installation")
    write = dg.cubes(g, store.enables)
    wa, codes, slots = _write_layout(write, shape)
    read_specs, addresses = [], []
    for port in store.ports:
        _need(all(abs(v) == 1 or abs(v) in g.unknown for v in port.defaults),
              "read default needs an independent source", defaults=port.defaults)
        decoded = dg.cubes(g, port.controls)
        address = _read_layout(decoded, shape, codes)
        addresses.append(address)
        read_specs.append((port, decoded))
    _need(len(set(addresses)) == 1, "two independent read addresses share one proposed bus",
          addresses=addresses, roots=[p.roots for p in store.ports],
          controls=[p.controls for p in store.ports])
    shared = set.intersection(*(set(row) for row in store.qualifiers))
    _need(all(set(q) == shared | {e} for q, e in zip(store.qualifiers, store.enables, strict=True)),
          "nonuniform write conditions", qualifiers=store.qualifiers)
    common = tuple(sorted(shared | set(write["common"])))
    candidates = defaultdict(list)
    for bit in regions._layout(g, store, ()):
        if shape.groups > 1:
            offers = _opportunities(g, store, bit, write)
            _need(len(offers) == 1, "masked D does not return the same selected old row",
                  bit=bit, d=store.data[bit], choices=sorted(offers, key=repr),
                  read_roots=[p.roots[bit] for p in store.ports], write=write,
                  reads=[r for _, r in read_specs])
            override, mask, payload, alternate = next(iter(offers))
        else:
            override, mask, payload, alternate = None, None, store.data[bit], None
        reads = tuple(Read(port.roots[bit], tuple(port.controls[r] for r in slots),
                           port.defaults[bit], tuple(decoded["common"]), port.columns[bit])
                      for port, decoded in read_specs)
        candidates[override, mask].append(Column(
            store.data[bit], tuple(store.rows[r][bit] for r in slots),
            tuple(store.holds[r][bit] for r in slots), payload, alternate, reads,
        ))
    _need(len(candidates) == shape.groups and
          all(len(v) * shape.groups == shape.width for v in candidates.values()),
          "write mask widths differ from the physical octets",
          masks=[(k, len(v)) for k, v in candidates.items()])
    groups = tuple(Group(common, tuple(store.qualifiers[r] for r in slots), m, s)
                   for s, m in candidates)
    return Cut(shape, (index,), wa, addresses[0], groups,
               tuple(c for row in candidates.values() for c in row))


def _pack(g, stores, indices, shape):
    size = shape.width // len(indices)
    part = Shape(size, shape.groups // len(indices), shape.codes)
    choices = [_cut(g, stores[i], i, part) for i in indices]
    _need(len({(c.wa, c.ra) for c in choices}) == 1,
          "independently addressed slices cannot share a physical decoder",
          pins=[(c.wa, c.ra) for c in choices])
    cut = Cut(shape, tuple(indices), choices[0].wa, choices[0].ra,
              tuple(grp for c in choices for grp in c.groups),
              tuple(col for c in choices for col in c.columns))
    _need(len(cut.state) == len(set(cut.state)) == shape.depth * shape.width
          and len(cut.columns) == shape.width and len(cut.groups) == shape.groups,
          "unmatched physical state or mask")
    _need(not any(abs(p) in cut.retired - cut.roots for p in (*cut.wa, *cut.ra)),
          "an address depends on a private memory node")
    return cut


def discover(g, shapes):
    """Choose only unique, disjoint exact covers of the physical contracts."""
    stores = tuple(s for s in dg.storage(g) if s.depth > 1)
    candidates, explanations = [], []
    for shape in shapes:
        options = []
        rejected = []
        for number in range(1, shape.groups + 1):
            if shape.groups % number:
                continue
            eligible = [i for i, s in enumerate(stores)
                        if s.width * number == shape.width and s.depth == shape.depth]
            for indices in combinations(eligible, number):
                try:
                    options.append(_pack(g, stores, indices, shape))
                except Unsupported as exc:
                    rejected.append(dict(indices=indices, reason=exc.reason, witness=exc.witness))
        explanations.append(dict(
            physical=asdict(shape), accepted=[c.stores for c in options], rejected=rejected,
        ))
        candidates.append(options)
    complete = []

    def extend(chosen, used):
        if len(chosen) == len(candidates):
            complete.append(tuple(chosen))
            return
        for cut in candidates[len(chosen)]:
            if not (set(cut.state) & used):
                extend([*chosen, cut], used | set(cut.state))

    extend([], set())
    details = dict(
        observed=[dict(width=s.width, depth=s.depth, ports=len(s.ports),
                       q=s.rows, qualifiers=s.qualifiers, data=s.data,
                       read_selectors=[p.controls for p in s.ports]) for s in stores],
        by_contract=explanations, covers=len(complete),
    )
    return complete[0] if len(complete) == 1 else (), details
