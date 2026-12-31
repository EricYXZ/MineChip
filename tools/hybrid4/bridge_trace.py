"""Passive GT witnesses for both registered sides of a synchronous domain bridge.

Only the instrumented cold and observation roles enable the extra Java reader.
An observer receives the input sequence and contact coordinates. It has no
reference answers and cannot operate a device other than the public levers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rededa.export import anvil
from tools.weave3_micro.meter import digest, require, save

from . import cold, lab_io as io, meter
from .bridge_trace_gt import Tracker

__all__ = ["Spec", "Tracker", "observe"]
BUSES = {"packed_a", "packed_i", "bus_x", "bus_t"}
_DIR = dict(north=(0, -1), south=(0, 1), west=(-1, 0), east=(1, 0))


def _holds(board, candidates):
    """Derive latch and side-driver contacts independently of the declared roles."""

    def diode(q):
        name, attrs = anvil._parse(board.blocks.get(q, "air"))
        return name, _DIR.get(attrs.get("facing", "north"))

    result = {}
    for p in candidates:
        kind, (dx, dz) = diode(p)
        require(kind == "repeater", "wrong bridge register material")
        for u, v in ((dz, dx), (-dz, -dx)):
            q = p[0] + u, p[1], p[2] + v
            if diode(q) == ("repeater", (u, v)):
                require(p not in result, "ambiguous lateral register control")
                result[p] = q
    return result


def _adc_outputs(board, sample):
    """Follow each register's rear contact to the real digitizing comparator."""
    found = []
    for p in sample:
        _, props = anvil._parse(board.blocks[p])
        dx, dz = _DIR[props.get("facing", "north")]
        target = (p[0] + dx, p[1], p[2] + dz)
        name, attrs = anvil._parse(board.blocks.get(target, "air"))
        if name == "comparator" and _DIR[attrs.get("facing", "north")] == (dx, dz):
            found.append(target)
            continue
        points = []
        for face, (u, v) in _DIR.items():
            q = (target[0] + u, target[1], target[2] + v)
            kind, attrs = anvil._parse(board.blocks.get(q, "air"))
            if kind == "comparator" and attrs.get("facing", "north") == face:
                points.append(q)
        require(len(points) == 1, f"missing or ambiguous digitizer at {p}")
        found.append(points[0])
    require(len(set(found)) == len(sample), "shared data between ADC outputs")
    return tuple(found)


