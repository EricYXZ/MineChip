"""Electrical and geometric checks for a rigidly re-phased coplanar package."""

from __future__ import annotations

from . import lvs
from .hybrid_package import _blocks, _check, _hash, _point, _ports


def _offset(phase):
    _check(
        isinstance(phase, dict) and phase.get("format") == "minechip/io-phase-1",
        None, "unknown world placement transform",
    )
    dx, dy, dz = _point(phase.get("offset"))
    _check(dy == 0 and 0 < max(abs(dx), abs(dz)) < 16, None, "not a horizontal chunk phase")
    return dx, dz


def _chunk(p):
    return p[0] // 16, p[2] // 16


def _program(rom):
    """Read every physical terminal, including editable strength contacts."""
    if not rom:
        return ()
    if rom.get("hex"):
        from ..pnr.hex_program import contacts
    else:
        from .socket_proof import mask_positions as contacts
    site = [
        tuple(q) for k in ("inputs", "outputs", "address_probes", "data_probes", "rails")
        for q in rom[k]
    ]
    site.extend(tuple(q) for _, _, q in contacts(rom))
    for lane in rom.get("hex", {}).get("channels", ()):
        site.extend(map(tuple, (lane["bus"], *lane["adc"], *lane["out"])))
        site.extend(tuple(row[k]) for row in lane["rows"] for k in ("select", "mask", "hi", "lo"))
    return tuple(site)


def move(bare, packaged):
    """Use the coordinate codec only after checking its round-trip and every site."""
    from ..pnr.io_package_phase import translate

    dx, dz = _offset(packaged["io_package"]["phase"])
    moved = translate(bare, dx, dz)

    def forward(p):
        return p[0] + dx, p[1], p[2] + dz

    old, shifted = _blocks(bare), _blocks(moved)
    _check(
        len(old) == len(shifted)
        and all(shifted.get(forward(q)) == state for q, state in old.items())
        and {key: forward(q) for key, q in _ports(bare).items()} == _ports(moved),
        None, "not one rigid electrical translation",
    )
    for key in ("low", "high"):
        _check(forward(bare[key]) == _point(moved[key]), None, "different die depth or outline")
    before = _program(bare.get("program_rom"))
    after = _program(moved.get("program_rom"))
    _check(
        tuple(map(forward, before)) == after,
        None, "firmware edit positions, selectors or ADC terminals moved independently",
    )
    for key in ("cells", "vias", "core", "bank_clock"):
        _check(moved.get(key) == packaged.get(key), None, "nonrigid internal " + key)
    for key in ("root", "control", "feedback"):
        _check(
            forward(bare["oscillator"][key]) == _point(packaged["oscillator"][key]),
            None, "moved or reassigned internal ring contact",
        )
    _check(
        bare["oscillator"]["period_gt"] == packaged["oscillator"]["period_gt"]
        and _hash(translate(moved, -dx, -dz)) == _hash(bare),
        None, "clock changed or noninvertible substrate transform",
    )
    return moved


def _functional(packaged, dx, dz):
    frame = {_point(p) for p in packaged["io_package"]["frame"]}
    return sorted(
        [x - dx, y, z - dz, raw]
        for (x, y, z), raw in _blocks(packaged).items() if (x, y, z) not in frame
    )


def witness(previous, packaged):
    """Optional direct comparison with an independently retained unshifted package."""
    old, meta = previous["io_package"], packaged["io_package"]
    dx, dz = _offset(meta["phase"])
    reference = _functional(previous, 0, 0)
    _check(
        "phase" not in old and meta["bare_sha256"] == old["bare_sha256"]
        and _functional(packaged, dx, dz) == reference
        and _hash(reference) == meta["phase"]["functional_sha256"],
        None, "functional placement differs from the retained unshifted package",
    )
    return dict(status="PASS", functional_blocks=len(reference), sha256=_hash(reference))


def audit(shell, frame, original, trimmed):
    """Count both axial electrode crossings on the live physical clock subset."""
    phase = shell.layout["io_package"]["phase"]
    dx, dz = _offset(phase)
    _check(trimmed, None, "phase search requires verified private lead removal")
    previous = _functional(shell.layout, dx, dz)
    before = {_chunk(p) for p in previous}
    after = {_chunk(p) for p in shell.b if p not in frame}
    _check(
        before <= original and after < original and len(after) < len(before)
        and type(phase["before"]) is type(phase["after"]) is int
        and phase["before"] == len(before) and phase["after"] == len(after)
        and _hash(previous) == phase["functional_sha256"],
        None, "changed functional blocks, unverified loaded chunks or non-improving phase",
    )
    clock = set(shell.clocks) | getattr(shell, "idle_ring", {}).keys()
    clocks, devices = [0, 0], [0, 0]
    for q, direction in shell.dirs.items():
        if shell.kind(q) not in lvs.DIODES:
            continue
        for i, point in enumerate(((q[0] - dx, q[1], q[2] - dz), q)):
            for sign in (-1, 1):
                if _chunk(point) != _chunk(lvs.shift(point, direction, sign)):
                    devices[i] += 1
                    clocks[i] += int(q in clock)
    _check(
        phase["clock_crossings"] == clocks and phase["device_crossings"] == devices
        and all(type(v) is int for key in ("clock_crossings", "device_crossings") for v in phase[key]),
        None, "different physical diode crossings",
    )
    return dict(
        offset=[dx, 0, dz], before=len(before), after=len(after),
        clock_crossings=clocks, device_crossings=devices, functional_sha256=_hash(previous),
    )
