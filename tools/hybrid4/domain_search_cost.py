"""Counterfactual estimates with explicit limits on transferring stage measurements.

A and B are the complete measured components in their own transaction
protocols. The projected columns are sensitivity terms, never whole-chip
costs. Non-standard widths and capacities always retain an extrapolation
warning. No benefit is assumed for replacing a local binary mux or gate.
"""

from __future__ import annotations

from collections import Counter
from math import ceil
from math import floor

from . import domain_search_regions as regions


def _compact(v):
    return round(v, 6)


def _base(atom, meta):
    lanes = len(atom.outputs) if atom.kind in ("carry", "addsub") else len(atom.inputs)
    if atom.kind in ("carry", "addsub"):
        if not lanes:
            return None
        key = "add32" if lanes == 8 else "add8"
        scale = lanes / (8 if key == "add32" else 2)
        compatible = meta["width"] in (8, 32) and meta["mode"] in (
            "add",
            "subtract",
            "shared-add-subtract",
            "add-with-carry",
            "subtract-with-inverted-borrow",
        )
        return key, scale, compatible
    if atom.kind == "array" and len(meta["read_ports"]) in (1, 2):
        count = meta["depth"]
        return (
            "memory" if len(meta["read_ports"]) == 1 else "dual",
            lanes * count / (8 * 16),
            count == 16 and meta["width"] == 32,
        )
    return None


def _standalone_units(data, local):
    """Disjoint local sections in the M3 passive observation. Charge whole selectors."""
    muxes = Counter()
    sample = 0
    for item in data:
        if item.kind in ("mask", "mux"):
            muxes[item.controls] += len(item.outputs)
        elif item.kind == "register":
            sample += len(item.storage)
    fees = dict(
        mux=sum(muxes.values()), selector=sum(ceil(n / 8) for n in muxes.values()), sample=sample
    )
    return dict(
        units=fees,
        calls=sum(local[k]["calls"] * n for k, n in fees.items()),
        blocks=sum(local[k]["blocks"] * n for k, n in fees.items()),
    )


