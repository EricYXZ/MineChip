"""Recover actual bank footprints and a conditional control-sharing budget.

Register correspondence is used after candidate discovery. The imported
tile partition is verified by all physical Q contacts and by counting the
actual placement under each generated boundary. No module or net name is
part of the mapping criteria.
"""

from __future__ import annotations

from collections import Counter
import gzip
import json

from tools.weave3_micro.meter import require

from . import lab_io as io, retained_lvs, retained_macro, retained_ring, retained_timing


def partition(e):
    """Classify by reachable contacts and assign every diode's support with it."""
    leaves = {}
    roles = {}
    for p in e.order:
        leaves[p] = {p} if p in e.inputs else set().union(*(leaves[q] for q in e.deps[p]))
        if p in e.cuts:
            leaves[p].add("retained")
        source = leaves[p]
        if source and source <= set(e.ra):
            role = "read_select"
        elif source and source <= {*e.wa, e.clock, e.we}:
            role = "masked_write" if e.we in source else "shared_address_clock"
        else:
            role = "data"
        roles[p] = role
    for p in e.board.blocks.keys() - roles.keys():
        x, y, z = p
        above = (x, y + 1, z)
        require(
            above in e.eq and e.eq[above][0] in ("repeater", "subtract", "compare"),
            "unclassified actuator or attachment",
        )
        roles[p] = roles[above]
    groups = Counter(roles.values())
    require(sum(groups.values()) == len(e.board.blocks), "incomplete physical footprint")
    return dict(
        counts=dict(groups),
        blocks=len(e.board.blocks),
        sites_sha256=io.sha(sorted(roles.items())),
        voxels_sha256=io.sha(retained_ring.snapshot(e.board)),
    )


def budget(profile, width, groups, actual, depth, adc_blocks):
    """Only extrapolate a valid number of full identical per-nibble data planes."""
    require(
        width >= 4
        and not width % 4
        and groups >= 1
        and not width % groups
        and not (width // groups) % 4,
        "unequal or partial write groups",
    )
    n = width // 4
    c = profile["counts"]
    plates = (depth + 7) // 8
    ideal = plates * (
        c["data"] * n + c["read_select"] + c["shared_address_clock"] + c["masked_write"] * groups
    )
    adc_area = n * depth * adc_blocks
    return dict(
        eight_row_tiles=plates,
        unimplemented_partial_rows=8 * plates - depth,
        duplicated_full_tiles=plates * n * profile["blocks"],
        ideal_shared_controls=ideal,
        residual_before_distribution=actual - ideal,
        observer_adc_sensitivity_blocks=adc_area,
        residual_after_observer_adc=actual - ideal - adc_area,
        assumptions=[
            "complete eight-row tiles only for arithmetic comparison, no spare Q may be implemented",
            "the remaining area must pay fanout, address extension, control equalization and macro connectors",
            "ADC sensitivity uses M3 sections and is not a state correspondence proof",
        ],
    )


def physical(project, ref, atoms, entries, prices):
    source = project / "layout.json.gz"
    if not source.is_file():
        return None
    with gzip.open(source, "rt", encoding="utf8") as f:
        lay = json.load(f)
    e = retained_lvs.Array(retained_macro.build())
    profile = partition(e)
    arm = retained_timing.bounds(e)
    rows = []
    for deck, bank in lay.get("near_banks", {}).items():
        if "rows" not in bank:
            continue
        q = {ref.state[name] for name in bank["names"].values()}
        require(len(q) == len(bank["rows"]) * bank["width"], "physical row contact alias")
        found = [
            index
            for index, entry in enumerate(entries)
            if entry["kind"] == "array" and q == {v for word in atoms[index].storage for v in word}
        ]
        count = Counter(
            tag for *_, logical, tag in lay["blocks"] if logical.startswith(bank["tag_prefix"])
        )
        cells = [point for point in lay["cells"] if point.get("deck") == deck]
        require(
            sum(count.values()) == bank["blocks"]
            and len(cells) == len(q)
            and len({tuple(c["pos"]) for c in cells}) == len(q),
            "physical bank census or independent Q count differs",
        )
        item = dict(
            matched_anchors=found,
            width=bank["width"],
            rows=len(bank["rows"]),
            write_groups=bank["groups"],
            blocks=bank["blocks"],
            by_role=dict(count),
            clock_delay_rt=bank["clock_delay_rt"],
            q_contacts=len(q),
        )
        if len(found) == 1 and not bank["width"] % (4 * bank["groups"]):
            item["sensitivity"] = budget(
                profile,
                bank["width"],
                bank["groups"],
                bank["blocks"],
                len(bank["rows"]),
                prices["local"]["adc"]["blocks"],
            )
        rows.append(item)
    return dict(
        mode="post-selection-only",
        physical_banks=rows,
        reference_tile=profile,
        conditional_aperture=dict(
            open_relative_to_clk_rt=arm["open_relative_to_clk_rt"],
            close_relative_to_open_rt=arm["close_relative_to_open_rt"],
            latest_setup_relative_to_open_rt=arm["latest_setup_relative_to_open_rt"],
            earliest_change_relative_to_open_rt=arm["earliest_change_relative_to_open_rt"],
            address_to_outputs_rt=arm["address_to_outputs_rt"],
        ),
    )
