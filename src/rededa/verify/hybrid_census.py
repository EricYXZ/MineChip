"""Census of extracted hardware, with proof expansion reported separately.

The historical BUF+NOT metric counts Boolean graph nodes. A single analog
arithmetic site may need hundreds of these nodes. The physical view instead
counts each data-graph device position once. It retains interface devices,
storage, readout and reference sources in its denominator. Clock-only and
passive transport voxels are reconciled separately with the material list.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json

from . import lvs


def _check(ok, point, reason):
    lvs.expect(ok, "HYBRID.CENSUS", point, reason)


def _counts(histogram, forwarding):
    total = sum(histogram.values())
    relays = sum(histogram[k] for k in forwarding)
    return dict(
        nodes=total,
        classes=dict(sorted(histogram.items())),
        forwarding=relays,
        fraction=relays / total if total else None,
    )


def _binary(e, point, kind, states):
    if point in states:
        return "STATE"
    if point in e.locks:
        return "LOCKED"
    if point in e.inputs or kind == "lever":
        return "IN"
    if point in e.rec:
        return "EDGE_RECEIVER"
    if point in e.bulb_reads:
        return "BULB_READ"
    if point in e.subtract:
        return "SUBTRACT"
    if kind == lvs.TIE:
        return "FALSE"
    if kind == lvs.LAMP:
        return "LAMP"
    if kind == lvs.BULB:
        return "BULB"
    if kind == lvs.TRAP:
        return "ACTUATOR"
    if kind == "observer":
        return "OBSERVER"
    if kind in (lvs.WALL, lvs.RAIL):
        return "PASSIVE_TRANSPORT"
    if kind in lvs.TORCH or kind == "repeater":
        # The post-cut DAG hides clock-ring inputs and storage feeds. Read
        # the actual rear conductor, including its separate strong drivers.
        drivers = e.pin(point)
        if kind in lvs.TORCH:
            return "NOT" if len(drivers) == 1 else "NOR"
        return "BUF" if len(drivers) == 1 else "OR"
    _check(False, point, f"unclassified binary device {kind}")


def _inside(model, point):
    op, _, arg, _ = model.eq[point]
    rear, side = model.arcs[point]
    if op == "constant":
        return 4, "PROGRAM_REFERENCE" if point in model.contacts else "ADC_REFERENCE"
    if op in ("torch", "repeater"):
        # Threshold recovery is a nonlinear 0..15 to 0/15 conversion. All
        # unary diodes downstream of that recovery are one-bit devices.
        if any(model.eq[p][0] not in ("repeater", "torch", "select") for p in rear):
            return 4, "QUANTIZE"
        return 1, "NOT" if op == "torch" else "BUF"
    _check(op in ("subtract", "compare") and arg < 0, point, "unknown strength operation")
    if op == "subtract" or side:
        return 4, op.upper()
    if len(rear) > 1:
        return 4, "MAX_RESTORE"
    _check(len(rear) == 1, point, "unbound voltage relay")
    if model.eq[rear[0]][0] == "constant":
        return 4, "REFERENCE_READ"
    return 4, "BUF4"


def audit(extractor, physical):
    """Consume a just-extracted LVS pair. Do not use role tags or net names."""
    e = extractor
    graph = physical.graph
    nodes = graph["nodes"]
    positions = graph["positions"]
    _check(
        physical.deps is e.inputs_by_device and nodes.keys() == positions.keys(),
        None,
        "graph does not correspond to this extraction",
    )
    model = getattr(e, "hybrid_rom", None)
    strength = model.devices if model else set()
    _check(strength <= physical.ids.keys(), None, "strength devices missing from the proof")
    expanded, analog = Counter(), Counter()
    for n, (op, _) in nodes.items():
        expanded[op] += 1
        if tuple(positions[n]) in strength:
            analog[op] += 1
    binary, voltage = Counter(), Counter()
    materials, excluded = Counter(e.kinds.values()), Counter()
    in_scope = Counter()
    states = {r["q"] for r in physical.stats["clock_paths"].values()}
    digest = sha256()
    for point in sorted(physical.ids):
        kind = e.kind(point)
        _check(kind != "air" and physical.ids[point] in nodes, point, "unbound hardware site")
        if point in strength:
            bits, role = _inside(model, point)
        else:
            bits, role = 1, _binary(e, point, kind, states)
        (binary if bits == 1 else voltage)[role] += 1
        in_scope[kind] += 1
        digest.update(json.dumps([*point, kind, bits, role], separators=(",", ":")).encode())
        digest.update(b"\n")
    excluded.update(materials - in_scope)
    _check(
        in_scope + excluded == materials and sum(in_scope.values()) == len(physical.ids),
        None,
        "unreconciled physical census",
    )
    real = _counts(binary + voltage, ("BUF", "NOT", "BUF4"))
    real.update(
        binary=_counts(binary, ("BUF", "NOT")),
        strength=_counts(voltage, ("BUF4",)),
        including_max_restore=real["forwarding"] + voltage["MAX_RESTORE"],
        materials=dict(sorted(in_scope.items())),
        classification_sha256=digest.hexdigest(),
    )
    _check(
        real["nodes"] == len(physical.ids) and real["nodes"] + sum(excluded.values()) == len(e.b),
        None,
        "duplicated device position or wrong block count",
    )
    return dict(
        format="minechip/hybrid-census-1",
        blocks=len(e.b),
        materials=dict(sorted(materials.items())),
        outside_data_graph=dict(sorted(excluded.items())),
        expanded_graph=_counts(expanded, ("BUF", "NOT")),
        strength_expansion=_counts(analog, ("BUF", "NOT")),
        without_strength_expansion=_counts(expanded - analog, ("BUF", "NOT")),
        physical=real,
    )


def inspect(layout, blocks=None):
    """Rebuild the physical graph and count netlist nodes and device sites."""
    e = lvs.Extractor(layout, blocks)
    return audit(e, e.extract())
