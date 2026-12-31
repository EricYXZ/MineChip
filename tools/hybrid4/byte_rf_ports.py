"""Anonymous, fail-closed access classification for four-bit retention candidates.

Independent read trees are charged once per proven selector family. A shared
read feeding two consumers is one physical read. A second independent tree is
never folded into the first. Any other storage fan-out blocks automatic use.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from math import ceil

from tools.weave3_micro.meter import require

from . import domain_search_graph as dg, domain_search_regions as regions, lab_io as io


@dataclass(frozen=True)
class Specification:
    # Physical order is arbitrary but stable. Positions index the same
    # symbolic Q row in every tuple. External names have no role here.
    width: int
    write_bits: int
    write_codes: tuple
    read_bits: tuple
    read_codes: tuple
    groups: int = 1

    def __post_init__(self):
        require(
            type(self.width) is int
            and self.width >= 4
            and self.width % 4 == 0
            and type(self.groups) is int
            and self.groups >= 1
            and not self.width % (4 * self.groups),
            "only complete nibble groups can be used",
        )
        require(
            len(self.read_bits) == len(self.read_codes) > 0 and self.depth > 1,
            "no fully bound read port or independent word",
        )
        for k, codes in (
            (self.write_bits, self.write_codes),
            *zip(self.read_bits, self.read_codes, strict=True),
        ):
            require(
                type(k) is int
                and 1 <= k <= 16
                and len(codes) == len(set(codes)) == self.depth
                and all(type(n) is int and 0 <= n < 1 << k for n in codes),
                "missing, duplicated or out-of-range word decoder",
            )

    @property
    def depth(self):
        return len(self.write_codes)

    @property
    def read_ports(self):
        return len(self.read_codes)

    @property
    def lanes(self):
        return self.width // 4

    @property
    def state_bits(self):
        return self.depth * self.width

    @property
    def rings(self):
        return self.depth * self.lanes

    def decision(self):
        if self.groups != 1:
            return "separate_write_masks"
        if self.read_ports == 1:
            return "mirror_1r1w"
        if self.read_ports == 2:
            return "concurrent_2r1w"
        return "uncharacterized_port_count"


def _canonical(decode):
    if decode is None:
        return None
    return tuple(
        tuple(sorted(p if code >> i & 1 else -p for i, p in enumerate(decode["address"])))
        for code in decode["codes"]
    ), decode["common"]


def _uncovered(g, store):
    """Every open Q and every non-final read node must be locally accounted for."""
    escapes = []
    for r, qrow in enumerate(store.rows):
        for bit, p in enumerate(qrow):
            permitted = set(store.holds[r][bit])
            permitted.update(k for port in store.ports for k in port.columns[bit])
            for kind, dest, pin in g.fan(p):
                if kind != "gate" or dest not in permitted:
                    escapes.append((r, bit, kind, dest, pin))
    for port in store.ports:
        for bit, col in enumerate(port.columns):
            for i, p in enumerate(col[:-1]):
                if any(kind != "gate" or dest != col[i + 1] for kind, dest, _ in g.fan(p)):
                    escapes.append(("partial", bit, p))
    return escapes


def describe(g, store):
    write = dg.cubes(g, store.enables)
    common = set.intersection(*(set(k) for k in store.qualifiers))
    branches = []
    distinct = {}
    reasons = []
    if store.depth < 2:
        reasons.append("not a multiword bank")
    if store.width % 4:
        reasons.append("unmatched binary tail")
    if not write:
        reasons.append("non-cubic write selection")
    if any(len(set(q) - common) != 1 for q in store.qualifiers):
        reasons.append("nonuniform write qualifiers")
    q = [p for row in store.rows for p in row]
    if len(q) != len(set(q)) or not set(q) <= set(g.state):
        reasons.append("aliased or unregistered free state")
    if any(g.initial[p] for p in q):
        reasons.append("nonzero physical startup needs a separate preservation proof")
    for port in store.ports:
        decoded = dg.cubes(g, port.controls)
        if decoded is None:
            reasons.append("non-cubic read selection")
        else:
            if decoded["common"]:
                reasons.append("read enable or bypass needs separate routing")
            if decoded["uncovered"] and (
                dg.masked_missing(g, port, decoded) is not True
                or any(d != -1 and abs(d) not in g.unknown for d in port.defaults)
            ):
                reasons.append("uncovered address has an unproved default")
            key = _canonical(decoded)
            distinct.setdefault(key, decoded)
        branches.append(
            dict(
                controls=port.controls,
                decode=decoded,
                read_roots=port.roots,
                defaults=port.defaults,
                same_write_address=regions._same_selected_rows(g, write, decoded),
            )
        )
    loose = _uncovered(g, store)
    if loose:
        reasons.append("unclassified state or partial read consumer")
    if not distinct:
        reasons.append("no complete logical read")
    if len(distinct) > 2:
        reasons.append("more than two concurrent readers")
    masks = regions.write_masks(g, store, tuple(range(store.width))) if not store.width % 4 else []
    qualifiers = sorted(common | set(write["common"] if write else ()))
    # The default candidate leaves any byte-preserving feedback multiplexers
    # ahead of D. They may be moved only with a separate row/address proof.
    spec = None
    if not reasons:
        spec = Specification(
            store.width,
            len(write["address"]),
            tuple(write["codes"]),
            tuple(len(p["address"]) for p in distinct.values()),
            tuple(tuple(p["codes"]) for p in distinct.values()),
        )
    return dict(
        status="DEFER",
        eligible=not reasons,
        issues=reasons,
        decision=spec.decision() if spec else None,
        specification=asdict(spec) if spec else None,
        width=store.width,
        depth=store.depth,
        logical_state_bits=len(q),
        retained_sites=spec.rings if spec else None,
        independent_read_ports=len(distinct),
        read_trees=len(store.ports),
        concurrent_input_and_reads=True,
        write_decode=write,
        common_enable_conjunction=qualifiers,
        masks_outside_word=masks,
        ports=branches,
        unclassified=loose,
        hold_muxes=sum(len(chain) for row in store.holds for chain in row),
        read_muxes=sum(len(c) for port in store.ports for c in port.columns),
        q_correspondence_sha256=io.sha(store.rows),
    )


def classify(g):
    families = dg.storage(g)
    candidates = [describe(g, s) for s in families if s.depth > 1]
    all_state = [q for s in families if s.depth > 1 for row in s.rows for q in row]
    require(len(all_state) == len(set(all_state)), "state assigned to multiple stores")
    return dict(
        format="minechip/native-rf-access-1",
        source=g.digest(),
        candidates=candidates,
        ports=dict(Counter(item["independent_read_ports"] for item in candidates)),
        claimed_state_bits=len(all_state),
        unclaimed_state_bits=len(g.state) - len(all_state),
    )


def planar_bound(spec):
    """Conditional lower bound, not a claim about arbitrary redstone designs.

    Contract all connects of each disjoint, same-plane D, R0 and R1 trunk
    and each independent, disjoint row. Three rows each directly adjacent
    to all three trunks would give a K3,3 minor. Splitting a physical trunk,
    adding a real layer conversion, or a different access model breaks the
    premise. No layer crossing or state replica is assumed free.
    """
    simultaneous = spec.read_ports >= 2
    forbidden = simultaneous and spec.depth >= 3
    islands = ceil(spec.depth / 2) if simultaneous else 1
    return dict(
        scope="same-plane disjoint data and read trees with separate row loops",
        applies=forbidden,
        independent_read_ports=spec.read_ports,
        physical_storage=spec.rings,
        logical_state_bits=spec.state_bits,
        if_only_data_tree_separated=dict(
            minimum_dac_islands=islands,
            minimum_four_bit_dacs=spec.lanes * islands,
            extra_four_bit_dacs=spec.lanes * (islands - 1),
        ),
        minimum_read_converters=spec.lanes * spec.read_ports,
        rank_three_witness_rows=[0, 1, 2] if forbidden else [],
        temporal_reuse_requires_proved_exclusivity=True,
        duplicated_state_allowed=False,
    )