@dataclass(frozen=True)
class Spec:
    """Ordered low-bit-first register banks and physically disjoint cost regions.

    sample contains X then T. commit contains W, Y, and the nonzero flag.
    The four analog ports are tuples of comparator sites, low nibble first.
    A binary control has no analog ports. Sections group calls by the receiving
    block, not the driver. Unassigned receivers (including air) stay visible.
    """

    sample: tuple
    commit: tuple
    sections: dict
    buses: dict

    def __post_init__(self):
        for key in ("sample", "commit"):
            object.__setattr__(self, key, tuple(map(tuple, getattr(self, key))))
        for key in ("sections", "buses"):
            object.__setattr__(
                self, key, {k: tuple(map(tuple, v)) for k, v in sorted(getattr(self, key).items())}
            )

    @property
    def width(self):
        return len(self.sample) // 2

    def identity(self):
        return dict(
            sample=self.sample, commit=self.commit, sections=self.sections, buses=self.buses
        )

    def manifest(self):
        """Join the public probe indices and section counts without an emitter."""
        return dict(
            format="minechip/bridge-contacts-1",
            sample=self.sample,
            commit=self.commit,
            buses=self.buses,
            call_sections=["unassigned", *self.sections],
            delta_order="zero-based test.txt probe order",
            delta_encoding="index=hex where bits 0..3 are strength and bit 4 is LOCKED",
            sample_point="end of GT",
        )

    def settings(self, board, comparators, locks, mode):
        width = self.width
        require(
            mode in ("cold", "observe")
            and board.group == 5
            and width >= 4
            and width % 4 == 0
            and len(board.inputs) == 2 * width + 3
            and len(board.outputs) == len(self.commit) == 2 * width + 1
            and len(self.sample) == 2 * width,
            "invalid dual-boundary protocol",
        )
        regs = self.sample + self.commit
        held = _holds(board, locks)
        require(
            len(set(regs)) == len(regs)
            and set(regs) == held.keys()
            and set(locks) == set(regs) | set(held.values()),
            "incorrect bridge lock coverage",
        )
        analog = [p for points in self.buses.values() for p in points]
        require(
            not self.buses
            or (
                self.buses.keys() == BUSES
                and all(len(v) == width // 4 for v in self.buses.values())
                and len(set(analog)) == len(analog)
                and set(analog) <= set(comparators)
            ),
            "incomplete or aliased analog ports",
        )
        if analog:
            require(
                set(_adc_outputs(board, self.sample)) <= set(comparators), "unobserved ADC output"
            )
        areas = [p for points in self.sections.values() for p in points]
        require(
            1 <= len(self.sections) <= 256
            and "unassigned" not in self.sections
            and all(
                isinstance(name, str) and name and values for name, values in self.sections.items()
            )
            and len(areas) == len(set(areas))
            and set(areas) <= board.blocks.keys(),
            "overlapping or invalid cost sections",
        )
        return dict(
            format="minechip/level-trace-1",
            mode=mode,
            sections=[[list(q) for q in sorted(s)] for s in self.sections.values()],
            probeCount=len(comparators) + len(locks),
        )


def observe(folder, board, image_at, spec, *, replay=False, limit=io.DEFAULT_LIMIT):
    """One unscored, freshly installed observation of any complete five-phase schedule.

    image_at(0,index,board,drive,held) supplies the offline independent full
    image. No expected value is copied into the observed JVM's test file.
    """
    folder = Path(folder)
    require(
        board.vectors and board.group == 5 and callable(image_at), "missing observation workload"
    )
    board.check(len(board.vectors) // 5)
    current, bounds, air = cold._stage(board, board.vectors)
    cmps, locks = cold._pins(board)
    probes = cmps + locks
    config = io.settings(current, True, limit)
    config["levelTrace"] = spec.settings(board, cmps, locks, "observe")
    snapshot = cold._snapshot(board, current.vectors, None, image_at, 0, cmps, locks)
    sources = io.source(current, probes, air, observe=True)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    header = dict(
        format="minechip/bridge-observation-1",
        base=io.BASE,
        game="Java 26.4",
        scored=False,
        board=io.identity(board),
        trace_sha256=io.sha(spec.identity()),
        trace_manifest=spec.manifest(),
        config=config,
        phases=len(board.vectors),
        vectors_sha256=io.sha(board.vectors),
        probes_sha256=io.sha(probes),
    )
    io.freeze(folder / "header.json", header, replay)
    path = folder / "stage0"
    try:
        if not replay:
            io.capture(path, current, "bridge_observe", sources[1], config, bounds=bounds)
        row = io.validate(
            path, current, "bridge_observe", sources, config, len(cold.chunks(bounds))
        )
        tracker = Tracker(path, current, spec, probes, config)
        observed = meter.audit(
            path,
            current,
            config,
            row["chunks"],
            3,
            0,
            probes,
            air=air,
            snapshot=snapshot,
            blind=True,
            tracker=tracker,
        )
        material, levels = cold._decode(io.read(path / "anvil.json"), bounds)
        launch = io.read(path / "launch.json")
        final, signals = snapshot(len(current.vectors) - 1)
        meter.check_image(material, final, "saved observed bridge")
        require(
            launch["source"] is None
            and levels == {p: signals[p] for p in cmps}
            and cold.state_hash(material, levels) == launch["anvil_crosscheck"],
            "incorrect observed save or signals",
        )
        result = dict(
            **row,
            **observed,
            scored=False,
            header_sha256=digest(folder / "header.json"),
            status="PASS" if row["clean"] else "INVALID",
            final_image_sha256=launch["anvil_crosscheck"],
            saved=launch["saved"],
        )
        require(
            {p.name for p in folder.iterdir() if p.is_dir()} == {"stage0"},
            "extra observation attempt",
        )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            save(
                folder / "failed.json",
                dict(
                    kind=type(exc).__name__,
                    reason=io.public(exc),
                    hashes=io.hashes(path) if path.exists() else {},
                ),
            )
        raise
