"""One physical budget contract for search, standalone arrays and signoff.

The period of an actual ring is distinct from the manual test wait. Candidates
use period_gt for the former. Reports use it for the latter, so the compiler
and the independent signoff always recover the ring period from its source.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from minechip.paths import PROCESS

from ..export import dump

_LIMITS = {
    "max_area": ("area", "block^2"),
    "max_volume": ("volume", "block^3"),
    "max_delay": ("delay_rt", "RT"),
    "max_blocks": ("blocks", "blocks"),
    "max_period_gt": ("period_gt", "GT"),
    "max_peak_per_gt": ("peak_per_gt", "changes/GT"),
}
_FORMAT = "minechip/constraints-1"
# Characterization fixed by the block-level extractor. Keep the expected
# values independent of the profile being checked, including an edited
# default PDK installed next to the compiler.
_CELLS = {
    "junction": dict(travel="up", inverts=True, delay_rt=1),
    "fold": dict(travel="up", inverts=False, delay_rt=2),
    "diode": dict(strength=15, delay_rt=1),
    "receiver": dict(sequence=["observer", "waxed_copper_bulb", "comparator"], guard_gt=8),
    "register": {
        "master": "repeater",
        "slave": "repeater",
        "return": "iron_trapdoor+wall",
        "phase": "posedge",
    },
}


def _digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _read(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError(f"duplicate field in {path}")
        return obj

    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def validate_process(process):
    """Reject changes to physical mechanisms the extractor cannot model."""
    fixed = {"pitch": 2, "layer_height": 4, "rail_max": 9}
    if not isinstance(process, dict):
        raise ValueError("expected a Weave process object")
    unexpected = process.keys() - {
        *fixed,
        "process",
        "clock_guard_gt",
        "fanin",
        "min_y",
        "max_y",
        "cells",
        "palette",
    }
    if unexpected:
        raise ValueError(f"unsupported Weave process fields: {sorted(unexpected)}")
    for key in (*fixed, "clock_guard_gt", "fanin", "min_y", "max_y"):
        if type(process.get(key)) is not int or key in fixed and process[key] != fixed[key]:
            raise ValueError(f"incompatible Weave process field: {key}")
    if not 2 <= process["fanin"] <= 8:
        raise ValueError("Weave fanin must be in 2..8")
    if process["clock_guard_gt"] < 12:
        raise ValueError("clock_guard_gt must be at least 12 GT")
    if not -64 <= process["min_y"] <= process["max_y"] <= 319:
        raise ValueError("min_y and max_y must lie in the Java build range")
    stock = _read(PROCESS)
    cells = process.get("cells")
    if not isinstance(cells, dict) or cells.keys() != _CELLS.keys():
        raise ValueError("unsupported Weave cells")
    for name, cell in _CELLS.items():
        if _digest(cells[name]) != _digest(cell):
            raise ValueError(f"unsupported Weave cells.{name} specification")
    if (
        not isinstance(process.get("palette"), dict)
        or process["palette"].keys() != stock["palette"].keys()
    ):
        raise ValueError("missing or unexpected Weave palette entries")
    from ..export.transform import GLASS, SOLIDS

    if (not isinstance(process.get("process"), str) or not process["process"].strip()
            or len(process["process"])>128 or not process["process"].isprintable()):
        raise ValueError("invalid Weave process name")
    solids = SOLIDS | {"polished_deepslate","smooth_quartz"}
    for key, block in process["palette"].items():
        original = stock["palette"][key]
        family = GLASS if original in GLASS else solids if original in solids else {original}
        if not isinstance(block, str) or block not in family:
            raise ValueError(f"invalid Weave palette.{key} or changed electrical role")
    return process


def array_process(kind, process=None):
    """Apply qualified matrix geometry while preserving user timing and height limits."""
    stock = _read(PROCESS)
    tech = validate_process(stock if process is None else process)
    # These backends generate fixed physical arrays, not k-input mapped gates.
    for key in ("palette", "fanin"):
        if tech[key] != stock[key]:
            raise ValueError(f"the {kind.upper()} matrix does not support a custom {key}")
    if kind == "rom":
        return dict(tech, process="Weave 3 / mask ROM / Java 26.4", layer_height=2)
    if kind == "sram":
        return dict(tech)
    raise ValueError("unknown array process")


def _limits(options):
    limits = {key: getattr(options, key, None) for key in _LIMITS}
    if limits["max_peak_per_gt"] is None:
        del limits["max_peak_per_gt"]
    for key, limit in limits.items():
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError(f"{key} must be a nonnegative integer")
    return limits


def _assess(row, limits):
    rules = {}
    for key, (metric, unit) in _LIMITS.items():
        limit, actual = limits.get(key), row.get(metric)
        if limit is None:
            continue
        if actual is None and key == "max_period_gt":
            rules[key] = dict(limit=limit, actual=None, slack=None, unit=unit)
            continue
        if type(actual) is not int or actual < 0:
            raise ValueError(f"invalid measurement for {key}")
        rules[key] = dict(limit=limit, actual=actual, slack=limit - actual, unit=unit)
    return rules


def _enforce(rules):
    for key, rule in rules.items():
        if rule["slack"] is None:
            raise ValueError("max_period_gt requires a physical on-board oscillator")
        if rule["slack"] < 0:
            raise ValueError(
                f"{key[4:]} budget exceeded: {rule['actual']} > {rule['limit']} {rule['unit']}"
            )


def check_candidate(row, options):
    """Filter physical candidates before selection. Never score an illegal layout."""
    _enforce(_assess(row, _limits(options)))


def prepare(out, top, process, options):
    """Persist user intent before dispatch, even if the backend rejects all candidates."""
    request = dict(format=_FORMAT, top=top, limits=_limits(options), process=process)
    dump(out / "constraints.json", request)
    return request


def _summary(request, process, row):
    rules = _assess(row, request["limits"])
    failed = any(r["slack"] is None or r["slack"] < 0 for r in rules.values())
    return dict(
        status="FAIL" if failed else "PASS",
        rules=rules,
        sample_guard_gt=process["clock_guard_gt"],
        requested_process_sha256=_digest(request["process"]),
        effective_process_sha256=_digest(process),
    )


def finish(out, report, request):
    """Bind the request before reporting a standalone array budget failure."""
    recipe = _read(out / "recipe.json")
    recipe["physical"].update(request["limits"])
    recipe["constraints_sha256"] = _digest(request)
    dump(out / "recipe.json", recipe)
    source = report["cts"].get("source") or {}
    row = {**report, "period_gt": source.get("period_gt")}
    summary = _summary(request, _read(out / "process.json"), row)
    report["constraints"] = summary
    dump(out / "report.json", report)
    _enforce(summary["rules"])
    return report


def verify(out, recipe, report, row, die):
    """Audit recomputed metrics, without trusting the emitter's budget arithmetic."""
    path = out / "constraints.json"
    physical = recipe.get("physical", {})
    if not isinstance(physical, dict):
        raise ValueError("invalid physical recipe")
    if not path.exists() and "constraints_sha256" not in recipe and "constraints" not in report:
        # Older releases did not record budgets for all backends. Recheck what
        # is present, but do not alter the bytes of the old frozen contract.
        from types import SimpleNamespace

        check_candidate(row, SimpleNamespace(**physical))
        return None
    if not path.is_file():
        raise ValueError("missing constraints.json")
    request = _read(path)
    if (
        not isinstance(request, dict)
        or request.get("format") != _FORMAT
        or request.get("top") != recipe["top"]
        or _digest(request) != recipe.get("constraints_sha256")
    ):
        raise ValueError("constraints.json differs from the physical recipe")
    limits = request.get("limits")
    expected_limits = set(_LIMITS)
    if physical.get("max_peak_per_gt") is None:
        expected_limits.remove("max_peak_per_gt")
    if not isinstance(limits, dict) or limits.keys() != expected_limits:
        raise ValueError("missing or unexpected physical constraint")
    for key, limit in limits.items():
        if (
            key not in physical
            or type(physical[key]) is not type(limit)
            or physical[key] != limit
            or (limit is not None and (type(limit) is not int or limit < 0))
        ):
            raise ValueError(f"invalid or mismatched physical constraint: {key}")
    requested = validate_process(request.get("process"))
    macro = physical.get("macro")
    expected = requested
    if macro in ("rom", "sram"):
        expected = array_process(macro, requested)
        if macro == "sram":
            expected["macro"] = report["macro"]
    process = _read(out / "process.json")
    if _digest(process) != _digest(expected):
        raise ValueError("effective process differs from requested constraints")
    if die["low"][1] < process["min_y"] or die["high"][1] > process["max_y"]:
        raise ValueError("physical die exceeds process height constraints")
    summary = _summary(request, process, row)
    _enforce(summary["rules"])
    if _digest(summary) != _digest(report.get("constraints")):
        raise ValueError("constraint report differs from extracted physical metrics")
    return summary
