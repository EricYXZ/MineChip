"""Extract, isolate and pulse-check cascaded, level-restoring input lines."""

from __future__ import annotations

from .. import lvs


def decode(e, reader, sensor):
    """Trace from the bulb towards its level source, ignoring route metadata."""
    back = e.facing(sensor)
    check = lvs.expect
    check(
        back in lvs.SIDE.values() and back == e.dirs[reader],
        "RAIL.FACE",
        sensor,
        "linear input requires an in-line receiver",
    )
    shape = "east_west" if back[0] else "north_south"
    sections = []
    internal = False
    while True:
        p = lvs.shift(sensor, back)
        rails = []
        drivers = set()
        while e.kind(p) == lvs.RAIL:
            check(
                e.prop(p, "shape", "north_south") == shape
                and e.prop(p, "powered", "false") == "false"
                and e.prop(p, "waterlogged", "false") == "false",
                "RAIL.SHAPE",
                p,
                "each segment must be a straight, dry, idle line",
            )
            check(p not in e.rails, "RAIL.SHARE", p, "rail feeds multiple receivers")
            e.rails.add(p)
            rails.append(p)
            drivers.update(e.power(p))
            p = lvs.shift(p, back)
        check(2 <= len(rails) <= 9, "RAIL.RANGE", sensor, "expected two to nine powered rails")
        driver = lvs.shift(p, back)
        check(
            lvs.conductor(e.kind(p)) and e.driven[p] == [driver] and drivers == {driver},
            "RAIL.SOURCE",
            p,
            "one strong input per segment required",
        )
        check(
            e.prop(sensor, "powered", "false") == "false",
            "RAIL.PULSE",
            sensor,
            "an observer must not be active at rest",
        )
        sections.append(dict(rails=list(reversed(rails)), observer=sensor, socket=p, driver=driver))
        if e.kind(driver) == "repeater" and e.layout.get("clock_link") and e.oscillator:
            check(
                driver == tuple(e.oscillator["root"])
                and e.dirs[driver] == back
                and e.prop(driver, "powered", "false") == "false",
                "RAIL.CLOCK",
                driver,
                "oscillator link must start at the parked root",
            )
            break
        if e.kind(driver) == "repeater" and e.layout.get("logic_link"):
            from .logic_link import check_driver

            check_driver(e, driver, back)
            break
        if (
            e.kind(driver) == "repeater"
            and e.layout.get("event_links")
            and e.layout.get("format") == "minechip/event-layout-1"
        ):
            # The event extractor subsequently walks this launch back to
            # a side-locked state cell or the two-polarity reset filter.
            check(
                e.dirs[driver] == back and driver not in e.locks and e.delay[driver] == 1,
                "RAIL.LAUNCH",
                driver,
                "isolated, aligned 1 RT launch required",
            )
            break
        if e.kind(driver) == "lever":
            check(
                driver in e.inputs
                and (
                    e.inputs[driver] != e.clock or (e.layout.get("clock_link") and not e.oscillator)
                ),
                "RAIL.PIN",
                driver,
                "external data or designated manual clock lever required",
            )
            break
        if (e.kind(driver) == "repeater" and e.clock and e.qpins
                and e.layout.get("format") in (None, "weave/2", "weave/3")
                and not e.layout.get("clock_link")):
            # Defer the proof of the actual launch cone until the DFF cuts
            # and oscillator have been recognized and clock timing is known.
            check(
                e.dirs[driver] == back and driver not in e.locks
                and e.prop(driver, "powered", "false") == "false"
                and e.prop(reader, "powered", "false") == "false"
                and lvs.conductor(e.kind(lvs.shift(reader, back, -1))),
                "TRUNK.LAUNCH", driver, "isolated level launch and clear reader required",
            )
            internal = True
            break
        check(
            e.kind(driver) == "observer" and e.facing(driver) == back and driver not in e.observers,
            "RAIL.CASCADE",
            driver,
            "missing or shared pulse repeater",
        )
        e.observers.add(driver)
        sensor = driver
    bulb, _ = e.rec[reader]
    check(
        e.prop(bulb, "lit", "false") == e.prop(bulb, "powered", "false") == "false",
        "RAIL.PHASE",
        bulb,
        "receiver must be clear at rest",
    )
    e.inputs_by_device[reader] = (driver,)
    e.delay[reader] = len(sections) + 1
    name = e.inputs.get(driver, "@link")
    if e.layout.get("event_links") and e.layout.get("format") == "minechip/event-layout-1":
        name = "@rail." + ",".join(map(str, driver))
    if e.oscillator and driver == tuple(e.oscillator["root"]):
        name = e.clock
    if internal:
        name = "@trunk." + ",".join(map(str, driver))
    check(name not in e.rail_links, "RAIL.SHARE", driver, "source feeds multiple receiver chains")
    e.rail_links[name] = dict(
        source=driver,
        reader=reader,
        bulb=bulb,
        destination=lvs.shift(reader, back, -1),
        segments=list(reversed(sections)),
        delay_rt=e.delay[reader],
    )
    if internal:
        e.rail_links[name]["internal"] = True


