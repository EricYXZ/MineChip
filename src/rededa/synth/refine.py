"""Two-plane warm-start routing and shrink continuation.

Repeated moves jointly choose a track and a hand-off point. The native
solver and all intermediate records are independently checked in Python.
"""
from __future__ import annotations

import subprocess
import time
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from minechip.paths import ROOT
from .toolchain import compile_helper
from .. import negotiated
from .packing import Span


@dataclass(frozen=True)
class Pass:
    """A continuation step, with iteration budget and local move controls."""

    nx: int
    nz: int
    seed: int
    rounds: int
    escape: int = 1
    peer_penalty: int = 4
    remap: int = 0
    heat: int = 18
    quiet_skip: int = 17
    exchange_radius: int = 0
    history_divisor: int = 7
    reheat_period: int = 11


def build_native(directory):
    """Compile the local helper once. The child algorithm is single-threaded."""
    return compile_helper("compact", directory)


def rescale(p, step):
    """Fit the register bank on the new grid and project the previous routes."""
    nx, nz = step.nx, step.nz
    ox, oz = p.grid

    def project(value, new, old):
        if step.remap == 1:
            return min(new - 1, value)
        if step.remap == 2:
            return max(0, min(new - 1, value - (old - new) // 2))
        return round(value * (new - 1) / (old - 1))

    def bank(values, size, pitch):
        slack = size - len(values) * pitch
        if slack < 0:
            raise negotiated.Congested("register bank does not fit")
        return {
            x: pitch * i + round(slack * i / max(1, len(values) - 1))
            for i, x in enumerate(sorted(values))
        }

    for k, x in p.coord.items():
        p.coord[k] = project(x, nx, ox) if k[0] % 2 else project(x, nz, oz)
    # External pads and the one-column tree have prescribed leaf positions.
    # A folded register matrix can instead be redistributed to fit the die.
    if getattr(p, "front", False):
        if any(x // 2 + 4 > nx or z // 2 + 2 > nz for x, z in p.sites.values()) or any(
            x >= (nx if k[0] % 2 else nz) for k, x in p.fixed.items()
        ):
            raise negotiated.Congested("front clock bank or pad outside target")
        p.coord.update(p.fixed)
        p.grid = (nx, nz)
        return
    xs = bank({x // 2 for x, z in p.sites.values()}, nx, 4)
    zs = bank({z // 2 for x, z in p.sites.values()}, nz, 2)
    for name, (x, z) in p.sites.items():
        i, j = xs[x // 2], zs[z // 2]
        a, b = (0, p.plan.c.state[name]), (p.plan.depth, p.plan.c.next[name])
        p.sites[name] = (2 * i, 2 * j)
        p.left[a] = i + 2
        p.left[b] = i
        p.fixed[a] = p.coord[a] = p.fixed[b] = p.coord[b] = j
    if getattr(p, 'lamp_panel', None):
        from ..pnr.pixel_panel import switch_sites
        switch_sites(p, nx, nz)
        p.coord.update(p.fixed)
    p.grid = (nx, nz)


def encode(p, step, limits=None):
    """Pass only the logical dependencies, constraints and initial lane order."""
    nx, nz = p.grid
    records = [
        (
            len(p.keys),
            nx,
            nz,
            p.plan.depth,
            step.rounds,
            step.seed,
            0,
            1,
            step.peer_penalty,
            step.heat,
            step.quiet_skip,
            step.exchange_radius,
            step.history_divisor,
            step.reheat_period,
        )
    ]
    for k in p.keys:
        d, n = k
        gate = p.plan.rows[d][n]
        args = [p.table[t] for t in p.sources[k]]
        low = 0
        high = (nx if d % 2 else nz) - 1
        if step.escape:
            for t in p.neighbors(k):
                if t in p.left:
                    low = max(low, p.left[t] - step.escape)
                    high = min(high, p.left[t] + step.escape)
        if limits and k in limits:
            a, b = limits[k]
            low = max(a, low)
            high = min(b, high)
        if low > high:
            raise negotiated.Congested(f"landing windows do not meet at {k}")
        records.append(
            (
                d,
                p.fixed.get(k, -1),
                p.left.get(k, -1),
                int(bool(gate and gate.inv)),
                p.coord[k],
                low,
                high,
                len(args),
                *args,
            )
        )
    return ("\n".join(" ".join(map(str, r)) for r in records) + "\n").encode("ascii")


def decode(p, stdout):
    """Rebuild each conductor independently and check torch order and polarity."""
    lines = stdout.splitlines()
    p.collisions, p.length, _ = map(int, lines[0].split())
    routes = [tuple(map(int, line.split())) for line in lines[1:]]
    p.coord = {k: row[0] for k, row in zip(p.keys, routes, strict=True)}
    p.spans = {}
    p.turn = {}
    nx, nz = p.grid
    for k, (slot, t, bend) in zip(p.keys, routes, strict=True):
        d, n = k
        size, transverse = (nx, nz) if d % 2 else (nz, nx)
        if slot < 0 or slot >= size or slot != p.fixed.get(k, slot):
            raise ValueError(f"invalid lane or moved register terminal at {k}")
        if not d:
            p.spans[k] = p.span(k)
            continue
        if bend == 2:
            raise negotiated.Congested(f"no free torch exit at {k}")
        if abs(bend) > 1 or t < 0 or t >= transverse:
            raise ValueError(f"invalid launch at {k}")
        if bool(bend) != bool(p.plan.rows[d][n].inv):
            raise ValueError(f"polarity changed at {k}")
        contacts = [p.coord[v] for v in p.neighbors(k)] + [t]
        if k in p.left:
            contacts.append(p.left[k])
        if bend:
            if any(bend * (t - p.coord[v]) < 1 for v in p.sources[k]):
                raise ValueError(f"launch crosses collector at {k}")
            p.turn[k] = bend
        p.spans[k] = Span(min(contacts), max(contacts), t - bend, t)
    p.place_unused()
    if p.collisions == 0:
        p.validate()


def compact(p, directory: Path, stages, *, progress=None, allow_congested=False, limits=None):
    """Run a schedule in place. Conflicted output requires explicit opt-in."""
    directory = Path(directory).resolve()
    cmd = build_native(directory)
    for j, step in enumerate(stages, 1):
        start = time.perf_counter()
        rescale(p, step)
        child = subprocess.run(
            cmd,
            cwd=directory,
            input=encode(p, step, limits),
            check=True,
            capture_output=True,
            timeout=240,
        )
        decode(p, child.stdout)
        if progress is not None:
            progress(j, step, p, time.perf_counter() - start)
    if p.collisions:
        if allow_congested:
            return p
        raise negotiated.Congested(
            f"unresolved incidences after continuation: {p.collisions}"
        )
    p.validate()
    return p


def refine(
    pack,
    target=None,
    *,
    directory=None,
    seed=17,
    rounds=600,
    attempts=3,
    escape=None,
    allow_congested=False,
):
    """Return a fresh Packed object; the caller's geometry is never mutated.

    An unresolved result is available only for an explicit follow-up legalizer.
    On an unchanged grid a legal incumbent competes with every new result.
    For a large shrink, reserve some passes for intermediate warm starts.
    """
    nx, nz = pack.grid if target is None else target
    if any(type(v) is not int or not 2 <= v <= 512 for v in (nx, nz)):
        raise ValueError("target must have two track counts in 2..512")
    if type(attempts) is not int or attempts < 1 or not 1 <= rounds <= 50000:
        raise ValueError("positive attempts and 1..50000 rounds required")
    if escape is None:
        escape = getattr(pack, "escape", 1)
    if escape < 0:
        raise ValueError("escape must be nonnegative")
    directory = Path(directory) if directory else ROOT / "build/bin"
    ox, oz = pack.grid

    def score(p):
        (x, z), length = p.estimate()
        if p.sites:
            x = max(x, max(a for a, b in p.sites.values()) + 8)
            z = max(z, max(b for a, b in p.sites.values()) + 4)
        return p.collisions, x * z, length

    best = None
    if (nx, nz) == pack.grid:
        # A previous SAT pass may have legalized the geometry without
        # overwriting the initial negotiation diagnostic.
        try:
            pack.validate()
        except ValueError:
            pass
        else:
            best = deepcopy(pack)
            best.collisions = 0
    candidate = deepcopy(pack)
    hops = min(attempts, 1 + max(abs(nx - ox), abs(nz - oz)) // 4)
    for j in range(attempts):
        fraction = min(1, (j + 1) / hops)
        x = round(ox + (nx - ox) * fraction)
        z = round(oz + (nz - oz) * fraction)
        retry = j % 3
        step = Pass(
            x,
            z,
            (seed + 65537 * j) & 0x7FFFFFFF,
            rounds,
            escape,
            (1, 4, 2)[retry],
            retry,
            (18, 8, 18)[retry],
            (17, 25, 17)[retry],
            (6, 8, 11)[retry],
            (14, 9, 12)[retry],
            (9, 15, 11)[retry],
        )
        compact(candidate, directory, (step,), allow_congested=True)
        candidate.escape = escape
        if (x, z) == (nx, nz):
            if best is None or score(candidate) < score(best):
                best = deepcopy(candidate)
            if best.collisions == 0:
                break
    if best is None or (best.collisions and not allow_congested):
        raise negotiated.Congested(
            f"unresolved target {nx}x{nz} after {attempts} passes"
        )
    return best
