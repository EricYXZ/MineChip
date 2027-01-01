"""Stop-loss review for the commissioned native voltage files.

Use screen once to freeze a portable set of the signed original controls,
their replacement installations and their unscored Java observations. The
comparison independently reconciles corrected lamp events, raw device
streams and the topology bounds. A favorable screen permits only further
qualification. It does not launch Java or issue a timing or admission pass.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import array_qualification_bounds as causal, array_qualification_wave as wave
from . import async_decode_lab as retimed, byte_lab_arm as commissioned
from . import byte_lab_vectors as byte, byte_rf_observe as files, lab_io as io

FORMAT = "minechip/array-qualification-screen-1"


def _inputs(root, kind):
    require(kind in ("byte", "file"), "unknown array contract")
    result = dict(retimed=root / "async-decode" / (kind + "-01"))
    if kind == "byte":
        lab = root / "byte-lab-dev"
        result.update(
            voltage=lab / "cold-read-B-02",
            original_a=lab / "cold-read-A-01",
            original_b=lab / "cold-read-B-01",
            paired=lab / "direct-01",
        )
    else:
        result["voltage"] = root / "rf-lab/observe-plan-01"
    return result


def _legacy(inputs, kind):
    """Preserve adverse trials separately from the repaired pair."""
    a = inputs / "original_a" if kind == "byte" else inputs / "voltage/A"
    record = io.read(a / "result.json")
    require(
        record["status"] == "REJECT"
        and record["scored"] is False
        and record["take"]["hashes"] == io.hashes(a / "raw")
        and record["take"]["physical"]["extra"].get("output", 0) > 0,
        "missing original binary control hazard",
    )
    result = dict(
        binary=dict(
            status="REJECT",
            receipt_sha256=digest(a / "result.json"),
            raw_extra=record["take"]["physical"]["extra"],
            extra_lamp_pairs=record["take"]["all_extra_edge_pairs"],
        )
    )
    if kind == "byte":
        b = inputs / "original_b"
        failed = io.read(b / "failed.json")
        require(
            failed["original"] == io.hashes(b / "raw")
            and failed["reason"] == "lost output state on cold startup"
            and not (b / "result.json").exists(),
            "missing original reference-order failure",
        )
        result["voltage"] = dict(
            status="FAILED", reason=failed["reason"], receipt_sha256=digest(b / "failed.json")
        )
        reference = inputs / "paired"
        selection = io.read(reference / "selection.json")
        require(
            selection["screen"]["rejected"]["receipt"]["status"] == "REJECT"
            and selection["screen"]["aligned"]["receipt"]["status"] == "DEFER"
            and all(
                digest(reference / "selection.json") == digest(path / "selection.json")
                for path in (a, b, inputs / "voltage/contract", inputs / "retimed/source")
            ),
            "the byte exposures do not share the original signed contract",
        )
        result["original_dac"] = selection["screen"]["rejected"]
    return result


def setup(inputs, kind):
    """Return fresh objects whose fixture.late equals the actual signed installation."""
    a = inputs / "retimed"
    b = inputs / "voltage"
    data = retimed._setup(a, a / "observation", True)
    candidate, phases, current, box, air, config, _, view, _ = data
    if kind == "byte":
        other = commissioned._setup(b, None, True)
        payload = byte.apply(byte.operations())
        payload.append(byte.park(payload[-1].words))
    else:
        other = files._setup(b, "B", replay=True)
        require(
            io.read(a / "source/plan.json") == io.read(b / "plan.json"),
            "the native masters were not bound to the same signed pairing",
        )
        payload = phases[1:-1]
    voltage, actual, staged, area, cover, settings, *_ = other
    voltage.fixture = replace(voltage.fixture, late=list(staged.late))
    require(
        candidate.side == "A"
        and voltage.side == "B"
        and candidate.width == voltage.width
        and candidate.depth == voltage.depth
        and len(candidate.inputs) == len(voltage.inputs)
        and len(candidate.outputs) == len(voltage.outputs) == candidate.width
        and [p.pins for p in phases] == [p.pins for p in actual]
        and candidate.fixture.period_gt == voltage.fixture.period_gt
        and {k: v for k, v in config.items() if k != "levelTrace"}
        == {k: v for k, v in settings.items() if k != "levelTrace"},
        "mismatched physical contracts, pins, windows or signed observation sequence",
    )
    return (
        (
            (candidate, phases, current, box, air, config),
            (voltage, actual, staged, area, cover, settings),
        ),
        tuple(payload),
        view,
    )


def _review(inputs, kind):
    legacy = _legacy(inputs, kind)
    setups, payload, view = setup(inputs, kind)
    n = (len(payload) - 1) // 2
    require(
        n == (len(byte.operations()) if kind == "byte" else 127)
        and not payload[-1].rising
        and payload[-1].drive == "0" * len(payload[-1].drive),
        "abbreviated workload or missing terminal hold",
    )
    original = inputs / "retimed"
    voltage = inputs / "voltage"
    signed_b = voltage if kind == "byte" else voltage / "B"
    bounds_a = causal.binary(view, io.read(original / "delay.json"))
    bounds_b = causal.voltage(setups[1][0], kind, payload)
    plans = {}
    for config, directory, events in zip(
        setups,
        (original / "observation", signed_b),
        (original, inputs / "paired" if kind == "byte" else voltage),
        strict=True,
    ):
        board, phases, *_ = config
        physical, frames, starts = wave.observed(directory, *config, kind)
        models = []
        prefix = []
        for rev in (False, True):
            trace, raw = wave.model(board, events, kind, payload, rev)
            models.append(trace)
            prefix.append(wave.common(phases, frames, payload, raw, starts))
        require(
            models[0]["corrected_events_sha256"] == models[1]["corrected_events_sha256"]
            and models[0]["worst"] == models[1]["worst"]
            and prefix[0] == prefix[1],
            "opposite event orders disagree at a physical output",
        )
        require(
            prefix[0]["operations"] >= (board.depth if kind == "byte" else n),
            "insufficient shared input sequence",
        )
        plans[board.side] = dict(
            java=physical,
            ordered_network=models,
            common_prefix=prefix[0],
            logical_width=board.width,
            depth=board.depth,
            pins=len(board.inputs),
        )
        print(
            kind,
            board.side,
            "Java",
            physical["worst"],
            "model",
            models[0]["worst"],
            "same first",
            prefix[0],
            flush=True,
        )
    a, b = plans["A"], plans["B"]
    require(
        b["ordered_network"][0]["worst"]["rise"]["rt"] >= bounds_b["rise_lower_rt"],
        "raw event stream contradicts the physical propagation lower bound",
    )
    verdict = causal.ruling(bounds_a, bounds_b, a["common_prefix"], b["common_prefix"], n)
    return dict(
        format=FORMAT,
        kind=kind,
        base=io.BASE,
        game="Java 26.4",
        status=verdict["status"],
        admission="DEFER",
        scored=False,
        verdict=verdict,
        negative_controls=legacy,
        aperture_bounds=dict(A=bounds_a, B=bounds_b),
        observations=plans,
        operations=n,
        payload_sha256=io.sha([p.pins for p in payload]),
        complete_hardware_workload=verdict["common_operations"] == n,
        measured_wall_time_comparison=False,
        cold_loads=0,
        abba_groups=0,
    )


def run(folder, source=None, kind=None, *, replay=False):
    folder = Path(folder)
    inputs = folder / "inputs"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        if replay:
            kind = io.read(folder / "inputs.json")["kind"]
        else:
            for role, origin in _inputs(Path(source), kind).items():
                files._copy(origin, inputs / role)
        require(
            {p.name for p in inputs.iterdir()} == _inputs(Path("."), kind).keys(),
            "unreported source directory or missing negative trial",
        )
        manifests = files._files(inputs)
        require(
            all(k.endswith((".json", ".csv", ".txt", ".bin.gz", ".trace")) for k in manifests),
            "unrecognized portable input or runnable world",
        )
        io.freeze(folder / "inputs.json", dict(format=FORMAT, kind=kind, files=manifests), replay)
        report = _review(inputs, kind)
        report["inputs_sha256"] = digest(folder / "inputs.json")
        return io.freeze(folder / "result.json", report, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failed.json",
                dict(
                    format=FORMAT,
                    status="FAILED",
                    scored=False,
                    admission="DEFER",
                    kind=type(exc).__name__,
                    reason=io.public(exc),
                    manifest=digest(folder / "inputs.json")
                    if (folder / "inputs.json").is_file()
                    else None,
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("screen")
    start.add_argument("folder", type=Path)
    start.add_argument("source", type=Path)
    start.add_argument("kind", choices=["byte", "file"])
    actions.add_parser("replay").add_argument("folder", type=Path)
    args = parser.parse_args()
    report = run(
        args.folder,
        getattr(args, "source", None),
        getattr(args, "kind", None),
        replay=args.action == "replay",
    )
    print(report["status"], report["verdict"], flush=True)


if __name__ == "__main__":
    main()
