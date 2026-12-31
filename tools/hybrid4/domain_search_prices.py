"""Load the actual, already scored Stage 1 components, without a local game.

Physical receiver-site observations and end-to-end timing trials are kept
separate. A mux or strobe section is a measured contribution of one test
arrangement, not an entire cell price or a certified chip-level saving.
"""

from __future__ import annotations

from pathlib import Path
from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from . import domain_search_modes as modes

SOURCES = {
    "add8": "M1/v3-01/8",
    "add32": "M1/v3-01/32",
    "memory": "M2/v10-1r-32-01",
    "dual": "M2/v9-2r-32-01",
    "rom": "M2/rom-32-02",
    "bridge": "M3/v5-32-s96-01",
}


def calibration(folder):
    from . import bridge

    folder = Path(folder)
    files = {}
    rows = {}
    breakdown = {}
    for key, sub in SOURCES.items():
        path = folder / sub
        selected = io.read(path / "selection.json")
        timed = io.read(path / "timing/result.json")
        for name in ("selection.json", "timing/header.json", "timing/result.json"):
            files[f"{sub}/{name}"] = digest(path / name)
        require(
            timed["micro_pass"]
            and timed["base"] == selected["base"] == io.BASE
            and timed["game"] == "Java 26.4"
            and timed["header_sha256"] == files[sub + "/timing/header.json"]
            and [g["order"] for g in timed["groups"] if g["valid"]] == ["ABBA", "BAAB"]
            and len(timed["adjacent_hz_gains"]) == 4
            and min(timed["adjacent_hz_gains"]) > 0,
            "not a fully admitted two-order component",
        )
        for side in ("A", "B"):
            measured = timed["metrics"][side]
            require(
                measured["blocks"] == selected["boards"][side]["blocks"]
                and not measured["extra_edge_pairs"]
                and not measured["outside_capture_edges"]
                and measured["worst_jitter"] <= 0.1
                and measured["cycles"] > 0,
                "unmatched stage telemetry",
            )
        rows[key] = {
            side: {
                k: timed["metrics"][side][k]
                for k in (
                    "blocks",
                    "calls_per_cycle",
                    "capture_rt",
                    "end_to_end_rt",
                    "phase_calls_per_transaction",
                    "cycles",
                    "hz",
                    "worst_jitter",
                )
            }
            for side in ("A", "B")
        }
        if key in modes.KEYS:
            breakdown[key] = modes.measured(path / "timing", key, timed)
    sub = SOURCES["bridge"]
    witness = io.read(folder / sub / "costs.json")
    files[sub + "/costs.json"] = digest(folder / sub / "costs.json")
    require(
        witness["classification"] == "PASS"
        and not witness["observations_are_scored"]
        and witness["timing_sha256"] == files[sub + "/timing/result.json"]
        and witness["selection_sha256"] == files[sub + "/selection.json"],
        "unbound bridge price",
    )
    board = witness["sides"]["B"]
    observed = board["observed"]
    width = witness["width"]
    lanes = width // 4
    require(
        width % 4 == 0 and observed["all_combinations"] and observed["transfers"] > 0,
        "incomplete converter and selector coverage",
    )
    sections = observed["sections"]
    variant = io.read(folder / sub / "selection.json")["variant"]
    hw = bridge.build(width, variant=variant, span=witness["span"])
    require(
        len(hw.blocks) == board["blocks"]
        and io.sha([[*p, raw] for p, raw in sorted(hw.blocks.items())])
        == io.read(folder / sub / "selection.json")["boards"]["B"]["voxels_sha256"],
        "generated bridge no longer matches the measured geometry",
    )
    unit = {}
    for key, group, units in (
        ("adc", ("adc_shared", "adc_x", "adc_t"), 2 * lanes),
        ("dac", ("dac_a", "dac_i"), 2 * lanes),
        ("mux", ("mux",), lanes),
        ("selector", ("selector",), 1),
        ("sample", ("sample",), 2 * lanes),
        ("commit", ("commit",), 2 * lanes),
        ("boolean", ("boolean",), lanes),
        ("predicate", ("predicate",), 1),
    ):
        phase = [sum(values) for values in zip(*(sections[s]["calls"] for s in group), strict=True)]
        count = sum(len(hw.sections[s]) for s in group)
        unit[key] = dict(
            calls=sum(phase) / (units * observed["transfers"]),
            blocks=count / units,
            registered_blocks=count,
            raw_calls=phase,
            units=units,
        )
    corridor = {}
    for side in ("A", "B"):
        reference = witness["sides"][side]
        charged = reference["observed"]
        physical = reference["physical"]
        require(
            charged["transfers"] == observed["transfers"]
            and physical["corridor_rt"] * 2 == witness["span"],
            "incompatible corridor exposure",
        )
        corridor[side] = dict(
            calls=sum(charged["sections"]["corridor"]["calls"]),
            blocks=physical["corridor_blocks"],
            tracks=physical["tracks"],
        )
    span = witness["span"]
    normalized = dict(
        calls=(corridor["A"]["calls"] - corridor["B"]["calls"])
        / (observed["transfers"] * lanes * 2),
        blocks=(corridor["A"]["blocks"] - corridor["B"]["blocks"]) / (lanes * 2),
    )
    delay = observed["delay"]
    boundary = observed["boundary_edges"]
    for role, fields in (("dac", ("packed_a", "packed_i")), ("adc", ("bus_x", "bus_t"))):
        edits = sum(boundary[k] for k in fields)
        require(
            0 < edits <= unit[role]["units"] * observed["transfers"],
            "invalid analog transition count",
        )
        unit[role]["observed_word_changes"] = edits
        unit[role]["setup_calls_per_changed_word"] = unit[role]["raw_calls"][0] / edits
    return dict(
        format="minechip/domain-reference-prices-1",
        base=io.BASE,
        files=files,
        modes=breakdown,
        conversion_rt=dict(
            adc=max(delay[k]["max_rt"] for k in ("bus_x_to_adc_x", "bus_t_to_adc_t")),
            dac=max(delay[k]["max_rt"] for k in ("packed_a", "packed_i")),
            sample_open=delay["sample_open"]["max_rt"],
            sample_close=delay["sample_close"]["max_rt"],
            commit_open=delay["commit_open"]["max_rt"],
            commit_close=delay["commit_close"]["max_rt"],
        ),
        complete_boards=rows,
        local=unit,
        transfer_count=observed["transfers"],
        corridor=dict(
            span=span,
            lanes=lanes * 2,
            observed=corridor,
            saved_per_lane=normalized,
            scope="optimistic common horizontal span, including amortized binary selector",
        ),
        guard=dict(
            scored_sections=False,
            scope="individual watched receiver sites on the signed bridge only",
            extra_costs="unassigned sites, routes and deck adaptation are unpriced",
        ),
    )
