"""Reconstruct package transport and compare the electrically active core.

Only contact correspondences are read from package metadata. A wall is
accepted after following its real observer, bulb, actuator, supporting arms
and launch chain. Package identity compares both extracted circuits with
unary transport removed and checks the physical edits separately.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from hashlib import sha256
import json

from . import lvs


def _hash(value):
    return sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        ).encode("utf8")
    ).hexdigest()


def _check(ok, at, reason):
    lvs.expect(ok, "PKG.CONTACT", at, reason)


def _point(raw):
    _check(
        isinstance(raw, (tuple, list)) and len(raw) == 3 and all(type(x) is int for x in raw),
        None,
        "invalid package position",
    )
    return tuple(raw)


def _blocks(layout):
    raw = layout["blocks"]
    return raw if isinstance(raw, Mapping) else lvs.layout_blocks(layout)


def _ports(layout):
    clock = layout.get("clock")
    ports = {
        ("clock" if k == clock else "input", k): _point(q) for k, q in layout["inputs"].items()
    }
    ports.update({("output", k): _point(q) for k, q in layout["outputs"].items()})
    oscillator = layout.get("oscillator")
    if oscillator:
        ports["run", "RUN"] = _point(oscillator["run"])
        _check(
            ports.get(("clock", clock)) == _point(oscillator["clock"]), None, "different STEP pin"
        )
    _check(len(set(ports.values())) == len(ports), None, "two package terminals coincide")
    return ports


def _bindings(layout):
    terminals = _ports(layout)
    result = {}
    for pad in layout["pads"]:
        key = pad["kind"], pad["name"]
        p = _point(pad["contact"])
        _check(terminals.get(key) == p and key not in result, p, "unbound package terminal")
        result[key] = pad
    _check(result.keys() == terminals.keys(), None, "missing package terminal")
    return result


def _frame(e, meta):
    sites = list(map(_point, meta["frame"]))
    _check(len(set(sites)) == len(sites), None, "duplicate frame voxel")
    for p in sites:
        _check(lvs.glass(e.kind(p)), p, "frame must be passive insulating glass")
        _check(
            e.kind(lvs.shift(p, lvs.UP)) not in lvs.DIODES | {lvs.RAIL},
            p,
            "frame used as a functional support",
        )
        for d in lvs.DIRECTIONS:
            q = lvs.shift(p, d)
            _check(
                e.kind(q) != lvs.WALL
                and not (e.kind(q) == "observer" and lvs.shift(q, e.facing(q)) == p),
                p,
                "frame changes a receiver or a wall",
            )
    return set(sites)


def prepare(e):
    """Register proposed reader coordinates. Decoding proves or rejects every entry."""
    meta = e.layout["io_package"]
    _check(
        isinstance(meta, dict)
        and meta.get("format") == "minechip/io-package-1"
        and type(meta.get("y")) is int
        and isinstance(meta.get("links"), list)
        and isinstance(meta.get("frame"), list),
        None,
        "invalid package contract",
    )
    pads = _bindings(e.layout)
    contacts = {_point(p["contact"]) for p in pads.values()}
    _check(contacts and all(q[1] == meta["y"] for q in contacts), None, "pins must be coplanar")
    frame = _frame(e, meta)
    _check(not frame.intersection(contacts), None, "a frame voxel is a live contact")
    active = set()
    table = {}
    for link in meta["links"]:
        key = link["kind"], link["name"]
        q = _point(link["reader"])
        p = _point(link["contact"])
        _check(
            key in pads
            and key[0] != "output"
            and key not in active
            and q not in table
            and _point(pads[key]["contact"]) == p
            and _point(pads[key]["socket"]) == _point(link["socket"]),
            p,
            "aliased control or incorrect pad binding",
        )
        _check(e.kind(q) == "comparator" and e.kind(p) == "lever", q, "bad external receiver")
        active.add(key)
        table[q] = link
    return table


def decode(e, reader, observer, pin):
    """One command feeds one positive isolated launch, never a functional Q cut."""
    from ..pnr import wallgrid

    shift = lvs.shift
    link = e.package_links[reader]
    bulb, sensor = e.rec[reader]
    _check(
        sensor == observer
        and e.facing(sensor) == lvs.UP
        and shift(sensor, lvs.DOWN) == bulb
        and e.kind(pin) not in (lvs.TIE, lvs.LAMP)
        and lvs.conductor(e.kind(pin))
        and pin not in e.qpins,
        reader,
        "invalid package landing",
    )
    _check(
        e.prop(reader, "mode", "compare") == "compare"
        and e.delay[reader] == 1
        and e.driven[pin] == [reader]
        and reader not in e.locks,
        reader,
        "non-unity external readout",
    )
    first = shift(sensor, lvs.UP)
    head = first
    while e.kind(shift(head, lvs.UP)) == lvs.WALL:
        head = shift(head, lvs.UP)
    directions = [
        name
        for name, d in lvs.SIDE.items()
        if e.kind(shift(head, d)) == lvs.TRAP and e.facing(shift(head, d)) == d
    ]
    _check(
        len(directions) == 1 and directions[0] == link.get("actuator"),
        head,
        "ambiguous or reversed wall actuator",
    )
    door, cap, height = wallgrid.recover(e, first, actuator=directions[0])
    feed = link.get("feed", "below")
    _check(feed in ("below", "side", "direct"), door, "unknown actuator feed")
    if feed != "below":
        _check(not e.driven[cap], cap, "second actuator feed beneath the hinge")
        cap = door
        if feed == "side":
            contacts = [
                q
                for d in lvs.SIDE.values()
                if lvs.conductor(e.kind(q := shift(door, d))) and e.driven[q]
            ]
            _check(len(contacts) == 1, door, "ambiguous lateral feed to actuator")
            (cap,) = contacts
    _check(
        height >= 2
        and (cap == door or lvs.conductor(e.kind(cap)))
        and len(e.driven[cap]) == 1
        and e.power(door) == tuple(e.driven[cap]),
        cap,
        "shorted or floating shaft driver",
    )
    (launch,) = e.driven[cap]
    _check(
        e.kind(launch) == "repeater" and launch not in e.locks and e.delay[launch] == 1,
        launch,
        "expected one unlocked launch repeater",
    )
    if feed == "direct":
        _check(
            e.dirs[launch] in lvs.SIDE.values() and launch == shift(door, e.dirs[launch]),
            door,
            "misdirected actuator launch",
        )
    contact = _point(link["contact"])
    socket = _point(link["socket"])
    _check(
        lvs.conductor(e.kind(socket))
        and e.driven[socket] == [contact]
        and e.prop(contact, "face", "wall") == "wall"
        and shift(contact, e.facing(contact), -1) == socket,
        socket,
        "invalid switch support",
    )
    q = launch
    path = []
    while q != contact:
        _check(
            q not in path and e.kind(q) == "repeater" and q not in e.locks,
            q,
            "inverted, locked or mixed external input",
        )
        path.append(q)
        parents = e.pin(q)
        _check(len(parents) == 1, q, "command must have one source")
        (q,) = parents
    _check(shift(path[-1], e.dirs[path[-1]]) == socket, contact, "unbound package launch")
    sites = dict(
        contact=contact,
        socket=socket,
        launch=launch,
        cap=cap,
        source=door,
        head=head,
        observer=observer,
        receiver=bulb,
        reader=reader,
        destination=pin,
    )
    _check(
        all(_point(link[k]) == v for k, v in sites.items()),
        reader,
        "external wall geometry differs",
    )
    for q in (reader, observer, launch, door, bulb, contact):
        _check(e.prop(q, "powered", "false") in ("true", "false"), q, "invalid power property")
    for i in range(height):
        q = shift(first, lvs.UP, i)
        _check(e.prop(q, "waterlogged", "false") == "false", q, "wet external wall")
    _check(
        all(
            other["receiver"] != bulb and other["source"] != door and other["contact"] != contact
            for other in e.external_links.values()
        ),
        reader,
        "shared control wall",
    )
    e.external_links[reader] = dict(
        **sites,
        height=height,
        actuator=directions[0],
        delay_rt=sum(e.delay[q] for q in path) + 2,
        path=tuple(path),
    )
    if feed != "below":
        e.external_links[reader]["feed"] = feed
    e.inputs_by_device[reader] = (launch,)
    # Observer and restoring comparator each take one RT. The physical
    # launch repeater is already represented upstream with its own delay.
    e.delay[reader] = 2


def validate(e):
    """Verify unique transport throughout the command fanout before any clock cut."""
    _check(e.external_links.keys() == e.package_links.keys(), None, "unrecovered external wall")
    loads = Counter(q for parents in e.inputs_by_device.values() for q in parents)
    for reader, link in e.external_links.items():
        _check(
            all(loads[p] == 1 for p in (*link["path"], link["contact"])),
            reader,
            "external control has a hidden fanout or no receiver",
        )
        _check(loads[reader] > 0, reader, "unused external transfer")
        _check(
            all(
                e.prop(p, "powered", "false") == "false"
                for p in (
                    reader,
                    link["observer"],
                    link["receiver"],
                    link["source"],
                    link["contact"],
                    *link["path"],
                )
            )
            and e.prop(link["source"], "open", "false") == "false"
            and e.prop(link["receiver"], "lit", "false") == "false"
            and all(
                e.prop(lvs.shift(link["observer"], lvs.UP, j), "up", "false") == "false"
                for j in range(1, link["height"] + 1)
            ),
            reader,
            "external wall not parked low",
        )


def evidence(e):
    return dict(
        pad_y=e.layout["io_package"]["y"],
        frame_blocks=len(e.layout["io_package"]["frame"]),
        commands=[
            {k: v for k, v in link.items() if k != "path"}
            for _, link in sorted(e.external_links.items())
        ],
    )


def output_path(surface, p, socket, route):
    """Follow the actual positive output extension to its original strong tap.

    Read a side-mounted inverter only from a powered face. Allow successive
    in-line diodes without an intermediate conductor. No lock, second driver,
    inverter of the wrong parity or unclaimed detour may occur on this path.
    """
    root = _point(route["old_socket"])
    _check(
        _point(route["contact"]) == p
        and _point(route["socket"]) == socket
        and route["kind"] == "output"
        and route["mode"] == "route",
        p,
        "invalid output route",
    )
    devices = []
    conductors = []
    seen = set()
    inverted = False
    q = p
    while True:
        _check(q not in seen, q, "loop on package output")
        seen.add(q)
        devices.append(q)
        kind, props = surface.at(q)
        if kind == "repeater":
            back = surface._unlocked(q)
            _check(props.get("delay", "1") == "1", q, "unaccounted output delay")
        else:
            _check(kind in lvs.TORCH, q, "unsupported extension device")
            inverted = not inverted
            if kind == "redstone_torch":
                back = lvs.DOWN
            else:
                orientation = lvs.SIDE.get(props.get("facing", "north"))
                _check(orientation is not None, q, "invalid inverter attachment")
                back = tuple(-k for k in orientation)
        rear = lvs.shift(q, back)
        before, params = surface.at(rear)
        if lvs.conductor(before):
            _check(before not in {lvs.TIE, lvs.LAMP}, rear, "invalid output conductor")
            conductors.append(rear)
            drivers = surface.strong(rear)
            _check(len(drivers) == 1, rear, "missing or shared package output driver")
            if rear == root:
                break
            (q,) = drivers
        elif before == "repeater" and kind == "repeater":
            _check(surface._unlocked(rear) == back, rear, "misdirected inline output")
            q = rear
        else:
            _check(kind == "repeater" and before in lvs.TORCH, rear, "unsupported weak output")
            face = (
                lvs.UP
                if before == "redstone_torch"
                else lvs.SIDE.get(params.get("facing", "north"))
            )
            _check(face is not None and face != back, rear, "torch points away from weak output")
            q = rear
    _check(not inverted and conductors[0] == socket, p, "inverted or disconnected package output")
    _check(
        list(map(_point, route["points"])) == [*reversed(conductors), p]
        and route["delay_rt"] == len(devices)
        and route["delta_rt"] == len(devices) - 1,
        p,
        "package output path or timing differs from physical contacts",
    )
    return root, devices, conductors


def _logic_ids(result, symbols):
    """Exact structural comparison modulo transparent buffers and double inversions."""
    g = result.graph
    named = {v: ("input", k) for k, v in g["inputs"].items()}
    named.update({v: ("state", k) for k, v in g["state"].items()})
    ids = {}

    def read(n):
        return ids[n] if n > 0 else -ids[-n]

    for n in result.order:
        op, parents = g["nodes"][n]
        deps = tuple(map(read, parents))
        if n in named:
            _check(op in ("IN", "STATE") and not parents, None, "invalid graph leaf")
            term = named[n]
        elif op in ("BUF", "NOT"):
            _check(len(deps) == 1, None, "non-unary projection")
            ids[n] = deps[0] if op == "BUF" else -deps[0]
            continue
        else:
            _check(op not in ("IN", "STATE"), None, "unmapped state or input")
            term = (op, tuple(sorted(deps)) if op == "OR" else deps)
        ids[n] = symbols.setdefault(term, len(symbols) + 1)
    return {
        k: {name: read(n) for name, n in g.get(k, {}).items()}
        for k in ("inputs", "outputs", "state", "next", "write_enable")
    }


def _rom(bare, before, after, added):
    info = bare.get("program_rom")
    if not info:
        return 0
    if info.get("hex"):
        from ..pnr.hex_program import contacts
    else:
        from .socket_proof import mask_positions as contacts
    cells = {tuple(q) for _, _, q in contacts(info)}
    reserved = {}
    for x, y, z in cells:
        reserved[x, z] = min(y, reserved.get((x, z), y))
    protected = set(cells)
    for p in cells:
        protected.update(lvs.shift(p, d) for d in lvs.DIRECTIONS)
    _check(all(before.get(q) == after.get(q) for q in protected), None, "modified program contacts")
    for x, y, z in added:
        _check((x, z) not in reserved or y < reserved[x, z], (x, y, z), "masked ROM access column")
    return len(cells)


def audit(bare_layout, packaged_layout):
    """Re-read both independent voxel sets. No restored/believed core substitutes for either."""
    from . import padcheck

    meta = packaged_layout["io_package"]
    bare_sha = _hash(bare_layout)
    _check(
        "io_package" not in bare_layout and meta["bare_sha256"] == bare_sha,
        None,
        "package bound to a different bare die",
    )
    before, after = _blocks(bare_layout), _blocks(packaged_layout)
    pa, pb = _bindings(bare_layout), _bindings(packaged_layout)
    _check(pa.keys() == pb.keys(), None, "changed package terminal set")
    for key in ("clock", "initial_state", "idle_state", "program_rom", "events"):
        _check(
            bare_layout.get(key) == packaged_layout.get(key), None, "changed core identity: " + key
        )
    qa, qb = bare_layout.get("registers", {}), packaged_layout.get("registers", {})
    _check(
        qa.keys() == qb.keys()
        and all(
            {k: v for k, v in qa[n].items() if k != "branch"}
            == {k: v for k, v in qb[n].items() if k != "branch"}
            for n in qa
        ),
        None,
        "changed architectural storage",
    )
    base = lvs.Extractor(bare_layout, before)
    a = base.extract()
    padcheck.verify(bare_layout, a)
    shell = lvs.Extractor(packaged_layout, after)
    b = shell.extract()
    padcheck.verify(packaged_layout, b)
    symbols = {}
    _check(
        _logic_ids(a, symbols) == _logic_ids(b, symbols),
        None,
        "output, state or write-enable topology changed",
    )
    surface = padcheck._Surface(packaged_layout)
    routes = {(row["kind"], row["name"]): row for row in meta["routes"]}
    _check(
        len(routes) == len(meta["routes"]) and routes.keys() == pa.keys(),
        None,
        "missing or duplicated package path",
    )
    frame = _frame(shell, meta)
    _check(frame.isdisjoint(before), None, "functional die falsely counted as frame")
    removable = set()
    owned = set()
    used = set()
    delays = []
    for key, row in routes.items():
        old, initial = _point(pa[key]["contact"]), _point(pa[key]["socket"])
        p, socket = _point(pb[key]["contact"]), _point(pb[key]["socket"])
        _check(
            all(
                _point(row[k]) == q
                for k, q in (
                    ("contact", p),
                    ("socket", socket),
                    ("old_contact", old),
                    ("old_socket", initial),
                )
            )
            and row["facing"] == pb[key]["facing"],
            p,
            "pad mapping drift",
        )
        if row["mode"] == "keep":
            _check(
                old == p
                and initial == socket
                and row["delay_rt"] == row["delta_rt"] == 0
                and list(map(_point, row["points"])) == [p, socket],
                p,
                "modified retained contact",
            )
        elif key[0] == "output":
            removable.add(old)
            support = lvs.shift(old, lvs.DOWN)
            if lvs.glass(base.kind(support)):
                removable.add(support)
            _, chain, conductors = output_path(surface, p, socket, row)
            owned.update((*chain, *conductors))
            owned.update(lvs.shift(q, lvs.DOWN) for q in chain if shell.kind(q) == "repeater")
        else:
            _check(row["mode"] == "wall", p, "unverified external input")
            candidates = [(q, v) for q, v in shell.external_links.items() if v["contact"] == p]
            _check(len(candidates) == 1, p, "missing or duplicated control wall")
            reader, link = candidates[0]
            _check(
                link["receiver"] == initial
                and base.kind(reader) == "repeater"
                and reader not in base.locks
                and base.pin(reader) == (old,)
                and base.dirs[reader] == shell.dirs[reader]
                and row["delay_rt"] == link["delay_rt"]
                and row["delta_rt"] == link["delay_rt"] - base.delay[reader],
                reader,
                "package control did not replace the original first stage",
            )
            _check(
                list(map(_point, row["points"]))
                == [
                    link[k]
                    for k in (
                        "contact",
                        "socket",
                        "cap",
                        "source",
                        "head",
                        "observer",
                        "receiver",
                        "destination",
                    )
                ],
                p,
                "incorrect external control waypoints",
            )
            removable.update((old, initial, reader))
            used.add(reader)
            owned.update(
                link[k]
                for k in (
                    "contact",
                    "socket",
                    "cap",
                    "source",
                    "observer",
                    "receiver",
                    "reader",
                    "destination",
                )
            )
            for q in link["path"]:
                owned.update((q, lvs.shift(q, lvs.DOWN), lvs.shift(q, shell.dirs[q])))
            for i in range(1, link["height"] + 1):
                site = lvs.shift(link["observer"], lvs.UP, i)
                owned.add(site)
                owned.update(
                    q for d in lvs.SIDE.values() if lvs.glass(shell.kind(q := lvs.shift(site, d)))
                )
        delays.append(
            dict(kind=key[0], name=key[1], delay_rt=row["delay_rt"], delta_rt=row["delta_rt"])
        )
    _check(used == shell.external_links.keys(), None, "unbound external wall")
    changed = {p for p, v in before.items() if after.get(p) != v}
    added = {p for p, v in after.items() if before.get(p) != v}
    _check(
        changed <= removable, next(iter(changed - removable), None), "non-pad alteration to core"
    )
    _check(
        added <= owned | frame,
        next(iter(added - owned - frame), None),
        "unattributed package device",
    )
    _check(frame.isdisjoint(owned), None, "frame counted twice")
    rom_contacts = _rom(bare_layout, before, after, added)
    _check(
        meta["mask_sites"] == rom_contacts
        and meta["frame_blocks"] == len(frame)
        and meta["functional_blocks"] == len(after) - len(frame),
        None,
        "incorrect package counts",
    )
    _check(
        {(x // 16, z // 16) for x, _, z in before} == {(x // 16, z // 16) for x, _, z in after},
        None,
        "package changes its actual chunk footprint",
    )
    from ..pnr.die_shape import from_layout

    for board, tag in ((bare_layout, "bare"), (packaged_layout, "finished")):
        shape = from_layout(board)
        claim = meta[tag]
        _check(
            all(
                shape[k] == claim[k]
                for k in (
                    "blocks",
                    "size",
                    "volume",
                    "section_balance",
                    "protrusion_ratio",
                    "protruding_blocks",
                    "occupied_ratio",
                    "outline_fill",
                )
            )
            and claim["loaded_chunks"] == len({(x // 16, z // 16) for x, _, z in before}),
            None,
            "misreported physical dimensions or density",
        )
    lo, hi = (tuple(bare_layout[k]) for k in ("low", "high"))
    if "bare_bounds" in meta:
        _check(
            tuple(map(_point, meta["bare_bounds"])) == (lo, hi),
            None,
            "different bare placement envelope",
        )
    clearance = set()
    if not bare_layout.get("distributed_io"):
        for link in shell.external_links.values():
            clearance.update((link["head"], link["source"]))
            for i in range(1, link["height"] + 1):
                origin = lvs.shift(link["observer"], lvs.UP, i)
                clearance.update(
                    q for d in lvs.SIDE.values() if lvs.glass(shell.kind(q := lvs.shift(origin, d)))
                )
    for p in added:
        outside = max(max(a - v, v - b) for a, v, b in zip(lo, p, hi, strict=True))
        _check(
            outside <= 0 or (outside == 1 and p in clearance and p not in frame),
            p,
            "unplanned envelope growth",
        )
    for blockset, layout in ((before, bare_layout), (after, packaged_layout)):
        low = [min(q[i] for q in blockset) for i in range(3)]
        high = [max(q[i] for q in blockset) for i in range(3)]
        _check(
            low == list(layout["low"])
            and high == list(layout["high"])
            and [b - a + 1 for a, b in zip(low, high, strict=True)] == list(layout["size"]),
            None,
            "declared outline differs from material",
        )
    sources = {tuple(r["q"]) for r in qa.values()}
    _check(not sources.intersection(changed), None, "package replaced a true Q contact")
    return dict(
        format="minechip/hybrid-package-audit-1",
        status="PASS",
        bare_sha256=bare_sha,
        packaged_sha256=_hash(packaged_layout),
        pad_y=meta["y"],
        contacts=len(pb),
        frame_blocks=len(frame),
        rom_contacts=rom_contacts,
        commands=len(used),
        paths=delays,
        bare_blocks=len(before),
        packaged_blocks=len(after),
        bare_delay_rt=a.stats["delay_rt"],
        packaged_delay_rt=b.stats["delay_rt"],
        bare_settle_gt=a.stats["settle_gt"],
        packaged_settle_gt=b.stats["settle_gt"],
    )
