"""Prove internal pulse launches using the extracted devices and their cuts.

This module is independent of the router. A clock or a captured Q makes
at most one transition per edge. A chain of unary, unlocked level devices
preserves that property even if different paths have different delays.
There must be no reconvergence anywhere before a launch. In particular,
sampling a combinational cone with an observer is not a glitch filter.
"""

from __future__ import annotations

from .. import lvs


def _separation(e, link):
    """Reject rail neighbors that could reshape a track during installation."""
    for stage in link["segments"]:
        own = set(stage["rails"])
        for p in own:
            for d in lvs.SIDE.values():
                side = lvs.shift(p, d)
                for h in (-1, 0, 1):
                    q = lvs.shift(side, lvs.UP, h)
                    lvs.expect(
                        q in own or e.kind(q) != lvs.RAIL,
                        "TRUNK.NEIGHBOR", q, "foreign track can reshape a rail segment",
                    )


def qualify(e):
    """Validate every in-board rail after the complete physical timing walk."""
    links = [path for path in e.rail_links.values() if path.get("internal")]
    if not links:
        return
    root = (tuple(e.oscillator["root"]) if e.oscillator else
            next((q for q, name in e.inputs.items() if name == e.clock), None))
    lvs.expect(
        root is not None and e.clocks.get(root) == 1
        and e.prop(root, "powered", "false") == "false",
        "TRUNK.ROOT", root, "missing parked common clock",
    )
    cuts = {}
    arrivals = set()
    for name, reg in e.reg.items():
        # A folded high tap makes the actual slave the Boolean state cut.
        # Without that tap a slave still belongs to the D cone in the DAG,
        # so tracing to an arbitrary side-locked repeater is insufficient.
        for key in ("q", "receiver", "read"):
            if key in reg:
                cuts[reg[key]] = name, reg
        if "master" in reg:
            arrivals.update((reg["master_rt"], reg["slave_rt"]))
        else:
            # Only the measured, guarded aperture from mixed bank LVS is
            # eligible. D and the inhibit stay stable through the whole write.
            lvs.expect(
                reg.get("storage") in ("locked_repeater", "copper_bulb")
                and reg["close_rt"] - reg["open_rt"] == 4
                and (reg["hold_rt"] is None or reg["hold_rt"] >= 3),
                "TRUNK.APERTURE", reg["q"], "unqualified write window",
            )
            arrivals.add(reg["open_rt"])
    lvs.expect(len(arrivals) == 1, "TRUNK.SKEW", root, "unmatched master/slave clocks")
    readers = {link["reader"] for link in links}
    for link in links:
        _separation(e, link)
        p = launch = link["source"]
        inverted = False
        while p != root and p not in cuts:
            fan = e.inputs_by_device.get(p, ())
            kind = e.kind(p)
            lvs.expect(
                len(fan) == 1 and p not in e.locks
                and (kind in lvs.TORCH or kind == "repeater" or p in readers),
                "TRUNK.GLITCH", p, "launch must be unary back to the clock root or a captured Q",
            )
            inverted ^= kind in lvs.TORCH
            p = fan[0]
        if p == root:
            domain, idle = "clock", 0
            lvs.expect(
                e.clocks.get(launch) == 1 and e.clocks.get(link["reader"]) == 1,
                "TRUNK.CLOCK", launch, "inverted or detached clock launch",
            )
        else:
            name, reg = cuts[p]
            domain = "state"
            slave = reg.get("slave")
            stored = []
            if slave is not None:
                stored.append(e.prop(slave, "powered", "false"))
            if "master" in reg:
                bulb = e.rec[reg.get("receiver", reg["q"])][0]
                stored.append(e.prop(bulb, "lit", "false"))
            elif reg["storage"] == "copper_bulb":
                stored.append(e.prop(reg["q"], "lit", "false"))
            idle = e.layout.get("initial_state", {}).get(name, 0)
            expected = "true" if idle else "false"
            lvs.expect(
                type(idle) is int and idle in (0, 1)
                and stored and all(bit == expected for bit in stored),
                "TRUNK.PRESET", p, "preset, stored Q and feedback bulb differ",
            )
            # Feedback bulbs are installed in the final construction batch.
            # A preset one taken there would make a startup edge after the
            # rail receiver was installed. Its pre-seeded slave is safe.
            lvs.expect(
                not idle or p == slave,
                "TRUNK.BOOT", p, "a high preset must be launched at its pre-seeded slave",
            )
        lvs.expect(not (idle ^ inverted), "TRUNK.PHASE", launch, "launch is high at rest")
        link.update(domain=domain, origin=p, inverted=inverted)


def spans(e, physical):
    """Recover the reach of the complete set of qualified internal links."""
    result = {}
    for name, link in e.rail_links.items():
        if not link.get("internal"):
            continue
        lvs.expect(
            link.get("domain") in ("clock", "state"),
            "TRUNK.UNPROVED", link["source"], "missing physical launch proof",
        )
        cap = physical.get("max_peak_per_gt")
        lvs.expect(
            physical.get("objective") == "wallclock" and type(cap) is int and cap > 0,
            "TRUNK.OBJECTIVE", link["source"], "wallclock objective and a positive peak cap required",
        )
        result[name] = sum(len(s["rails"]) + 2 for s in link["segments"]) + 3
    return result
