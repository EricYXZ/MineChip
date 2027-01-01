"""Post-route coplanar I/O on an existing Weave 3 physical envelope.

`package(layout)` takes a serialized, routed layout.json dictionary. It
returns a second layout with visible contacts on one plane. The unchanged
input remains the bare-die evidence. Its raster, storage and program are
never regenerated. `restore(result)` recovers the exact original layout.

Each `io_package.routes` entry binds two contacts and gives delay in RT.
The delay includes every device from the old socket to an output pad,
including the exposed output diode. Wall delay runs from the moved lever
through the restored comparator. `delta_rt` subtracts the replaced leg.
The independent electrical check is `verify.hybrid_package.audit(bare, result)`.
It must precede sign-off. Physical metrics are reported for the bare and
finished envelopes separately, including actual occupied chunks.

This escape policy requires room for an isolated landing at each moved
input and a free positive-level path at the output shelf. A lamp at the
highest occupied Y can require a one-block wall-head clearance. On a
distributed face flush with Core the final diode and bed can occupy the
next site inside the same chunk. The frame itself never enlarges the
bare envelope or acquires a chunk.
"""

from __future__ import annotations

from hashlib import sha256
from itertools import product
import json

from .. import lvs
from . import die_shape
from .io_package_route import Routing, check, chunk, move

FORMAT = "minechip/io-package-1"
_BEAM = "gray_stained_glass"
_MARK = "cyan_stained_glass"
_CORNER = "light_blue_stained_glass"


def _hash(data):
    return sha256(
        json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        ).encode()
    ).hexdigest()


def _mask(layout):
    """Preserve the complete reprogrammable array, including all air-valued bits."""
    program = layout.get("program_rom") or {}
    if not program:
        return set()
    from .hex_program import contacts

    return {tuple(position) for _, _, position in contacts(program)}


class _Access:
    """The six contact neighbours and the open vertical reflash column."""

    def __init__(self, cells):
        self.near = set(cells)
        self.low = {}
        for p in cells:
            self.near.update(move(p, d) for d in lvs.DIRECTIONS)
            x, y, z = p
            self.low[x, z] = min(y, self.low.get((x, z), y))

    def __contains__(self, p):
        x, y, z = p
        return p in self.near or y >= self.low.get((x, z), 320)


def _bounds(rows):
    it = iter(rows)
    lo = list(next(it)[:3])
    hi = lo.copy()
    for row in it:
        for j in range(3):
            if row[j] < lo[j]:
                lo[j] = row[j]
            if row[j] > hi[j]:
                hi[j] = row[j]
    return lo, hi, [b - a + 1 for a, b in zip(lo, hi, strict=True)]


