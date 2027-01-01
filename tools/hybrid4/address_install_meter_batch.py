"""Single-process, offline STEP crossover over one signed oscillator workload.

There are three geometries and two deterministic network update orders.
Reversing the order reverses the actual producer fanouts and their FIFO
tie breaks. It does not reverse waveform time, game priorities, or the
firmware. These model results are not Java throughput measurements.
"""
from __future__ import annotations

from dataclasses import dataclass
import gc
from hashlib import file_digest, sha256
import json
from math import isfinite
from pathlib import Path
from struct import Struct
from types import SimpleNamespace
from unittest.mock import patch

from rededa.verify import ticks

from . import address_install_events as events
from . import address_install_meter as meter
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _inventory, _read

FORMAT = "minechip/address-install-crossover-1"
VARIANTS = ("base", "returns", "guarded")
ORDERS = ("forward", "reverse")
ROLES = frozenset(("q", "suppress", "sense", "address", "output"))
_POINT = Struct(">iii")
_COUNT = Struct(">I")
SCOPE = "manual GT projection over the complete physical processor"


@dataclass(frozen=True)
class Case:
    variant: str
    reverse: bool

    @property
    def key(self):
        return self.variant + "-" + ORDERS[self.reverse]


CASES = tuple(Case(v, r) for v in VARIANTS for r in (False, True))
REUSED = ("base-forward", "guarded-forward")


def _digest(data):
    return sha256(_json(data)).hexdigest()


def _hash(path):
    check(path.is_file() and not path.is_symlink(), "missing or redirected input")
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _capture_order(engine, reverse):
    """Attest the lists consumed by ticks.Network._change, including side inputs."""
    real, opposite = sha256(), sha256()
    branches = arcs = peak = 0
    for point in sorted(engine.fanout):
        children = engine.fanout[point]
        if not children:
            continue
        count = len(children)
        if count > 1:
            check(all((a > b if reverse else a < b) for a, b in zip(children, children[1:])),
                  "the real update order does not match this physical trial")
            branches += 1
        peak = max(peak, count)
        arcs += count
        header = _POINT.pack(*point) + _COUNT.pack(count)
        real.update(header)
        opposite.update(header)
        for sink in children:
            real.update(_POINT.pack(*sink))
        for sink in reversed(children):
            opposite.update(_POINT.pack(*sink))
    check(branches and real.digest() != opposite.digest(), "no nontrivial update reversal")
    return dict(
        devices=len(engine.devices), arcs=arcs, branching_sources=branches, largest_fanout=peak,
        actual_sha256=real.hexdigest(), reversed_sha256=opposite.hexdigest(),
    )


def _measure(project, fast, installed, path, case, *, replay):
    """Read and fingerprint the constructed fanout without editing the GT engine."""
    witness = []

    def instrument(*args, **kwargs):
        engine = ticks.Network(*args, **kwargs)
        witness.append(_capture_order(engine, case.reverse))
        return engine

    # Scope the observer to this isolated full-chip experiment only. The
    # independent address oracle builds and runs its own unchanged engine.
    with patch.object(events, "ticks", SimpleNamespace(Network=instrument)):
        row = meter.measure(
            project, fast, installed, path, variant=case.variant,
            reverse=case.reverse, count=None, replay=replay,
        )
    check(len(witness) == 1, "expected exactly one physical STEP engine")
    return row, witness[0]


def _binding(project, fast, installed):
    """Bind every original input required to reproduce this measured projection."""
    original = _read(fast / "original.json")
    updated = _read(fast / "projection.json")
    site = _read(installed / "summary.json")
    archives = dict(returns=_inventory(fast), installation=_inventory(installed))
    project_files = {k: _hash(project / k) for k in ("layout.json", "osc.json")}
    osc = json.loads((project / "osc.json").read_bytes())
    plan = osc["expected"]
    states = len(osc["registers"])
    names = {reg["name"]: i for i, reg in enumerate(osc["registers"])}
    check(len(names) == states, "ambiguous signed register order")
    check(site["status"] == "SCREENED" and site["stage"] == "qualification"
          and _digest(archives["returns"]) == site["frozen_sha256"]
          and archives["installation"]["plan.json"] == site["plan_sha256"],
          "unqualified or changed physical overlay")
    check(project_files["layout.json"] == original["layout_sha256"] == updated["source_layout_sha256"]
          and project_files["osc.json"] == original["osc_sha256"] == updated["osc_sha256"]
          and site["signature"]["projected_sha256"] == updated["layout_sha256"],
          "different original geometry, passive transfer, or clock workload")
    check(len(plan) == len(original["observations"]) == len(updated["observations"]) > 0
          and states == site["audit"]["state_bits"] > 0
          and original["sources"] == updated["sources"]
          and original["observations"] == updated["observations"]
          and osc["period_gt"] == original["period_gt"] == updated["period_gt"],
          "different architectural sources, clock or complete trial length")
    check(all(len(row["q"]) == states and set(row["q"]) <= {"0", "1"}
              and row["out"] and set(row["out"]) <= {"0", "1"} for row in plan),
          "malformed saved machine trace")
    columns = [names.get(row[1]) for row in original["sources"]]
    check(None not in columns and len(set(columns)) == len(columns) > 0
          and original["selected_indices"] == updated["selected_indices"] == columns
          and ["".join(row["q"][i] for i in columns) for row in plan] == original["observations"],
          "the projected input is not the selected real register trace")
    receipt = dict(
        project=project_files, archives=archives, installed_sha256=archives["installation"]["summary.json"],
        launch_sha256=project_files["osc.json"], states=states, edges=len(plan), period_gt=osc["period_gt"],
        controlled_bits=len(site["audit"]["activation"]["address_locks"]),
        trace_sha256=_digest([[row["q"], row["out"]] for row in plan]),
    )
    check(receipt["controlled_bits"] == len(original["pins"]) > 0,
          "unbound group of capture electrodes")
    return receipt


