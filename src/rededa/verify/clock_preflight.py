"""Validate storage cuts, clock timing and automatic stimulus before fabrication.

The golden state is sampled at a positive edge, so all expected rows can be
replayed at once. No clock sweep needs to run just to detect a crossed probe,
bad period, impossible sampling point or inconsistent pulse-source table.
"""

from __future__ import annotations

import json
from pathlib import Path

from .. import clockaudit, lvs
from .clockaudit import _bits, _integer, _match, _pin, _require, _unique


def timing_fields(report, stats):
    """Fit the known historical reporting schemas without ignoring any value."""
    for key, value in stats.items():
        if key != "cts":
            _match(report, "extracted timing or device report", **{key: value})
    tree = stats["cts"]
    stored = report["cts"]
    missing = tree.keys() - stored.keys()
    if missing:
        # Before source manifests, some reports lacked an entire derived
        # group. Every component is still recomputed from the current voxels.
        legacy = "source_manifest_sha256" not in report["formal"]
        no_ring = tree.get("source") == {} and tree.get("manual_to_root_rt") == 0
        group = {"source", "manual_to_root_rt"}
        if tree.get("pulse_sources"):
            allowed = no_ring and (
                missing == group
                or (
                    missing
                    == group
                    | {
                        "pulse_sources",
                        "banks",
                        "bank_skew_rt",
                        "min_interbank_hold_rt",
                    }
                    and tree["banks"] == 1
                    and tree["bank_skew_rt"] == 0
                    and "capture_bits" not in tree
                )
            )
        else:
            allowed = bool(tree.get("source")) and missing == {
                "feedback_rt",
                "guard_rt",
                "min_half_rt",
                "readout_rt",
                "setup_slack_rt",
            }
        _require(legacy and allowed, "clock report lacks required CTS fields")
    _require(stored.keys() <= tree.keys(), "clock report contains unknown CTS fields")
    _match(stored, "CTS extraction", **{k: tree[k] for k in stored})
    if "capture_paths" not in stats:
        _require(not report.get("capture_paths"), "unexpected temporary capture paths")