def guard(e, period, span):
    """Verify in the GT engine that each source edge makes one pulse per stage."""
    from .ticks import Device, Network
    from .levels import rail_sources

    checks = {}
    for name, link in e.rail_links.items():
        source, bulb, reader = (link[k] for k in ("source", "bulb", "reader"))
        actual = sum(abs(a - b) for a, b in zip(source, link["destination"]))
        requested = span.get(name) if isinstance(span, dict) else span
        lvs.expect(actual == requested, "RAIL.SPAN", source, "input span mismatch")
        devices = {source: Device("source")}
        sensors = []
        for stage in link["segments"]:
            for p in stage["rails"]:
                devices[p] = Device("rail", rail_sources(e, p))
            sensor = stage["observer"]
            sensors.append(sensor)
            devices[sensor] = Device("observer", (stage["rails"][-1],))
        devices[bulb] = Device("bulb", (sensors[-1],))
        devices[reader] = Device("compare", (bulb,))
        watch = {i: p for i, p in enumerate([*sensors, bulb, reader])}
        net = Network(devices, probes=watch)
        t = 2 * link["delay_rt"]
        interval = period
        if link.get("internal") and e.oscillator:
            # Clock levels change twice per cycle. A captured Q can change
            # only once. Check the tighter of the manual and RUN windows.
            divisor = 2 if link["domain"] == "clock" else 1
            interval = min(interval, e.oscillator["period_gt"] // divisor)
        drives = [(i * interval + 1, source, 15 if i % 2 == 0 else 0) for i in range(4)]
        result = net.run(drives, 4 * interval)
        lvs.expect(
            not result["warning_counts"] and interval > t,
            "RAIL.WINDOW",
            source,
            "in-flight pulse at next level change",
        )
        frames = result["samples"]
        for i, p in watch.items():
            got = [
                (b["gt"], b["signals"][i])
                for a, b in zip(frames, frames[1:])
                if a["signals"][i] != b["signals"][i]
            ]
            if p in sensors:
                expected = [
                    (time + 2 * (i + 1) + offset, v)
                    for time, _, _ in drives
                    for offset, v in ((0, 15), (2, 0))
                ]
            else:
                expected = [(time + (t if p == reader else t - 2), v) for time, _, v in drives]
            lvs.expect(got == expected, "RAIL.PULSE", p, "wrong count, width or recovery time")
        checks[name] = dict(
            span=actual,
            segments=len(sensors),
            delay_rt=link["delay_rt"],
            predicted_changes=result["predicted_changes"],
            predicted_peak=result["peak_changes_per_gt"],
        )
    return dict(status="PASS", scope="offline-gt", pulses=4, width_gt=2, links=checks)
