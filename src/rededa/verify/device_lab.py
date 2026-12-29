"""Shared, isolated Java trials for strength circuits and event-driven boards."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import uuid
import zipfile

from .. import anvil, evidence_audit, qualify, redproof
from ..export import dump, xyz


def backend(kind):
    """Match a published device format to its audited builder. No dynamic imports from projects."""
    if kind == "minechip/hex-board-1":
        from minechip import hexboard

        return hexboard
    if kind == "minechip/logic-link-1":
        from minechip import link

        return link
    if kind == "minechip/event-board-1":
        from minechip import eventboard

        return eventboard
    return None


def require(ok, message):
    if not ok:
        raise ValueError(f"device verification: {message}")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def local(out, name):
    p = out / name
    require(
        p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(out.resolve()),
        f"missing or redirected {name}",
    )
    return p


def read(out, name):
    return redproof._read(local(out, name))


def same(actual, expected, what):
    require(
        redproof._bytes(json.loads(json.dumps(actual)))
        == redproof._bytes(json.loads(json.dumps(expected))),
        f"{what} differs from reconstruction",
    )


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def fresh(out):
    require(
        not out.exists() or (out.is_dir() and not any(out.iterdir())),
        "choose a fresh output directory",
    )
    out.mkdir(exist_ok=True, parents=True)


def manifest(out, report):
    """Seal only the inputs, generated electronics and qualification evidence."""
    files = {}
    for p in sorted(out.rglob("*")):
        rel = p.relative_to(out).as_posix()
        owned = (
            rel
            in {
                "design.json",
                "layout.json",
                "physical.json",
                "process.json",
                "lab.json",
                "vectors.json",
                "report.json",
                "input.sv",
                "place.mcfunction",
                "test.txt",
                "recipe.json",
                "audit.json",
                report["top"] + ".zip",
            }
            or rel.startswith(("exports/", "formal/", "source/", "masters/", "proofs/"))
            or re.fullmatch(r"(?:fab|load[0-9]+|cold)(?:_[a-z]+)?\.(?:json|csv|txt)", rel)
        )
        if (
            owned
            and p.is_file()
            and p.suffix
            in (
                ".json",
                ".sv",
                ".svh",
                ".csv",
                ".txt",
                ".mcfunction",
                ".trace",
                ".zip",
                ".nbt",
                ".litematic",
            )
        ):
            files[rel] = digest(local(out, rel))
    return files


def release(out, runs, install, *, verify, contract, render):
    """Stage a complete trial and audit before exposing any lab evidence.

    A failed JVM, missing pulse, changed layout or interrupted first reload
    must leave a usable offline project so a subsequent release can retry.
    """
    out = Path(out).resolve()
    board, signals, report = verify(out)
    require(report["game"]["status"] == "NOT_RUN", "already qualified")
    require(
        read(out, "exports/implementation.json")["target"]["java"] == "26.4", "Java 26.4 required"
    )
    receipt = read(out, "closure.json")
    original = receipt["files"]
    with tempfile.TemporaryDirectory(prefix=".device-trial-", dir=out) as temp:
        stage = Path(temp)
        for name, expected in original.items():
            folder = stage / name
            folder.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(local(out, name), folder)
            require(digest(folder) == expected, f"changed input {name}")
        game, activity = board.run(stage, signals, runs)
        report.update(game=game, activity=activity)
        dump(stage / "report.json", report)
        complete = contract(stage, report)
        dump(stage / "closure.json", complete)
        verify(stage, published=True)
        same(read(out, "closure.json"), receipt, "project changed during qualification")
        same(manifest(out, report), original, "project files changed during qualification")
        additions = sorted(complete["files"].keys() - original.keys())
        require(
            all(
                "/" not in f and not (out / f).exists() and not (out / f).is_symlink()
                for f in additions
            ),
            "unexpected or existing trial output",
        )
        moved = []
        # Publish the receipt last. Roll back a failed local move as well as
        # discarding staged results if validation fails.
        shutil.copyfile(out / "report.json", stage / "previous-report")
        try:
            for name in additions:
                (stage / name).rename(out / name)
                moved.append(name)
            (stage / "report.json").replace(out / "report.json")
            (stage / "closure.json").replace(out / "closure.json")
        except OSError:
            (stage / "previous-report").replace(out / "report.json")
            for name in reversed(moved):
                (out / name).rename(stage / name)
            raise
    verify(out, published=True)
    render(out)
    if install:
        print(qualify.install_archive(out, report, game["world_sha256"]))
    print(f"CLOSED | {board.top} | {out}", flush=True)
    return report


def summary(report):
    game = report["game"]
    return dict(
        status="PASS",
        top=report["top"],
        blocks=report["blocks"],
        pins=len(report["inputs"]) + len(report["outputs"]),
        runs=game["runs"],
        samples=game["vectors_per_run"],
        formal=report["formal"]["status"],
        closure="CLOSED",
        archive=dict(sha256=game["world_sha256"]),
    )


def proof(out, source, top, graph, *, replay):
    """Regenerate a single-file RTL oracle and bind the published RedProof proof to it."""
    from .. import formal, gold

    folder = out / "formal"
    code = source.encode("utf8")
    if replay:
        require(local(out, "input.sv").read_bytes() == code, "reference RTL changed")
        report = read(out, "formal/equivalence.json")
        require(
            report["status"] == "PROVED"
            and report["top"] == top
            and report["proof_engine"] == "redproof-native",
            "unproved reference",
        )
        with tempfile.TemporaryDirectory() as work:
            stage = Path(work)
            gold._stage_sources(out / "input.sv", stage, (), ())
            manifest = read(stage, "rtl/manifest.json")
            roots = [stage / "gold.sv"]
            same(read(out, "formal/rtl/manifest.json"), manifest, "source manifest")
            require(
                local(out, "formal/rtl/gold.sv").read_bytes() == roots[0].read_bytes(),
                "archived RTL differs",
            )
            formal.replay_redproof(folder, graph, report, roots)
    else:
        (out / "input.sv").write_bytes(code)
        report = formal.prove(out / "input.sv", top, graph, folder, proof_engine="redproof-native")
        require(report["status"] == "PROVED", f"logic mismatch, see {folder}")
    return report


def _tag(plate):
    raw = anvil._parse(plate)[0]
    return raw == "barrel"


@dataclass
class Board:
    top: str
    inputs: dict
    outputs: dict
    blocks: dict
    cases: list
    period: int
    commands: list[str]
    probes: list = field(default_factory=list)
    watches: list = field(default_factory=list)
    states: list = field(default_factory=list)
    analog: bool = False
    initial: str = ""
    retained: bool = False

    @property
    def lab(self):
        return dict(
            fast=True,
            dynamic=False,
            forceChunks=True,
            keepChunks=True,
            requireZero=True,
            maxTicks=self.period,
            settleTicks=max(512, self.period * 2),
            quietTicks=14,
            minTicks=16,
            failFast=True,
            heapMB=2200,
            timeoutSeconds=1800,
        )

    def tests(self, cases):
        lines = [f"wait {self.period}"]
        for p in self.inputs.values():
            lines.append(("barrel " if _tag(self.blocks[tuple(p)]) else "in ") + xyz(p))
        for code, points in [
            ("hexout" if self.analog else "out", self.outputs.values()),
            ("probe", self.probes),
            ("state", self.states),
            ("watch", self.watches),
        ]:
            lines.extend(f"{code} {xyz(q)}" for q in points)
        if self.initial:
            lines.append("init " + self.initial)
        for c in cases:
            lines.append(
                f"test {c['drive'] or '-'} {c['observed'] or '-'}"
                + (" " + c["state"] if self.states else "")
            )
        return ("\n".join(lines) + "\n").encode()

    def files(self, out, *, replay=False):
        require(len(self.cases) > 0 and self.period >= 16, "empty or invalid test plan")
        data = {
            "test.txt": self.tests(self.cases),
            "place.mcfunction": ("\n".join(self.commands) + "\n").encode(),
        }
        for name, expected in data.items():
            if replay:
                require(local(out, name).read_bytes() == expected, f"changed {name}")
            else:
                (out / name).write_bytes(expected)
        for name, value in [("lab.json", self.lab), ("vectors.json", self.cases)]:
            if replay:
                same(read(out, name), value, name)
            else:
                dump(out / name, value)

    def save(self, out, world, signals):
        """Inspect the actual Anvil palette and all persistent comparator values."""
        low, high = tuple(map(min, zip(*self.blocks))), tuple(map(max, zip(*self.blocks)))
        snapshot = anvil._scan(world, low, high, 1)
        require(
            set(snapshot.versions) == {5136} and not snapshot.ticks,
            "unknown version or pending ticks",
        )
        expected = {q: anvil._state(*anvil._parse(b)) for q, b in self.blocks.items()}
        actual = snapshot.blocks
        if actual != expected:
            differences = [
                (q, expected.get(q), actual.get(q))
                for q in sorted(expected.keys() | actual.keys())
                if expected.get(q) != actual.get(q)
            ]
            raise ValueError(f"unexpected saved devices {differences[:4]}")
        require(
            snapshot.empty_barrels == {p for p, b in expected.items() if _tag(b)},
            "uncleared or missing analog input",
        )
        require(snapshot.comparators == signals, "saved comparator strengths differ")
        return dict(
            status="PASS",
            chunks=snapshot.chunks,
            blocks=len(expected),
            comparator_entities=len(signals),
            empty_barrels=len(snapshot.empty_barrels),
            material_sha256=redproof._digest([[*p, b] for p, b in sorted(actual.items())]),
        )

    def _check_status(self, out, name, *, build=False, cold=False):
        lines = self.cases[-1:] if cold else self.cases
        report = read(out, f"{name}_status.json")
        expected = dict(
            status="PASS",
            errors=0,
            phase="FINISHED",
            build_only=build,
            reload=not build,
            total_vectors=len(lines),
            vector=-1 if build else len(lines) - 1,
            commands_placed=len(self.blocks) if build else 0,
            inspected_positions=len(self.blocks),
            chunks=len(evidence_audit.required_chunks(self.commands)),
            keep_chunks=True,
            dynamic=False,
            q_bits=len(self.states),
        )
        for k, v in expected.items():
            require(report[k] == v, f"{name} inconsistent status {k}")
        initial = rows(local(out, f"{name}_initial.csv"))
        require(
            len(initial) == 1
            and initial[0]["status"] == "PASS"
            and initial[0]["inputs"] == "0" * len(self.inputs)
            and initial[0]["pending_ticks"] == "0"
            and initial[0]["observed_q"] == self.initial
            and initial[0]["observed"] == lines[0]["observed"],
            f"{name} incorrect power-up or retention",
        )
        if build:
            parsed = {}
            for line in local(out, "fab_readback.txt").read_text(encoding="utf8").splitlines():
                found = re.fullmatch(
                    r"(-?[0-9]+), (-?[0-9]+), (-?[0-9]+) Block\{minecraft:([a-z0-9_]+)\}(\[.*\])?",
                    line,
                )
                require(found is not None, "invalid fabrication readback")
                point = tuple(map(int, found.groups()[:3]))
                require(point not in parsed, "duplicate fabrication position")
                raw = found[4] + (found[5] or "")
                parsed[point] = anvil._state(*anvil._parse(raw))
            require(parsed == self.blocks, "fabrication readback differs from the parked circuit")
            return
        records = [
            rows(local(out, name + suffix))
            for suffix in (".csv", "_timing.csv", "_states.csv", "_activity.csv")
        ]
        require(all(len(group) == len(lines) for group in records), f"{name} incomplete sample set")
        for i, (sample, timing, state, activity) in enumerate(zip(*records, strict=True)):
            row = lines[i]
            observed = row["observed"]
            require(
                sample["status"] == state["status"] == timing["status"] == "PASS"
                and sample["inputs"] == state["inputs"] == row["drive"]
                and sample["expected"] == sample["observed"] == observed
                and sample["cell_power_hex"] == row["probes"]
                and state["expected_q"] == state["observed_q"] == row.get("state", ""),
                f"{name} vector {i} inputs, outputs, internal state or probe mismatch",
            )
            require(
                timing["vector"] == state["vector"] == activity["vector"] == str(i)
                and sample["tick"] == timing["sample_tick"] == state["tick"]
                and int(timing["sample_tick"]) - int(timing["start_tick"])
                == int(timing["elapsed_gt"])
                and self.period - 1 <= int(timing["elapsed_gt"]) <= self.period
                and int(timing["quiet_gt"]) >= 14
                and int(timing["pending_ticks"]) == 0
                and timing["changes"] == activity["changes"]
                and 0 <= int(activity["max_changes_per_gt"]) <= int(activity["changes"])
                and int(activity["neighbor_calls"]) >= 0,
                f"{name} vector {i} invalid timing or counters",
            )
        self._check_events(rows(local(out, f"{name}_events.csv")), lines, records[1], name)

    def _check_events(self, events, lines, timing, name):
        drives = [r for r in events if r["kind"] == "DRIVE"]
        samples = [r for r in events if r["kind"] == "SAMPLE"]
        require(
            len(drives) == len(samples) == len(lines) and events[-1]["kind"] == "COMPLETE",
            f"{name} event coverage",
        )
        for i, (d, s, t, c) in enumerate(zip(drives, samples, timing, lines, strict=True)):
            require(
                d["vector"] == s["vector"] == str(i)
                and d["detail"] == c["drive"]
                and d["tick"] == t["start_tick"]
                and s["tick"] == t["sample_tick"]
                and s["detail"].startswith("PASS "),
                f"{name} event {i}",
            )
        for r in events:
            if re.fullmatch("[WQ][0-9]+", r["kind"]):
                positions = self.watches if r["kind"][0] == "W" else self.states
                pos = positions[int(r["kind"][1:])]
                require(
                    r["detail"].startswith(", ".join(map(str, pos)) + " Block{minecraft:"),
                    f"{name} incorrect event position",
                )

    def run(self, out, signals, runs):
        require(type(runs) is int and 1 <= runs <= 20, "expected 1..20 reloads")
        key = uuid.uuid4().hex[:10]
        dest = qualify.run_lab(out, "fab_" + key, build_only=True)
        clean = qualify.clean_save(dest)
        for f in ("initial.csv", "status.json", "readback.txt"):
            shutil.copyfile(dest / f, out / ("fab_" + f))
        self._check_status(out, "fab", build=True)
        audit = self.save(out, clean, signals)
        dump(out / "audit.json", audit)
        print(
            f"Anvil PASS | {len(self.blocks)} blocks | {len(signals)} comparator entities",
            flush=True,
        )

        def trial(folder, name, src, cold=False):
            result = qualify.run_lab(folder, name + "_" + key, reload=src)
            for f in (
                "samples.csv",
                "timing.csv",
                "activity.csv",
                "states.csv",
                "events.csv",
                "initial.csv",
                "status.json",
            ):
                shutil.copyfile(
                    result / f, out / (name + ".csv" if f == "samples.csv" else name + "_" + f)
                )
            if not cold:
                from ..synth.wallclock import preserve
                preserve(result, out / (name + "_wallclock.csv"))
            self._check_status(out, name, cold=cold)
            print(f"{name} | PASS | {1 if cold else len(self.cases)} settled samples", flush=True)
            return result / "saves/chip"

        for j in range(runs):
            current = trial(out, f"load{j}", clean)
        if self.retained:
            with tempfile.TemporaryDirectory(dir=out) as temp:
                folder = Path(temp)
                for f in ("lab.json", "place.mcfunction"):
                    shutil.copyfile(out / f, folder / f)
                (folder / "test.txt").write_bytes(self.tests(self.cases[-1:]))
                trial(folder, "cold", current, True)
        qualify.publish(out, self.top, key, clean, False)
        return self.audit(out, signals, runs)

    def audit(self, out, signals, runs):
        from minechip.verify import _nbt

        require(type(runs) is int and 1 <= runs <= 20, "invalid run count")
        world = local(out, self.top + ".zip")
        with zipfile.ZipFile(world) as z:
            names = z.namelist()
            require(
                len(set(names)) == len(names) and len(names) > 1 and z.testzip() is None,
                "invalid world archive",
            )
            root = names[0].split("/")[0]
            require(
                re.fullmatch("MineChip-" + re.escape(self.top) + "(?:-[0-9a-f]{10})?", root),
                "unrecognized world name",
            )
            require(
                all(s.startswith(root + "/") and ".." not in Path(s).parts for s in names),
                "unexpected world member",
            )
            tickets = _nbt(
                z, root + "/dimensions/minecraft/overworld/data/minecraft/chunk_tickets.dat"
            )
            chunks = evidence_audit.check_tickets(self.commands, tickets["data"]["tickets"])
        same(read(out, "audit.json"), self.save(out, world, signals), "saved-world audit")
        self._check_status(out, "fab", build=True)
        watched = [f"load{i}" for i in range(runs)]
        for name in watched:
            self._check_status(out, name)
        if self.retained:
            self._check_status(out, "cold", cold=True)
        game = dict(
            status="PASS",
            game="Java 26.4",
            runs=watched,
            blocks_checked=len(self.blocks),
            vectors_per_run=len(self.cases),
            forced_chunks=chunks,
            cold_reload=self.retained,
            world_sha256=digest(world),
            lab=root[len("MineChip-" + self.top) + 1 :],
        )
        validate_archive(out, game)
        return game, qualify.measure(out / (watched[-1] + "_activity.csv"))


def validate_archive(out, game, installed=False):
    from minechip.verify import _archive

    layout = read(out, "layout.json")
    top = layout["top"]
    layout.setdefault("world_name", "MineChip  ·  " + top + "  |  Java 26.4")
    if installed:
        game = {**game, "save": "MineChip-" + top + ("-" + game["lab"] if game["lab"] else "")}
    return _archive(out, top, game, layout, installed)