def _bindings(layout, extractor, stats):
    """The declared D is the package-side conductor, not the driver's voxel."""
    memory = bool(layout.get("memories") or layout.get("sram"))
    mixed = bool(layout.get("bank_clock") or layout.get("near_banks"))
    _require(not (memory and mixed), "conflicting clock layouts")
    events = [ev for ev in layout["events"] if ev["kind"] in {"column", "wall"}]
    by_destination = {_pin(ev["destination"]): ev for ev in events}
    _require(
        len(by_destination) == len(events), "duplicate register feedback destination"
    )
    copies = getattr(extractor, "toggle_copies", {})
    clock_walls = getattr(extractor, "clock_walls", {})
    _require(sum(bool(ev.get("clock")) for ev in events) == len(clock_walls),
             "missing or extra clock descent")
    for link in clock_walls.values():
        event = by_destination.get(link["destination"])
        _require(mixed and event is not None, "unbound lower clock tap")
        _match(event, "storage clock", kind="wall", folded=True, clock=True,
               source=list(link["source"]), receiver=list(link["receiver"]))
    auxiliaries = [ev for ev in events if ev.get("auxiliary")]
    _require(len(auxiliaries) == len(copies), "missing or extra auxiliary copper column")
    if copies:
        _require(mixed, "auxiliary column without a gated primary")
        probes = [_pin(cell["pos"]) for cell in layout["cells"]]
        for name, link in copies.items():
            event = by_destination.get(link["destination"])
            _require(event is not None, f"missing auxiliary column for {name}")
            _require(event.get("folded", False) == bool(link.get("wall_height")),
                     f"{name} auxiliary descent does not match the blocks")
            _match(event, name + " auxiliary", kind="wall" if "wall_height" in link else "column",
                   state=name, auxiliary=True,
                   source=list(link["source"]), receiver=list(link["receiver"]))
            for key in ("receiver", "reader", "relay"):
                _require(probes.count(link[key]) == 1, f"missing or duplicate {name} copy probe")
    rails = [ev for ev in layout["events"] if ev["kind"] == "rail"]
    _require(
        len(rails) + len(events) == len(layout["events"]), "unknown edge transport"
    )
    # At a rail receiver LVS collapses a physically checked, unbranched
    # external lever route to a single logical link ending at the comparator.
    actual_rails = set()
    for comparator, (bulb, observer) in extractor.rec.items():
        target = lvs.shift(observer, extractor.facing(observer))
        if extractor.kind(target) == lvs.RAIL:
            (source,) = extractor.inputs_by_device[comparator]
            target = lvs.shift(comparator, extractor.facing(comparator), -1)
            actual_rails.add((source, bulb, target))
    declared = {
        tuple(_pin(ev[k]) for k in ("source", "receiver", "destination"))
        for ev in rails
    }
    _require(
        len(declared) == len(rails) and declared == actual_rails,
        "rail receiver or external source differs from physical connections",
    )
    if extractor.bulb_reads and not mixed:
        _require(not events and not memory and len(layout["registers"])==1,"unbound copper bit")
        name,reg=next(iter(layout["registers"].items()))
        path=stats["clock_paths"][name]
        _match(reg,name,**{k:path[k] for k in ("q","read","storage","gate")})
        _require(set(reg)=={"q","read","storage","gate"},"unexpected copper register fields")
        return
    if not memory:
        paired = sum("master" in r for r in stats["clock_paths"].values())
        gated = sum("column_height" in r and "master" not in r
                    for r in stats["clock_paths"].values())
        _require(
            len(events) == paired + gated + len(copies) + len(clock_walls)
            and (mixed or paired == len(layout["registers"])),
            "unbound register feedback event",
        )
    for regs, paths in [
        (layout["registers"], stats["clock_paths"]),
        (layout.get("captures", {}), stats.get("capture_paths", {})),
    ]:
        _require(regs.keys() == paths.keys(), "missing or extra clocked cut")
        for name, reg in regs.items():
            actual = paths[name]
            if mixed and actual.get("storage") == "copper_bulb":
                fields = {"q", "read", "storage", "gate"}
                _require(reg.keys() == fields, "unexpected copper register fields")
                _match(reg, name, **{k: actual[k] for k in fields})
                continue
            slave = _pin(actual["slave"])
            _match(reg, name, slave=actual["slave"])
            if memory or (mixed and actual.get("storage") == "locked_repeater"):
                if mixed:
                    fields = {"storage", "slave", "q", "d", "lock"}
                    if "column_height" in actual:
                        fields.add("feedback")
                        if "branch" in reg:
                            fields.add("branch")
                    _require(reg.keys() == fields, "unexpected gated memory fields")
                    _match(reg, name, storage="locked_repeater")
                _match(reg, name, q=actual["q"], lock=actual["lock"])
                _require(
                    _pin(reg["d"]) == lvs.shift(slave, extractor.facing(slave)),
                    f"{name} D contact differs from storage repeater",
                )
                if "column_height" not in actual:
                    continue
                feedback = _pin(reg["feedback"])
            else:
                master = _pin(actual["master"])
                _match(reg, name, master=actual["master"])
                feedback = _pin(reg["q"])
            event = by_destination.get(feedback)
            _require(event is not None, f"missing feedback for {name}")
            column = "column_height" in actual
            _match(
                event,
                name + " return",
                kind="column" if column and "wall_height" not in actual else "wall",
                source=actual["tap"],
            )
            _require(event.get("folded",False)==("wall_height" in actual), "wrong folded wall binding")
            if "state" in event:
                _match(event, name + " return", state=name)
            # A column terminates in comparator then repeater. A wall uses
            # only the comparator. The optional high Q tap at the slave does
            # not move the low feedback receiver in the Java plan.
            comparator = _pin(actual.get("receiver", actual["q"]))
            bulb, observer = extractor.rec[comparator]
            _require(
                _pin(event["receiver"]) == bulb
                and _pin(actual["observer"]) == observer,
                f"{name} observer or feedback bulb mismatch",
            )
            forward = tuple(-v for v in extractor.facing(comparator))
            _require(
                feedback == lvs.shift(comparator, forward, 2 if column else 1),
                f"{name} wrong feedback contact",
            )
            if "master" in actual:
                back = extractor.facing(master)
                _require(
                    _pin(reg["d"]) == lvs.shift(master, back, 1 if column else 3),
                    f"{name} D contact differs from extracted master",
                )