def _validate(binding, case, row):
    """A short smoke run is never interchangeable with the complete experiment."""
    data = row["measurement"]
    counters = data["measured"]
    n = binding["edges"]
    check(row["format"] == "minechip/address-install-meter-1" and row["variant"] == case.variant
          and data["reverse"] is case.reverse and data["scope"] == SCOPE
          and row["installed_sha256"] == binding["installed_sha256"]
          and row["launch_sha256"] == binding["launch_sha256"]
          and data["trace_sha256"] == binding["trace_sha256"],
          "unbound physical STEP trial, order, or architectural trace")
    check(data["states"] == binding["states"]
          and data["edges"] == counters["cycles"] == counters["clock_edges"] == n
          and data["period_gt"] == binding["period_gt"]
          and counters["profile_gt"] == (n+1)*binding["period_gt"]
          and counters["input_changes"] == 2,
          "incomplete STEP exposure or different stimulus")
    count = 2*n*binding["controlled_bits"] if case.variant == "guarded" else 0
    check(type(data["openings"]) is int and data["openings"] == data["closings"] > 0
          and data["control_edges"] == count and 0 <= data["root_gt"] < data["period_gt"]
          and type(data["write_data_edges"]) is int and data["write_data_edges"] >= 0,
          "unbalanced write gates or incomplete address capture")
    check(set(data["changes"]) == set(data["extra_edges"]) == ROLES,
          "incomplete physical read taps")
    for k in ROLES:
        actual, excess = data["changes"][k], data["extra_edges"][k]
        check(type(actual) is int and type(excess) is int and 0 <= excess <= actual
              and excess % 2 == 0, "inconsistent physical transition counts")
    for k in ("neighbor_calls", "state_changes", "peak_per_gt"):
        cost = counters[k]
        check(type(cost) in (int, float) and isfinite(cost) and cost > 0,
              "invalid physical workload measure")
    rejected = case.variant == "guarded" and any(data["extra_edges"].values())
    check(row["status"] == ("REJECT" if rejected else "SCREENED"),
          "retouched physical trial outcome")


def _summary(binding, records, orders):
    """Keep the two physical directions separate and expose each cost increment."""
    check(set(records) == set(orders) == {case.key for case in CASES},
          "missing, duplicate or superfluous update order")
    obligations = set()
    for case in CASES:
        row = records[case.key]
        _validate(binding, case, row)
        data = row["measurement"]
        minimum = tuple(data["changes"][k] - data["extra_edges"][k] for k in sorted(ROLES))
        obligations.add((data["root_gt"], data["openings"], minimum))
    check(len(obligations) == 1, "different clock, writes or required terminal transitions")
    for variant in VARIANTS:
        a, b = (orders[Case(variant, r).key] for r in (False, True))
        check(all(type(a[k]) is int and a[k] == b[k] > 0 for k in (
            "devices", "arcs", "branching_sources", "largest_fanout"
        )) and a["actual_sha256"] != b["actual_sha256"]
              and a["actual_sha256"] == b["reversed_sha256"]
              and b["actual_sha256"] == a["reversed_sha256"],
              "the physical fanouts did not reverse exactly")
    result = meter.compare(list(records.values()))
    differences = []
    for i, name in enumerate(ORDERS):
        original, passive, complete = (result["cases"][k]["calls"][i] for k in VARIANTS)
        differences.append(dict(
            order=name, returns_minus_base=passive-original,
            guarded_minus_returns=complete-passive, guarded_minus_base=complete-original,
            guarded_change_pct=100 * (complete / original - 1),
        ))
    return dict(
        format=FORMAT, scope="Offline STEP update-order crossover. No Java or wall-clock inference.",
        status=result["status"], verdict=result["verdict"], cases=result["cases"],
        differences=differences, trace_sha256=binding["trace_sha256"], states=binding["states"],
        period_gt=binding["period_gt"], edges=binding["edges"],
        measurements={k: _digest(v) for k, v in records.items()}, ordering=_digest(orders),
    )