def cost(g, atoms, entries, prices, ids):
    chosen = [atoms[i] for i in ids]
    frontier = regions.boundary(g, chosen)
    local = prices["local"]
    boards = prices["complete_boards"]
    footprint = _standalone_units(chosen, local)
    prepaid = {"adc": Counter(), "dac": Counter()}
    original = Counter()
    candidate = Counter()
    parts = []
    limits = set()
    selected_q = 0
    write_masks = []
    if frontier["unexported_bits"]:
        limits.add("internal-binary-taps-have-no-analog-export")
    if frontier["fixed"]:
        limits.add("constant-reference-pairs-need-pricing")
    if frontier["binary_islands"]:
        limits.add("bitwise-islands-remain-binary")
    if footprint["units"]["mux"]:
        limits.add("local-selector-has-no-separate-binary-price")
    for atom in chosen:
        if atom.anchor is None:
            continue
        entry = entries[atom.anchor]
        selected_q += sum(len(word) for word in atom.storage)
        if atom.storage:
            limits.add("existing-one-bit-q-contract")
            if entry["nonzero_initial_bits"]:
                limits.add("nonzero-storage-initialization")
        if atom.kind == "array":
            limits.add("asynchronous-read-and-real-write-aperture-need-integration")
            if not entry["write_decode"]:
                limits.add("unproved-address-decoding")
            for view in entry["read_ports"]:
                if not view["decode"]:
                    limits.add("unproved-read-cubes")
                if view["missing_masked"] is not True:
                    limits.add("unmasked-or-unresolved-address-gap")
            if len(entry["read_ports"]) == 2:
                limits.add("two-read-shared-write-path-not-transparent")
            write_masks.extend(entry["write_masks"])
        reference = _base(atom, entry)
        if reference is None:
            limits.add("no-matched-complete-component")
            continue
        key, scale, covered = reference
        if not covered:
            limits.add("unmeasured-extent-or-mode")
        if atom.kind == "carry":
            limits.add("independent-full-alu-vs-routed-carry-cone")
        if atom.kind == "addsub":
            limits.add("full-alu-flags-and-capture-differ")
            if entry["retained_binary_gates"]:
                limits.add("retained-binary-side-cones")
            if entry["retained_carries"]:
                limits.add("duplicated-carry-work")
        baseline, hexagon = (boards[key][k] for k in "AB")
        for counters, row in ((original, baseline), (candidate, hexagon)):
            counters["calls"] += row["calls_per_cycle"] * scale
            counters["blocks"] += row["blocks"] * scale
        count = 1.0 if atom.kind in ("carry", "addsub") else entry["depth"] / 16
        for role, words in (("dac", atom.inputs), ("adc", atom.outputs)):
            for word in words:
                prepaid[role][word] += count
        phases = hexagon["phase_calls_per_transaction"]
        parts.append(
            dict(
                anchor=atom.anchor,
                reference=key,
                area_ratio=scale,
                measured_extent=covered,
                setup_calls=phases[0] * scale,
                write_permission_calls=sum(phases[1:-2]) * scale,
                output_open_close_calls=sum(phases[-2:]) * scale,
                registered_capture_rt=hexagon["capture_rt"],
                registered_total_rt=hexagon["end_to_end_rt"],
            )
        )
    if not parts:
        limits.add("no-end-to-end-calibration-credit")
    if len(parts) > 1:
        limits.add("unpriced-joint-scheduling-and-routing")
    if write_masks:
        limits.add("mask-folding-needs-new-control-proof")

    def estimate(legacy):
        output = (*frontier["adc"], *(frontier["q_monitor_only"] if legacy else ()))
        actual = {"adc": output, "dac": frontier["dac"]}
        included = {
            role: sum(min(1.0, prepaid[role][word]) for word in packets)
            for role, packets in actual.items()
        }
        new = {k: len(v) - included[k] for k, v in actual.items()}
        uncredited = {k: sum(prepaid[k].values()) - included[k] for k in actual}
        extra = {k: sum(new[role] * local[role][k] for role in actual) for k in ("calls", "blocks")}
        spare = {
            k: sum(uncredited[role] * local[role][k] for role in actual)
            for k in ("calls", "blocks")
        }
        delta = {
            k: original[k] - candidate[k] - footprint[k] - extra[k] for k in ("calls", "blocks")
        }
        span_case = None
        nchannels = len(frontier["across_components"])
        if nchannels and "corridor" in prices:
            route = prices["corridor"]
            credit = {k: nchannels * route["saved_per_lane"][k] for k in ("calls", "blocks")}
            threshold = max(-delta[k] * route["span"] / credit[k] for k in ("calls", "blocks"))
            span_case = dict(
                reference_span=route["span"],
                channels=nchannels,
                minimum_even_span=max(0, 2 * (floor(threshold / 2) + 1)),
                calls_at_reference=_compact(delta["calls"] + credit["calls"]),
                blocks_at_reference=_compact(delta["blocks"] + credit["blocks"]),
                positive_at_reference=all(delta[k] + credit[k] > 0 for k in delta)
                and not frontier["unexported_bits"],
                scope="hypothetical equal horizontal routes, not observed chip spans",
            )
        return dict(
            adc=len(output),
            dac=len(frontier["dac"]),
            input_converter_rt=prices["conversion_rt"]["dac"] if frontier["dac"] else 0,
            output_converter_rt=prices["conversion_rt"]["adc"] if output else 0,
            latency_scope="M3 standalone maxima, paths not assumed serial",
            corridor_sensitivity=span_case,
            interface_calls=_compact(sum(len(v) * local[k]["calls"] for k, v in actual.items())),
            charged_extra_equivalents=new,
            overlapping_reference_equivalents=uncredited,
            extra_calls=_compact(extra["calls"]),
            extra_blocks=_compact(extra["blocks"]),
            linear_saved_calls=_compact(delta["calls"]),
            linear_saved_blocks=_compact(delta["blocks"]),
            optimistic_saved_calls=_compact(delta["calls"] + spare["calls"]),
            optimistic_saved_blocks=_compact(delta["blocks"] + spare["blocks"]),
            positive_projection=bool(
                parts and min(delta.values()) > 0 and not frontier["unexported_bits"]
            ),
        )

    return dict(
        ids=ids,
        operations=dict(Counter(a.kind for a in chosen)),
        q_bits=selected_q,
        interfaces=frontier,
        qualifiers=sorted(limits),
        parts=parts,
        window_and_mux=footprint,
        foldable_write_lanes=len(write_masks),
        independent_q=estimate(True),
        typed_q=estimate(False),
        decision="DEFER",
        emits_physical_changes=False,
    )