def _oscillator(out, layout, report, recipe, stats, *, fresh=None):
    osc = layout.get("oscillator")
    if not osc:
        _require(not report.get("autonomous"), "unbound automatic clock claim")
        return
    spec = json.loads((out / "osc.json").read_bytes(), object_pairs_hook=_unique)
    tree = stats["cts"]
    aperture = bool(tree.get("pulse_sources"))
    mixed = bool(tree.get("bank_pulses"))
    _require(mixed == bool(layout.get("bank_clock") or layout.get("near_banks")),
             "mixed clock topology differs")
    root = tree["source"]
    names = list(layout["registers"])
    width = len(layout["outputs"])
    period = _integer(root["period_gt"], "root period", 4, 10_000_000)
    edges = _integer(len(spec["expected"]), "automatic edges", 4, 65536)
    _match(spec, "oscillator", **osc)
    _match(
        spec,
        "physical root",
        root=root["root"],
        period_gt=period,
        half_rt=root["half_rt"],
        clock=layout["inputs"][layout["clock"]],
    )
    _match(report["autonomous"], "oscillator summary", period_gt=period)
    _require(
        report["autonomous"]["status"] in ("NOT_RUN", "PASS"),
        "invalid oscillator status",
    )
    if "period_gt" in report.get("core", {}):
        _match(report["core"], "routed oscillator", period_gt=period)
    if "auto_edges" in recipe:
        _match(recipe, "automatic test recipe", auto_edges=edges)
    _integer(spec["pauseAfter"], "pauseAfter", 2, edges - 2)
    _integer(spec["pauseTicks"], "pauseTicks", 1, 20_000_000)
    _integer(spec["minPeriod"], "minPeriod", 2, period)
    _integer(spec["maxPeriod"], "maxPeriod", period, 10_000_000)
    for key in ("minHigh", "minLow"):
        _integer(spec.get(key, 1), key, 1, period // 2)
    sample = _integer(spec["sampleDelay"], "sampleDelay", 1, period - 1)
    front = list(layout["inputs"])[:-1]
    data = _bits(spec["inputs"], len(front) + 1, "automatic switch levels")
    current = layout.get("format") == "weave/3" and not aperture
    if current or recipe.get("auto_inputs") is not None:
        expected = _bits(recipe["auto_inputs"], len(front), "automatic recipe levels")
        _require(
            data == expected + "0", "input vector differs from automatic-clock recipe"
        )
    controls = [_pin(spec[key]) for key in ("run", "root", "clock")]
    for j, entry in enumerate(spec["expected"]):
        _bits(entry["q"], len(names), f"automatic edge {j} Q")
        _bits(entry["out"], width, f"automatic edge {j} lamps")
    if aperture:
        _match(spec, "clock model", mode="aperture")
        _require(
            not spec.get("registers")
            and not spec.get("reset")
            and not spec.get("resetQ"),
            "aperture trial cannot use paired locks or an external reset phase",
        )
        _require(
            len(spec["pulses"]) == tree["banks"] == len(tree["pulse_sources"]) > 0,
            "missing or duplicate pulse sources",
        )
        labels = set()
        for i, (probe, pulse) in enumerate(
            zip(spec["pulses"], tree["pulse_sources"], strict=True)
        ):
            label = probe["name"]
            _require(
                isinstance(label, str) and label.strip() and label not in labels,
                f"duplicate pulse name {i}",
            )
            labels.add(label)
            _match(
                probe,
                f"pulse source {i}",
                pos=pulse["position"],
                delay_gt=2 * pulse["open_rt"],
                width_gt=2 * pulse["width_rt"],
            )
            controls.append(_pin(probe["pos"]))
        origin = tree["manual_to_root_rt"]
        _require(
            sample >= 2 * (max(tree["last_close_rt"], stats["delay_rt"]) - origin),
            "sample before memory write closure or read propagation",
        )
    else:
        _require(
            [p["name"] for p in spec["registers"]] == names,
            "wrong register probe order",
        )
        if mixed:
            from . import mixed_clock

            _require(fresh, "missing extracted write-enable bindings")
            controls.extend(mixed_clock.controls(spec, report))
        else:
            _require("mode" not in spec and not spec.get("pulses"), "paired clock expected")
            for pin, name in zip(spec["registers"], names, strict=True):
                record = stats["clock_paths"][name]
                _match(
                    pin,
                    name + " test probe",
                    master=record["master"],
                    slave=record["slave"],
                )
                controls.extend([_pin(pin["master"]), _pin(pin["slave"])])
        limit = _integer(
            spec.get("lockLimit", spec["maxPeriod"]), "lockLimit", 1, 20_000_000
        )
        _integer(spec.get("maxSkew", limit), "maxSkew", 2 * tree["skew_rt"], limit)
        _require(
            2 * tree["insertion_rt"] <= limit
            and sample >= 2 * max(tree["insertion_rt"], tree["readout_rt"]),
            "clock lock window or readout is too short",
        )
        if current or "reset_input" in recipe:
            reset = recipe["reset_input"]
            _require(reset is None or reset in front, "unknown automatic reset input")
            target = None if reset is None else layout["inputs"][reset]
        else:
            target = spec.get("reset")
            _require(target is None or target in (layout["inputs"][k] for k in front),
                     "archived reset does not match an input contact")
        _require(not recipe.get("power_on") or target is None, "reset during power-on test")
        _require(
            spec.get("reset") == target, "wrong reset selector or power-on sequence"
        )
        if target:
            controls.append(_pin(target))
            _bits(spec["resetQ"], len(names), "post-reset state")
        else:
            _require("resetQ" not in spec, "unbound reset transition")
    _require(len(set(controls)) == len(controls), "overlapping automatic clock probes")
    _require(
        clockaudit._reference(out, spec, report, names, width, aperture=aperture, fresh=fresh),
        "missing physical DAG for oscillator replay",
    )


def verify(out, layout, report, recipe, extractor, stats):
    """Bind the untrusted clock plan to the newly extracted topology."""
    try:
        timing_fields(report, stats)
        _bindings(layout, extractor, stats)
        phases = recipe.get("physical", {}).get("wall_phases", 1)
        _require(type(phases) is int and 1 <= phases <= 4, "invalid folded wall phases")
        shifts = {
            name: path["return_shift_rt"] for name,path in stats.get("clock_paths", {}).items()
            if "return_shift_rt" in path
        }
        schedule = report.get("core", {}).get("wall_schedule")
        if phases == 1:
            _require(not shifts and schedule is None, "unexpected post-slave delay")
        else:
            physical = recipe["physical"]
            _require(
                physical.get("return_path") == "critical"
                and physical.get("clock_source") == "ring"
                and physical.get("activity_edges",0) > 0
                and schedule["model"] == "wall-post-slave-1"
                and schedule["phases"] == phases
                and schedule["edges"] == physical["activity_edges"]
                and schedule["shifts_rt"] == shifts
                and all(0 < shift < phases for shift in shifts.values()),
                "wall schedule differs from extracted output delays",
            )
        _oscillator(Path(out), layout, report, recipe, stats,
                    fresh=getattr(extractor, "write_enable", None))
    except (
        KeyError,
        ValueError,
        AttributeError,
        IndexError,
        TypeError,
        OSError,
    ) as exc:
        raise ValueError(f"clock preflight: {exc}") from exc
