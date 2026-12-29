"""Select the checked event fabric from the ordinary native compilation API."""

from __future__ import annotations

import re
from pathlib import Path

from .events import require


def route(
    files,
    top,
    out,
    options,
    kwargs,
    *,
    world,
    install,
    runs,
    version,
    periods=None,
    internal_span=None,
    reset_span=None,
    no_gating=False,
):
    from .. import rtl
    from ..pnr import bulb
    from ..verify import device_lab as lab
    from minechip import eventboard
    from minechip.paths import PROCESS

    explicit = options.mapper == "bulb" or options.clock_gating
    custom = bool(periods or internal_span is not None or reset_span is not None or no_gating)
    if (
        kwargs.get("macro", "auto") not in ("auto", "logic")
        or kwargs.get("frontend", "native") != "native"
    ):
        require(not custom, "event clocks require native RTL logic")
        return None
    if not (explicit or custom):
        code = "\n".join(p.read_text(encoding="utf-8-sig") for p in files)
        clean = re.sub(r"/\*.*?\*/|//[^\n]*", " ", code, flags=re.S)
        candidates = set(re.findall(r"\bposedge\s+(\w+)", clean))
        special = re.search(
            r"\balways_latch\b|\bposedge\s+\w+\s*(?:,|or\b)\s*(?:neg|pos)edge", clean
        )
        if (
            not special
            and len(candidates) < 2
            and not (
                ("posedge" in clean and len(re.findall(r"\bmodule\b", clean)) > 1)
                or "`include" in clean
            )
        ):
            return None
    else:
        special = False
    hdl = {k: kwargs.get(k) or () for k in ("include_dirs", "defines")}
    hdl["parameters"] = kwargs.get("parameters") or {}
    if not custom and not special:
        # Preserve the compact one-contact cells and all established single-clock
        # mappings. Named and positional child ports may hide distinct domains.
        try:
            graph = rtl.read_design(files, top, **hdl)
        except ValueError as exc:
            if not explicit and "multiple clock" not in str(exc):
                return None
        else:
            if (
                not explicit
                or not graph.state_bits
                or (options.clock_source != "ring" and bulb.recognize(graph))
            ):
                return None
    require(
        not (
            kwargs.get("cell")
            or kwargs.get("libraries")
            or kwargs.get("reuse_macros")
            or kwargs.get("trace")
            or kwargs.get("cycles")
            or kwargs.get("auto_inputs")
            or kwargs.get("bank_limit")
            or kwargs.get("wall_budget")
            or kwargs.get("power_on")
            or kwargs.get("return_path", "auto") != "auto"
        ),
        "event banks use generated transitions without macro, array or custom trace overrides",
    )
    require(
        kwargs.get("proof_engine") in (None, "redproof-native")
        and Path(kwargs.get("process", PROCESS)).resolve() == Path(PROCESS).resolve(),
        "event banks require native RedProof and the stock PDK",
    )
    require(
        options.mapper in ("auto", "factor", "bulb")
        and options.topology in ("auto", "matrix")
        and options.io == "pads"
        and not any(
            (
                options.clock_span,
                options.input_span,
                options.clock_line,
                options.lamp_panel,
                options.console,
                options.floorplan,
                options.activity_edges,
                options.half_rt,
            )
        )
        and options.cts == "auto",
        "event banks require matrix-local pins, detector clocks and automatic, factor or bulb mapping",
    )
    require(not no_gating or not options.clock_gating, "contradictory clock gating options")
    bounds = {
        key: getattr(options, key)
        for key in ("max_area", "max_volume", "max_blocks", "max_delay", "max_period_gt")
        if getattr(options, key) is not None
    }
    result = eventboard.compile_board(
        files,
        out,
        top=top,
        version=version,
        copper=options.mapper == "bulb",
        clock_source=options.clock_source,
        gated=not no_gating,
        periods=periods,
        internal_span=internal_span,
        reset_span=reset_span,
        limits=bounds,
        mapper=options.mapper,
        objective=options.objective,
        max_peak_per_gt=getattr(options, "max_peak_per_gt", None),
        **hdl,
    )
    if world:
        result = eventboard.release(out, runs=runs, install=install)
    return dict(
        directory=out,
        report=result,
        closure=lab.read(out, "closure.json"),
        implementation=lab.read(out, "exports/implementation.json"),
    )