def measure(layout):
    """Report the physical envelope and actual occupied chunks, with no scene padding."""
    shape = die_shape.from_layout(layout)
    return {
        k: shape[k]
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
    } | dict(loaded_chunks=len({(r[0] // 16, r[2] // 16) for r in layout["blocks"]}))


def _marked_beams(r, sites, cells):
    """Keep each edge legible, with open spans and a socket maintenance bay."""
    low, high = r.low, r.high
    window = None
    if cells:
        # The contact plane can extend one step beyond the structural
        # beam. Locate the access bay on the actual functional envelope
        # and keep its full projection open on the recessed rail too.
        lo, hi = getattr(r, "functional_limits", (low, high))
        _, dim, side = min(
            (min(abs(p[i] - value) for p in cells), i, value)
            for i in (0, 2) for value in (lo[i], hi[i])
        )
        rail = low[dim] if side == lo[dim] else high[dim]
        along = 2 - dim
        a = max(lo[along] + 3, min(p[along] for p in cells) - 1)
        b = min(hi[along] - 3, max(p[along] for p in cells) + 1)
        if a <= b:
            window = dict(axis=dim, plane=side, start=a, end=b, y=hi[1], contacts=len(cells))
    marked = {}
    for p, material in sites.items():
        if window and p[1] == high[1] and p[dim] == rail:
            if a <= p[along] <= b:
                continue
            if p[along] in (a - 1, b + 1):
                marked[p] = _CORNER
                continue
        free_axes = [i for i in range(3) if p[i] not in (low[i], high[i])]
        if len(free_axes) == 1:
            i, = free_axes
            j = p[i] - low[i]
            if min(j, high[i] - p[i]) >= 3 and j % 8 not in (0, 1, 7):
                continue
        marked[p] = material
    # An empty corner ticket is a real open notch. Fold its corner post
    # along the nearest occupied edge and join both rails inside the hull.
    for x, z in product((low[0], high[0]), (low[2], high[2])):
        if chunk((x, 0, z)) in r.tickets:
            continue
        xs = [k for k in range(low[0], high[0] + 1) if chunk((k, 0, z)) in r.tickets]
        zs = [k for k in range(low[2], high[2] + 1) if chunk((x, 0, k)) in r.tickets]
        if not xs or not zs:
            continue
        u = min(xs, key=lambda k: abs(x - k))
        v = min(zs, key=lambda k: abs(z - k))
        col = (x, v) if abs(z - v) <= abs(x - u) else (u, z)
        for y in range(low[1], high[1] + 1):
            j = y - low[1]
            if min(j, high[1] - y) < 3 or j % 8 in (0, 1, 7):
                marked[col[0], y, col[1]] = _CORNER if j % 16 == 0 else _BEAM
        for y in (low[1], high[1]):
            for start, end, i in ((x, u, 0), (z, v, 2)):
                for k in range(min(start, end), max(start, end) + 1):
                    dist = min(abs(start - k), abs(end - k))
                    if dist < 2 or abs(k - start) % 8 in (0, 1, 7):
                        p = (k, y, v) if i == 0 else (u, y, k)
                        marked[p] = _CORNER if dist < 2 else _BEAM
    return marked, window


def _frame(r, *, marked=False, cells=()):
    """Use only the twelve boundary lines, with short graduation marks at corners."""
    # Follow the authoritative unwrapped envelope. A missing perimeter
    # chunk is a deliberate opening, never a reason to add a new ticket.
    bounds = list(zip(r.low, r.high, strict=True))
    sites = {}
    for dim in range(3):
        axes = [i for i in range(3) if i != dim]
        for anchor in product(*(bounds[i] for i in axes)):
            p = [0, 0, 0]
            for k, v in zip(axes, anchor, strict=True):
                p[k] = v
            for h in range(r.low[dim], r.high[dim] + 1):
                p[dim] = h
                dist = min(h - r.low[dim], r.high[dim] - h)
                material = _CORNER if dist < 3 else _MARK if (h - r.low[dim]) % 16 == 0 else _BEAM
                sites[tuple(p)] = material
                if dim == 1 and dist >= 4 and (h - r.low[dim]) % 16 == 0:
                    for k in axes:
                        near = p.copy()
                        near[k] += 1 if near[k] == r.low[k] else -1
                        sites[tuple(near)] = _MARK
    if marked:
        sites, r.service_window = _marked_beams(r, sites, cells)
    pins = {tuple(d["contact"]) for d in r.pads}
    frame = []
    occupied = getattr(r, "occupied_sections", None)
    for p, material in sorted(sites.items()):
        if occupied is not None and tuple(v // 16 for v in p) not in occupied:
            continue
        if not r.free(p) or p in pins or p in r.removed:
            continue
        if any(move(p, d) in pins for d in lvs.DIRECTIONS):
            continue
        if any(
            r.b.get(move(p, d), "air").partition("[")[0]
            in (lvs.WALL, lvs.TRAP, lvs.BULB, "observer", lvs.RAIL)
            for d in lvs.DIRECTIONS
        ):
            continue
        if r.b.get(move(p, lvs.UP), "air").partition("[")[0] in lvs.DIODES:
            continue
        r.add(p, material, "package_frame")
        frame.append(list(p))
    check(frame, "no safe frame sites inside existing chunks")
    return frame


def package(layout, *, trim=None, phase=False):
    """Return a separate packaged board without modifying the caller's bare geometry."""
    check(
        "io_package" not in layout
        and layout.get("format") == "weave/3"
        and layout.get("pads")
        and isinstance(layout.get("blocks"), list),
        "expected an unpackaged Weave layout with physical terminals",
    )
    check(
        _bounds(layout["blocks"])
        == (list(layout["low"]), list(layout["high"]), list(layout["size"])),
        "bare geometry disagrees with its declared extents",
    )
    cells = _mask(layout)
    from . import io_package_trim

    r = Routing(layout, _Access(cells))
    shortened = trim is not False and io_package_trim.apply(r)
    if not shortened:
        check(trim is not True, "no isolated, shrinkable input/output hull")
        try:
            r.run()
        except ValueError as first:
            if layout.get("distributed_io"):
                trial = r.turn_bank()
                if trial is None:
                    raise
                if phase:
                    from .io_package_turn import improve

                    trial = improve(trial)
                r = trial
            else:
                from .io_package_shelf import turn_crowded_face

                for height in range(r.y, r.high[1] + 1):
                    trial = Routing(layout, r.protected, height=height)
                    try:
                        if height == r.y and not turn_crowded_face(trial):
                            continue
                        trial.run()
                    except ValueError:
                        continue
                    r = trial
                    break
                else:
                    raise first
    result = _finish(layout, r, cells, shortened)
    if shortened and phase:
        from .io_package_phase import improve

        return improve(layout, result)
    return result


def _finish(layout, r, cells, shortened):
    """Frame and serialize the completed functional routing in its world phase."""
    active_bounds = _bounds(r.b.keys())
    compact = hasattr(r, "occupied_sections")
    if compact:
        r.functional_limits = active_bounds[:2]
    frame = _frame(r, marked=shortened or compact, cells=cells)
    rows = []
    removed = []
    for j, row in enumerate(layout["blocks"]):
        if tuple(row[:3]) in r.removed:
            removed.append([j, row])
        else:
            rows.append(row)
    rows.extend(r.changed[p] for p in sorted(r.changed))
    check(len(rows) == len(r.b), "duplicate package block")
    result = dict(
        layout,
        blocks=rows,
        pads=r.pads,
        inputs=dict(layout["inputs"]),
        outputs=dict(layout["outputs"]),
        registers=dict(layout["registers"]),
    )
    old = {"inputs": layout["inputs"], "outputs": layout["outputs"], "pads": layout["pads"]}
    if layout.get("oscillator"):
        result["oscillator"] = dict(layout["oscillator"])
        old["oscillator"] = layout["oscillator"]
    for pad in r.pads:
        name, kind, p = pad["name"], pad["kind"], pad["contact"]
        if kind == "output":
            result["outputs"][name] = p
        elif kind != "run":
            result["inputs"][name] = p
        if kind in ("run", "clock") and result.get("oscillator"):
            result["oscillator"][kind] = p
    for name, branch in r.branches.items():
        result["registers"][name] = dict(layout["registers"][name], branch=branch)
    before = {name: layout["registers"][name] for name in r.branches}
    undo = dict(header=old, registers=before, removed=removed, appended=len(r.changed))
    lo,hi,size=_bounds(rows)
    check((lo,hi,size)==active_bounds,"frame enlarged the functional package")
    geometry={}
    if getattr(r, "service_window", None):
        geometry["service_window"] = r.service_window
    if (lo,hi)!=(list(layout["low"]),list(layout["high"])):
        geometry["bare_bounds"]=[list(layout["low"]),list(layout["high"])]
        old.update({k:layout[k] for k in ("low","high","size","die") if k in layout})
        result.update(low=lo,high=hi,size=size)
        if "die" in layout:
            result["die"]=dict(low=lo,high=hi)
    if "display" in layout:
        from ..export import showcase

        # Passive labels and camera positions follow the *new* switch faces.
        # Keep the complete original exhibition in the reversible header.
        keys = ("spawn", "yaw", "pitch", "display")
        old.update({k: layout[k] for k in keys})
        scene = showcase.design(result)
        result.update(spawn=scene["spawn"], yaw=scene["yaw"], pitch=scene["pitch"],
                      display=scene["stats"])
    bare = measure(layout)
    finished = measure(result)
    check(
        {chunk(p) for p in r.b} == r.tickets, "frame changes the functional loading footprint"
    )
    result["io_package"] = dict(
        format=FORMAT,
        y=r.y,
        links=r.links,
        routes=r.routes,
        frame=frame,
        bare_sha256=_hash(layout),
        bare=bare,
        finished=finished,
        frame_blocks=len(frame),
        functional_blocks=len(rows) - len(frame),
        mask_sites=len(cells),
        undo=undo,
        **geometry,
    )
    return result


def restore(layout):
    """Recover and authenticate the precise original record order and pad locations."""
    info = layout.get("io_package") or {}
    check(info.get("format") == FORMAT, "unknown pad package")
    undo = info["undo"]
    n = undo["appended"]
    check(type(n) is int and 0 < n < len(layout["blocks"]), "invalid package length")
    result = layout.copy()
    del result["io_package"]
    result.update(undo["header"])
    result["registers"] = {**layout["registers"], **undo["registers"]}
    rows = iter(layout["blocks"][:-n])
    old = dict(undo["removed"])
    total = len(layout["blocks"]) - n + len(old)
    check(
        len(old) == len(undo["removed"]) and all(type(i) is int and 0 <= i < total for i in old),
        "invalid bare block positions",
    )
    result["blocks"] = [old[i] if i in old else next(rows) for i in range(total)]
    if "phase" in info:
        from .io_package_phase import FORMAT as PHASE_FORMAT, translate

        phase = info["phase"]
        dx, dy, dz = phase["offset"]
        check(
            phase["format"] == PHASE_FORMAT
            and type(dx) is type(dy) is type(dz) is int
            and dy == 0 and 0 < max(abs(dx), abs(dz)) < 16,
            "unsupported phase transform",
        )
        result = translate(result, -dx, -dz)
    check(_hash(result) == info["bare_sha256"], "restored die hash mismatch")
    return result
