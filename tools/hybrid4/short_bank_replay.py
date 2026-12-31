"""Read-only entry point for isolated memory studies and retained failures.

Pass one archived directory or its study.json, receipt.json or summary.json.
All inputs are inside that directory. The waveform replay starts at the
archived physical source contacts and does not require the original CPU.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from .bank_guard_study import _file, _json
from .short_bank_proof import check

_HEADERS = {
    "study.json": "minechip/staggered-array-study-1",
    "receipt.json": "minechip/short-bank-install-1",
    "summary.json": "minechip/physical-address-screen-1",
}


def _read(path):
    raw = path.read_bytes()
    result = json.loads(raw)
    check(raw == _json(result), "noncanonical or duplicate archived JSON: " + path.name)
    return result


def _inventory(root):
    names = {}
    for path in sorted(root.rglob("*")):
        check(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)(),
              "redirected evidence")
        if path.is_dir():
            continue
        check(path.is_file(), "unreadable proof artifact")
        names[path.relative_to(root).as_posix()] = sha256(path.read_bytes()).hexdigest()
    return names


def _study(root, report):
    from . import short_bank_study

    recipe = report["recipe"]
    check(recipe["q_y"] == 40 and 8 <= len(recipe["rows"]) <= 32
          and 8 <= recipe["width"] <= 256 and 1 <= recipe["count"] <= 256,
          "invalid or excessive study recipe")
    result = short_bank_study.run(
        root, recipe["rows"], recipe["width"], packed=recipe["packed"], align=recipe["align"],
        count=recipe["count"], pad=recipe["clock_pad_rt"], seed=recipe["seed"],
        taps=tuple(recipe["read_taps"]), replay=True, full=recipe["full"], negative=recipe["negative"],
        shared=recipe.get("shared", False), share_data=recipe.get("share_data", False),
    )
    proof = result["proof"]
    new, old = result["proposed_events"], result["baseline_events"]
    check(proof["status"] == "PROVED", "missing independent output proof")
    if recipe["negative"]:
        check(result["crossfeed"]["result"]["status"] == "COUNTEREXAMPLE",
              "negative control did not fail as specified")
    extras = sum(new["extra_edges"].values())
    return dict(
        kind="study", verdict="REJECT" if extras else "SCREENED",
        checked_bits=proof["checked_bits"], state_bits=proof["state_bits"],
        internal=proof["internal"], native_bits=result.get("native", {}).get("checked_bits"),
        negative=result.get("crossfeed", {}).get("result", {}).get("status"),
        electrodes_sha256=result["body_sha256"], cycles=new["edges"], extra_edges=new["extra_edges"],
        baseline_calls=old["modeled_calls_per_edge"], proposed_calls=new["modeled_calls_per_edge"],
    )


def _wave(root, report):
    from . import short_bank_wave

    projection = _read(root / "projection.json")
    check(sha256(_json(projection)).hexdigest() == report["projection_sha256"],
          "physical stimulus digest differs")
    trial = report["trials"]["independent"]["first"]
    result = short_bank_wave.compare(
        projection, root, count=trial["cycles"], seed=report["seed"], replay=True,
        shared=report.get("shared", False), share_data=report.get("share_data", False),
    )
    cases = {}
    rejected = False
    for name, profiles in result["trials"].items():
        for edge, row in profiles.items():
            rejected |= bool(row["additional_edges"] or row["extra"]
                             or row["calls_delta_pct"] >= 0 or not row["same_reversed_events"])
            cases[name + "-" + edge] = dict(
                cycles=row["cycles"], extra_address_edges=row["extra"],
                extra_edges=row["south"]["extra_edges"],
                baseline_calls=row["baseline"]["modeled_calls_per_edge"],
                proposed_calls=row["south"]["modeled_calls_per_edge"],
                same_reversed_events=row["same_reversed_events"],
            )
    return dict(
        kind="wave", verdict="REJECT" if rejected else "SCREENED", trials=cases,
        projection_sha256=result["projection_sha256"], layout_sha256=projection["layout_sha256"],
        osc_sha256=projection["osc_sha256"], source_bits=len(projection["sources"]),
        devices=len(projection["devices"]),
    )


def _installed(root, report):
    from rededa.pnr import near_bank_lvs
    from rededa.synth import near_flow
    from rededa.verify import lvs

    layout = _read(root / "layout.json")
    check(len(layout["near_banks"]) == 1, "the installation fixture must have one real body")
    extractor = lvs.Extractor(layout)
    actual = extractor.extract()
    verified = near_flow.boundaries(root, layout, extractor=extractor, timeout_ms=180000)
    proof, = verified.values()
    body = json.loads((root / "banks" / "0" / "bare.json").read_bytes())
    master = SimpleNamespace(
        clock=body["clock"], blocks=lvs.layout_blocks(body),
        registers={name: dict(q=tuple(r["q"])) for name, r in body["registers"].items()},
        inputs={n: tuple(q) for n, q in body["inputs"].items()},
        outputs={n: tuple(q) for n, q in body["outputs"].items()},
    )
    interface = near_bank_lvs.interface(master)
    first = master.inputs[master.clock]
    if first != tuple(report["standalone"]["clock"]):
        # The fixture can reflect X before it is pasted. Timing is measured
        # on the actual body and compared in the original electrode frame.
        axis = min(q[0] for q in master.blocks) + max(q[0] for q in master.blocks)

        def mirror(q):
            return axis - q[0], q[1], q[2]

        interface["clock"] = mirror(interface["clock"])
        interface["outputs"] = {k: mirror(v) for k, v in interface["outputs"].items()}
        for signal in interface["inputs"].values():
            signal["position"] = mirror(signal["position"])
    _file(root / "receipt.json", dict(
        status="PROVED", format=_HEADERS["receipt.json"], proofs=verified,
        layout_sha256=sha256(_json(layout)).hexdigest(), aperture=actual.stats["cts"],
        standalone=interface,
    ), True)
    return dict(
        kind="installation", verdict="SCREENED", checked_bits=proof["checked_bits"],
        state_bits=proof["state_bits"], skew_rt=actual.stats["cts"]["skew_rt"],
        layout_sha256=report["layout_sha256"],
    )


def replay(path, *, expected_sha256=None):
    """Recompute the complete selected record. Raise on any stale or malformed input."""
    path = Path(path)
    check(not path.is_symlink(), "redirected evidence root")
    root = path if path.is_dir() else path.parent
    headers = [v for v in _HEADERS if (root / v).is_file()]
    check(len(headers) == 1 and (path == root or path.name == headers[0]),
          "expected exactly one complete short-bank archive")
    name, = headers
    inventory = _inventory(root)
    digest = sha256(_json(inventory)).hexdigest()
    check(expected_sha256 is None or expected_sha256 == digest, "the evidence inventory differs")
    report = _read(root / name)
    check(report.get("format") == _HEADERS[name], "incorrect evidence kind")
    method = {"study.json": _study, "receipt.json": _installed, "summary.json": _wave}[name]
    result = method(root, report)
    check(_inventory(root) == inventory, "evidence changed during replay")
    return dict(
        format="minechip/short-bank-replay-1", status="REPLAYED",
        evidence_sha256=digest, files=len(inventory), report_sha256=inventory[name], **result,
    )


def main(argv=None):
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--expected-sha256")
    args = p.parse_args(argv)
    print(json.dumps(replay(args.path, expected_sha256=args.expected_sha256), indent=2))


if __name__ == "__main__":
    main()
