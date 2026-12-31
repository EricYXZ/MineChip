"""Transparent observer downlinks for an immutable fanout at a surface switch.

Discover the powered hinge, every observer and the original electrical tap.
A shipped column is bounded by two independent controls, the switch above
the column and its unmodified receiving socket in the original bare die.
"""

from __future__ import annotations

from . import lvs


def _check(ok, p, reason):
    lvs.expect(ok, "PKG.COLUMN", p, reason)


def recover(e, reader, observer, end):
    from .hybrid_package import _point

    link = e.package_links[reader]
    bulb, first = e.rec[reader]
    normal = e.dirs[reader]
    _check(
        e.prop(reader, "mode", "compare") == "compare"
        and e.delay[reader] == 1
        and reader not in e.locks
        and normal in lvs.SIDE.values()
        and lvs.glass(e.kind(lvs.shift(reader, lvs.DOWN)))
        and lvs.conductor(e.kind(end))
        and e.kind(end) not in (lvs.TIE, lvs.LAMP)
        and end not in e.qpins
        and e.driven[end] == [reader]
        and first == observer == lvs.shift(bulb, lvs.UP),
        reader,
        "not an isolated comparator replacement for the original switch",
    )
    chain = []
    q = first
    while e.kind(q) == "observer":
        _check(
            e.facing(q) == lvs.UP
            and e.prop(q, "powered", "false") == "false"
            and (q == first or q not in e.observers),
            q,
            "shared, reversed or active receiver column",
        )
        chain.append(q)
        e.observers.add(q)
        q = lvs.shift(q, lvs.UP)
    _check(
        chain
        and e.kind(q) == lvs.TRAP
        and e.facing(q) == lvs.SIDE.get(link.get("actuator"))
        and e.prop(q, "waterlogged", "false") == "false"
        and len(e.power(q)) == 1,
        q,
        "expected one controlled hinge over the observer stack",
    )
    (pad,) = e.power(q)
    seat = lvs.shift(pad, normal, -1)
    _check(
        e.kind(pad) == "lever"
        and e.facing(pad) == normal
        and e.prop(pad, "face", "wall") == "wall"
        and pad[1] == q[1]
        and sum(abs(a - b) for a, b in zip(pad, q, strict=True)) == 1
        and sum((a - b) * d for a, b, d in zip(pad, q, normal, strict=True)) == 0
        and lvs.conductor(e.kind(seat))
        and e.driven[seat] == [pad],
        pad,
        "expected a tangentially adjacent surface lever",
    )
    sites = dict(
        contact=pad,
        socket=seat,
        cap=seat,
        launch=pad,
        head=q,
        source=q,
        receiver=bulb,
        observer=first,
        reader=reader,
        destination=end,
    )
    _check(
        all(_point(link[k]) == v for k, v in sites.items())
        and "toe" not in link
        and all(
            old["source"] != q and old["contact"] != pad and old["receiver"] != bulb
            for old in e.external_links.values()
        ),
        q,
        "mismatched switch correspondence or reused column",
    )
    delay = len(chain) + 1
    e.inputs_by_device[reader] = (pad,)
    e.delay[reader] = delay
    e.external_links[reader] = dict(
        **sites,
        feed="column",
        actuator=link["actuator"],
        height=0,
        column_height=len(chain),
        path=(),
        delay_rt=delay,
    )


def sites(link):
    return {
        link["contact"],
        link["socket"],
        link["source"],
        link["receiver"],
        link["reader"],
        lvs.shift(link["reader"], lvs.DOWN),
        *(lvs.shift(link["observer"], lvs.UP, i) for i in range(link["column_height"])),
    }


def audit(base, shell, old_loads, live_loads, link, route, old, seat):
    from .hybrid_package import _point

    bed = lvs.shift(old, lvs.DOWN)
    _check(
        route["mode"] == "column"
        and not route.get("trimmed")
        and link["reader"] == old
        and link["destination"] == seat
        and base.kind(old) == "lever"
        and shell.dirs[old] == base.facing(old)
        and base.driven[seat] == [old]
        and base.b.get(seat) == shell.b.get(seat)
        and (base.kind(bed) == "air" or base.b.get(bed) == shell.b.get(bed))
        and old_loads[old]
        and old_loads[old] == live_loads[old]
        and all(base.b.get(p) == shell.b.get(p) for p in old_loads[old])
        and route["delay_rt"] == route["delta_rt"] == link["delay_rt"]
        and list(map(_point, route["points"]))
        == [link[k] for k in ("contact", "socket", "cap", "source", "head", "observer",
                               "receiver", "destination")],
        old,
        "changed switch fanout, unverified route or wrong observer delay",
    )