def _run(project, fast, installed, folder, *, previous=None, expected_sha256=None, replay):
    project, fast, installed, folder = map(Path, (project, fast, installed, folder))
    check(not any(folder.resolve().is_relative_to(p.resolve()) for p in (project, fast, installed)),
          "do not append measurements to any frozen input")
    if replay:
        files = _inventory(folder)
        check(expected_sha256 is None or _digest(files) == expected_sha256,
              "changed STEP crossover files")
        header = _read(folder / "header.json")
        originals = header["prior_sha256"]
    else:
        check(set(previous) == set(REUSED), "both completed forward trials must be retained")
        check(all(not Path(p).resolve().is_relative_to(folder.resolve()) for p in previous.values()),
              "a prior trial cannot be inside a new working folder")
        originals = {key: _hash(Path(path)) for key, path in previous.items()}
        folder.mkdir(parents=True, exist_ok=False)
    stage = "inputs"
    try:
        binding = _binding(project, fast, installed)
        check(set(originals) == set(REUSED), "changed source trial identities")
        spec = dict(
            format=FORMAT, inputs=binding, prior_sha256=originals,
            orders=list(ORDERS), variants=list(VARIANTS),
            policy="Complete signed STEP sequence, unmodified tick priority and reversed physical fanout",
        )
        _file(folder / "header.json", spec, replay)
        records, directions = {}, {}
        for case in CASES:
            stage = case.key
            report = folder / (case.key + ".json")
            if case.key in originals:
                if not replay:
                    old = _read(Path(previous[case.key]))
                    _validate(binding, case, old)
                    _file(report, old, False)
                check(_hash(report) == originals[case.key], "retained forward measurement changed")
            gc.collect()
            row, witness = _measure(
                project, fast, installed, report, case, replay=replay or case.key in originals,
            )
            _validate(binding, case, row)
            check(_hash(report) == _digest(row), "physical result file is not the measured projection")
            records[case.key], directions[case.key] = row, witness
            _file(folder / (case.key + "-fanout.json"), witness, replay)
            if not replay:
                print("checked", stage, row["measurement"]["measured"]["neighbor_calls"], flush=True)
        stage = "assessment"
        summary = _summary(binding, records, directions)
        _file(folder / "result.json", summary, replay)
        actual = _inventory(folder)
        names = {"header.json", "result.json"}
        for case in CASES:
            names.update((case.key + ".json", case.key + "-fanout.json"))
        check(set(actual) == names and (not replay or files == actual),
              "unaccounted or modified STEP artifacts")
        return dict(
            status="REPLAYED" if replay else "RECORDED",
            measured=summary["status"], verdict=summary["verdict"],
            evidence_sha256=_digest(actual), files=len(actual), cases=len(records),
            edges=binding["edges"], states=binding["states"],
            trace_sha256=binding["trace_sha256"], differences=summary["differences"],
        )
    except Exception as exc:
        if not replay and not (folder / "failed.json").exists():
            _file(folder / "failed.json", dict(
                status="FAILED", stage=stage, kind=type(exc).__name__,
                prior_sha256=originals, files=_inventory(folder),
            ), False)
        raise


def run(project, fast, installed, folder, *, base_forward, guarded_forward):
    """Start once in a new directory. Verify each supplied receipt on its physical graph."""
    return _run(
        project, fast, installed, folder, replay=False,
        previous={"base-forward": base_forward, "guarded-forward": guarded_forward},
    )


def replay(project, fast, installed, folder, *, expected_sha256=None):
    """Recompute all six measurements. No paths to the pre-batch receipts are needed."""
    return _run(project, fast, installed, folder, replay=True, expected_sha256=expected_sha256)


def main(argv=None):
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("run", "replay"))
    for key in ("project", "fast", "installed", "folder"):
        p.add_argument(key, type=Path)
    p.add_argument("--base-forward", type=Path)
    p.add_argument("--guarded-forward", type=Path)
    p.add_argument("--expected-sha256")
    args = p.parse_args(argv)
    if args.action == "run":
        if not args.base_forward or not args.guarded_forward or args.expected_sha256:
            p.error("run needs both prior forward receipts and no preselected output hash")
        result = run(
            args.project, args.fast, args.installed, args.folder,
            base_forward=args.base_forward, guarded_forward=args.guarded_forward,
        )
    else:
        if args.base_forward or args.guarded_forward:
            p.error("replay uses only the selected frozen inputs")
        result = replay(args.project, args.fast, args.installed, args.folder,
                        expected_sha256=args.expected_sha256)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
