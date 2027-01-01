"""One blind hardware exposure of a screened binary retiming, never a timing trial.

No new Java probes are added. The full ordered block watch already present
in both signed direct contracts supplies every address-control transition.
Initialize exactly once in a new world. Do not retry a negative receipt.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import copy
from dataclasses import replace
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import async_decode as logic, async_decode_study as study, async_decode_wave as wave
from . import byte_lab_board as common, byte_lab_cold as chain, byte_lab_trace as original
from . import byte_rf_observe as files, byte_rf_observe_trace as native
from . import cold, lab_io as io

FORMAT = "minechip/async-read-observation-1"


class Branches:
    """Audit raw actuator changes, including changes that cancel within one GT."""

    def __init__(self, base, view):
        self.base = base
        self.roles = wave._roles(view)
        self.dynamic = view.timing.dynamic
        self.records = defaultdict(list)
        self.old = {}
        self.totals, self.extra, self.minimum, self.off_time = (Counter() for _ in range(4))
        self.first = {}
        require(
            not view.timing.skew and all(a == b for a, b in self.dynamic.values()),
            "unbalanced physical control path",
        )

    @property
    def standalone(self):
        return self.base.standalone

    @property
    def probes(self):
        return self.base.probes

    def start(self, states, tick, expected):
        self.base.start(states, tick, expected)
        self.old = {p: original._value(states[p]) & 15 for p in self.roles}

    def note(self, p, tick, before, after):
        self.base.note(p, tick, before, after)
        if p not in self.roles:
            return
        a, b = original._value(before) & 15, original._value(after) & 15
        if a != b:
            self.records[p].append((tick, a, b))

    def sample(self, index, timing, drive, lights, image, levels):
        self.base.sample(index, timing, drive, lights, image, levels)
        first = int(timing["start_tick"])
        final = int(timing["sample_tick"])
        rising = self.base.phases[index].rising
        for p, role in self.roles.items():
            seen = self.records.get(p, ())
            previous = self.old[p]
            expected = original._value(image[p]) & 15
            minimum = int(previous != expected)
            self.minimum[role] += minimum
            self.totals[role] += len(seen)
            for t, a, b in seen:
                require(
                    first <= t <= final and previous == a,
                    "missing or misordered active read branch event",
                )
                previous = b
                if not rising and p in self.dynamic and t - first != self.dynamic[p][0] * 2:
                    self.off_time[role] += 1
                    self.first.setdefault(
                        "skew/" + role,
                        dict(
                            phase=index,
                            point=p,
                            target_gt=2 * self.dynamic[p][0],
                            observed_gt=t - first,
                        ),
                    )
                if rising and role in ("public_address", "literal", "decode"):
                    self.off_time[role] += 1
                    self.first.setdefault("rising/" + role, dict(phase=index, point=p, tick=t))
            require(previous == expected, "raw read branch does not reach the measured plateau")
            if len(seen) != minimum:
                self.extra[role] += len(seen) - minimum
                self.first.setdefault(
                    "extra/" + role, dict(phase=index, point=p, minimum=minimum, observed=seen)
                )
            self.old[p] = expected
        self.records.clear()

    def _audit(self):
        return dict(
            sites=dict(Counter(self.roles.values())),
            watched=len(self.roles),
            address_dependent=len(self.dynamic),
            actual=dict(self.totals),
            minimum=dict(self.minimum),
            extra=dict(self.extra),
            off_time=dict(self.off_time),
            first=self.first,
        )

    def summary(self):
        return dict(self.base.summary(), read_cone=self._audit())

    def result(self, calls):
        record = self.base.result(calls)
        require(not self.records, "unassigned final actuator transition")
        return dict(
            record, read_cone=self._audit(), status="REJECT" if self.first else record["status"]
        )


def _qualified(root):
    signed = io.read(root / "result.json")
    require(
        signed["format"] == study.FORMAT
        and signed["status"] == "SCREENED"
        and signed["java"] is False
        and signed["scored"] is False
        and signed["admission"] == "DEFER",
        "no screened address retiming",
    )
    for k, name in (
        ("contract", "contract"),
        ("timing", "delay"),
        ("certificate", "certificate"),
        ("candidate", "candidate"),
    ):
        require(signed[k + "_sha256"] == digest(root / f"{name}.json"), "unbound physical receipt")
    contract = io.read(root / "contract.json")
    kind = contract["kind"]
    require(
        kind == signed["kind"]
        and contract["base"] == io.BASE
        and contract["inputs"] == {k: digest(root / "source" / k) for k in study.sources(kind)},
        "changed portal or raw electrical counterexample",
    )
    proof = io.read(root / "certificate.json")["proof"]
    require(
        proof["status"] == "PROVED"
        and all(digest(root / "proof" / k) == h for k, h in proof["hashes"].items()),
        "missing or replaced open-state proof",
    )
    expected = {
        (v, m, direction)
        for v in ("candidate", "original")
        for m in ("payload", "all_pairs", "staggered")
        for direction in (False, True)
        if m != "staggered" or v == "candidate"
    }
    require(len(signed["runs"]) == len(expected), "incomplete signed event orders")
    for row in signed["runs"]:
        v, m, direction = row["variant"], row["mode"], row["reverse"]
        require((v, m, direction) in expected, "duplicate or foreign physical order")
        expected.remove((v, m, direction))
        stem = f"{v}-{m}-{int(direction)}"
        report = root / f"{stem}.json"
        item = io.read(report)
        success = v == "candidate" and m != "staggered"
        require(
            row["report"] == digest(report)
            and item["mode"] == m
            and item["reverse"] is direction
            and item["span_gt"] == contract["span_gt"]
            and row["status"] == item["status"] == ("SCREENED" if success else "REJECT"),
            "changed or unqualified event check",
        )
        if v != "original" or m != "payload":
            require(
                digest(root / (stem + ".bin.gz")) == item["trace_sha256"],
                "changed offline event trace",
            )
    return contract


def _setup(root, out, replay):
    contract = _qualified(root)
    kind = contract["kind"]
    original_board, master, _, span, phases, _, _ = study._old(root / "source", kind)
    old, new, timing = logic.balance(master)
    io.freeze(root / "delay.json", timing, True)
    study._frozen(root / "candidate.json", new, True)
    require(
        old.e.b == original_board.extractor.b
        and tuple(original_board.inputs) == new.inputs
        and tuple(original_board.probes) == new.q
        and tuple(original_board.drivers) == new.outputs,
        "different load, Q cut or public contact",
    )
    board = copy(original_board)
    board.master, board.physical, board.extractor = new.master, new.phy, new.e
    board.blocks = dict(new.e.b)
    require(
        common._lamps(board.blocks, board.sockets, (0, 0, 1)) == board.outputs,
        "changed output isolation or lamp position",
    )
    board.core_hash = io.sha([[*p, raw] for p, raw in sorted(board.blocks.items())])
    board.blocks.update(dict.fromkeys(board.outputs, "redstone_lamp"))
    board.static, board.devices = common._render_table(board.blocks)
    board.metrics = timing["candidate"]["limits"]
    board.details = dict(original_board.details)
    if kind == "byte":
        board.details["core_sha256"] = board.core_hash
    else:
        board.details["material_sha256"] = io.sha(sorted(board.blocks.items()))
    board.fixture = replace(original_board.fixture, blocks=board.blocks, details=board.details)
    vectors = [p.pins for p in phases]
    current, bounds, air = cold._stage(board.fixture, vectors)
    prior, old_bounds, halo = cold._stage(original_board.fixture, vectors)
    audit = original if kind == "byte" else native
    cfg = audit.settings(board)
    probes = board.comparators + board.locks
    placement, script = io.source(current, probes, air, observe=True)
    old_placement, old_script = io.source(prior, probes, halo, observe=True)
    require(
        old_bounds == bounds
        and halo == air
        and span == current.period_gt
        and set(new.graph) <= set(current.watches)
        and io.sha(vectors) == contract["measurement_pins_sha256"]
        and script == old_script
        and cfg == audit.settings(original_board)
        and all(
            a == b or (a.startswith("setblock ") and a.split()[:4] == b.split()[:4])
            for a, b in zip(placement.splitlines(), old_placement.splitlines(), strict=True)
        )
        and [line for line in script.splitlines() if line.startswith("observe ")]
        == ["observe " + p.drive for p in phases]
        and not any(line.startswith(("test ", "program ")) for line in script.splitlines()),
        "changed drive, sampling instant, loading order, or expected-output injection",
    )
    if kind == "file":
        prior = io.read(root / "source/binding-A.json")
        require(
            prior["config"] == cfg and prior["script_sha256"] == io.sha(script),
            "native observation differs from signed control",
        )
    header = dict(
        format=FORMAT,
        base=io.BASE,
        game="Java 26.4",
        admission="DEFER",
        scored=False,
        study_sha256=digest(root / "result.json"),
        plan=kind,
        config=cfg,
        placement_sha256=io.sha(placement),
        original_placement_sha256=io.sha(old_placement),
        script_sha256=io.sha(script),
        phases=len(phases),
        probes_sha256=io.sha(probes),
        measurement_pins_sha256=io.sha(vectors),
        firmware=io.identity(current),
    )
    io.freeze(out / "header.json", header, replay)
    return board, phases, current, bounds, air, cfg, script, new, audit


def observe(root, *, replay=False):
    root = Path(root)
    out = root / "observation"
    if not replay:
        out.mkdir(exist_ok=False)
    raw, failed, result = out / "raw", out / "failed.json", out / "result.json"
    prior = tracker = None
    if replay:
        require(failed.exists() != result.exists(), "ambiguous or missing diagnostic receipt")
        if failed.exists():
            prior = io.read(failed)
            require(
                prior["original"] == (io.hashes(raw) if raw.is_dir() else {}),
                "changed failed launch",
            )
    try:
        board, phases, current, bounds, air, cfg, script, view, audit = _setup(root, out, replay)
        kind = "byte" if audit is original else "file"
        if not replay:
            io.capture(raw, current, f"{kind}_A_0", script, cfg, bounds=bounds)
        elif prior and (
            not (raw / "launch.json").is_file()
            or io.read(raw / "launch.json").get("launch_error") is not None
        ):
            return prior
        tracker = Branches(audit.Tracker(raw, board, phases), view)
        if kind == "byte":
            take = chain._verify(raw, board, current, phases, 0, bounds, air, cfg, None, tracker)
        else:
            take = files._verify(
                raw, (board, phases, current, bounds, air, cfg, script, None), tracker
            )
        require(
            not prior and {p.name for p in out.iterdir() if p.is_dir()} == {"raw"},
            "undeclared second trial or rejected original",
        )
        return io.freeze(
            result,
            dict(
                format=FORMAT,
                status=take["status"],
                scored=False,
                admission="DEFER",
                header_sha256=digest(out / "header.json"),
                take=take,
            ),
            replay,
        )
    except Exception as exc:
        report = dict(
            format=FORMAT,
            status="FAILED",
            admission="DEFER",
            scored=False,
            reason=io.public(exc),
            kind=type(exc).__name__,
            progress=tracker.summary() if tracker else None,
            original=io.hashes(raw) if raw.is_dir() else {},
        )
        if not replay:
            io.freeze(failed, report, False)
        elif prior:
            return io.freeze(failed, report, True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["observe", "replay"])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    report = observe(args.folder, replay=args.action == "replay")
    print(
        report["status"], report.get("take", {}).get("physical", report.get("reason")), flush=True
    )


if __name__ == "__main__":
    main()
