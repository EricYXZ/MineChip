"""Audit the stored Micro8 program. Optionally compare a routed board or real run."""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from zipfile import ZipFile

from .assembler import DEFAULT, assemble, render, words
from .boards import BOARDS, HERE, board
from .generate import check, package, sha, simulate
from .machine import OUTPUT_ORDER, bits, run


def image(source):
    match = re.search(r"\bCODE\s*=\s*\{([^}]+)\}", source.decode("ascii"))
    check(match, "missing inline CODE")
    body = re.sub(r"//[^\n]*", "", match[1])
    fields = [field.strip() for field in body.split(",")]
    check(
        len(fields) == 16
        and all(re.fullmatch(r"17'h[0-1][0-9a-fA-F]{4}", field) for field in fields),
        "bad instruction image",
    )
    return tuple(int(field[4:], 16) for field in reversed(fields))


def verify(folder=HERE, *, resimulate=False, top="micro8"):
    """Check the release in memory. Never execute HDL from an untrusted archive."""
    target = board(top)
    folder = Path(folder)
    with ZipFile(folder / f"{top}.evidence.zip") as z:
        check(
            not z.testzip() and len(z.namelist()) == len(set(z.namelist())),
            "corrupt simulation archive",
        )
        meta = json.loads(z.read(f"{top}.json"))
        asm = z.read("firmware.asm")
        program = assemble(asm.decode("utf8"))
        source = z.read(f"{top}.sv")
        check(
            source
            in (target.source.read_bytes(), render(program, top=top).encode("ascii")),
            "unrecognized CPU source",
        )
        check(image(source) == words(program), "assembler and inline ROM disagree")
        if folder.resolve() == HERE.resolve():
            check(
                asm == DEFAULT.read_bytes() and source == target.source.read_bytes(),
                "changed default firmware",
            )
        if (folder / f"{top}.sv").exists():
            check((folder / f"{top}.sv").read_bytes() == source, f"changed {top}.sv")
        for name, content in (
            ("bench.sv", target.bench.read_bytes()),
            ("models.sv", target.model_bytes()),
        ):
            check(z.read(name) == content, f"changed {name}")
        for name, digest in meta["sha256"].items():
            check(sha(z.read(name)) == digest, f"bad digest {name}")
        config = (meta["rising_edges"], meta["reset_at"], meta["reset_hold"])
        raw = z.read("simulation.log").decode("ascii")
        repeated, payload = package(source, asm, raw, *config, top=top)
        check(repeated == meta, "wrong summary")
        for name, data in payload.items():
            if name.endswith(".zip"):
                continue
            check(
                data == z.read(name) == (folder / name).read_bytes(),
                f"changed trace {name}",
            )
        if resimulate:
            check(
                simulate(source, *config, top=top) == raw, "fresh Icarus run disagrees"
            )
    return meta, program


def verify_proof(*, top="micro8"):
    """Re-evaluate the saved Z3 query and its correspondence to the local sources."""
    import z3

    from .proof import specification

    target = board(top)
    with ZipFile(HERE / f"{top}.logic-proof.zip") as z:
        check(z.testzip() is None, "bad proof archive")
        meta = json.loads(z.read("equivalence.json"))
        graph = specification(assemble(DEFAULT.read_text(encoding="utf8")), top=top)
        check(z.read("program.asm") == DEFAULT.read_bytes(), "changed assembly")
        check(
            json.loads(z.read("assembly.json")) == json.loads(json.dumps(graph)),
            "changed ISA semantics",
        )
        fields = [
            graph[k] for k in ("inputs", "outputs", "state", "next", "clock", "nodes")
        ]
        graph_hash = sha(
            json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
        )
        check(meta["physical_graph_sha256"] == graph_hash, "ISA proof source mismatch")
        check(
            meta["status"] == "PROVED"
            and meta["top"] == top
            and meta["checked_bits"] == len(target.state) + len(OUTPUT_ORDER),
            "incomplete logic proof",
        )
        check(
            z.read("rtl/gold.sv") == target.source.read_bytes()
            and all(
                z.read(f"rtl/gold_{i}.sv") == path.read_bytes()
                for i, path in enumerate(target.models, 1)
            ),
            "changed proof RTL",
        )
        rtl = b"".join(
            len(data).to_bytes(8, "big") + data
            for data in [
                target.source.read_bytes(),
                *(path.read_bytes() for path in target.models),
            ]
        )
        check(
            meta["rtl_sha256"] == sha(rtl)
            and meta["reference_json_sha256"] == sha(z.read("gold.json")),
            "changed proof input",
        )
        query = z.read("proof.smt2")
        check(meta["miter_sha256"] == sha(query), "changed SMT query")
        solver = z3.Solver()
        solver.set(timeout=60000)
        solver.from_string(query.decode("utf8"))
        check(solver.check() == z3.unsat, "saved equivalence query did not prove")
    return meta


def relation():
    """Prove that every pair of matching states stays matched for either reset value."""
    import z3

    from rededa import formal, gold

    def shared(name):
        bank, sep, tail = name.partition(".")
        return ("rf" if bank in ("rf_a", "rf_b") else bank) + sep + tail

    q = {name: z3.Bool(f"state_{i}") for i, name in enumerate(board("micro8s").state)}
    reset = z3.Bool("reset")

    def transition(top):
        # Use the two actual elaborated RTLs. No instruction decoder or
        # assembly-level equation is involved in this additional comparison.
        with ZipFile(HERE / f"{top}.logic-proof.zip") as archive:
            payload = archive.read("gold.json")
            report = json.loads(archive.read("equivalence.json"))
        check(
            sha(payload) == report["reference_json_sha256"], "reference digest mismatch"
        )
        net = gold.decode(json.loads(payload)["modules"][top], board(top).state)
        check(
            list(net.inputs) == ["reset"] and net.clock == "clk",
            "unexpected clock interface",
        )
        signals = {
            net.inputs["reset"]: reset,
            "0": z3.BoolVal(False),
            "1": z3.BoolVal(True),
        }
        signals.update({v: q[shared(k)] for k, v in net.state.items()})

        def bit(v):
            if v in ("x", "z"):
                return z3.FreshBool("free")
            return signals[v]

        for v, op, args in net.gates:
            signals[v] = formal._gold_gate(z3, op, [bit(i) for i in args])
        return [
            {k: bit(v) for k, v in data.items()}
            for data in (net.outputs, net.next_state)
        ]

    large = transition("micro8")
    small = transition("micro8s")
    changes = []
    for old, new in zip(large, small, strict=True):
        check(set(map(shared, old)) == new.keys(), "state correspondence mismatch")
        changes.extend(value != new[shared(name)] for name, value in old.items())
    solver = z3.Solver()
    solver.set(timeout=60000)
    solver.add(z3.Or(*changes))
    check(
        solver.check() == z3.unsat, "the two register-file implementations may diverge"
    )
    return len(changes)


def _reorder(data, names, order):
    table = dict(zip(names, data, strict=True))
    return "".join(table[k] for k in order)


def project(out, program, *, measured=False, top="micro8"):
    """Compare a zero-start no-reset oscillator schedule and optional game trace."""
    out = Path(out)
    spec = json.loads((out / "osc.json").read_bytes())
    physical = json.loads((out / "physical.json").read_bytes())
    names = board(top).state
    q_order = list(physical["state"])
    led_order = list(physical["outputs"])
    check(
        set(q_order) == set(names) and set(led_order) == set(OUTPUT_ORDER),
        "unexpected physical Q or LED names",
    )
    check(
        list(physical["inputs"]) == ["reset"] and physical["clock"] == "clk",
        "unexpected physical pin order",
    )
    check(
        spec["inputs"] == "00" and "reset" not in spec,
        "requires reset and manual clock both off",
    )
    expected = spec["expected"]
    check(1 <= len(expected) <= 65536, "empty or excessive oscillator schedule")
    if measured:
        with (out / "run-trace.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        check(len(rows) == len(expected), "incomplete game trace")
    previous = -1
    for i, _, _, event in run(program, len(expected)):
        q = _reorder(event.state.q(top), names, q_order)
        led = _reorder(bits(event.state.led), OUTPUT_ORDER, led_order)
        check(
            expected[i] == {"q": q, "out": led},
            f"oscillator oracle differs at edge {i}",
        )
        if measured:
            row = rows[i]
            check(
                int(row["edge"]) == i and row["status"] == "PASS",
                f"bad status or edge order {i}",
            )
            check(
                row["inputs"] == "00" and row["clock"] == "0",
                f"unexpected manual inputs at edge {i}",
            )
            check(
                previous
                < int(row["rise_gt"])
                < int(row["fall_gt"])
                <= int(row["sample_gt"]),
                f"bad timing order at edge {i}",
            )
            previous = int(row["sample_gt"])
            check(
                row["observed_q"] == row["expected_q"] == q,
                f"register mismatch at edge {i}",
            )
            check(
                row["observed"] == row["expected"] == led, f"lamp mismatch at edge {i}"
            )
    return len(expected)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--top", choices=BOARDS, default="micro8")
    p.add_argument("--bundle", type=Path, default=HERE, help="trace release to verify")
    p.add_argument("--simulate", action="store_true", help="also rerun Icarus")
    p.add_argument(
        "--compare",
        action="store_true",
        help="prove default-firmware equivalence between Micro8 and Micro8s",
    )
    p.add_argument(
        "--proof", action="store_true", help="check the default assembly proof with Z3"
    )
    p.add_argument(
        "--project",
        type=Path,
        help="compare the circuit's physical state names and osc.json",
    )
    p.add_argument(
        "--measured",
        action="store_true",
        help="require the complete observed run-trace.csv",
    )
    opt = p.parse_args(argv)
    if opt.measured and not opt.project:
        p.error("--measured requires --project")
    if (opt.proof or opt.compare) and opt.bundle.resolve() != HERE.resolve():
        p.error("--proof and --compare are specific to the original program")
    report, program = verify(opt.bundle, resimulate=opt.simulate, top=opt.top)
    print("Assembly and Icarus evidence PASS", report["rising_edges"], "edges")
    if opt.proof:
        print("Z3 proof PASS", verify_proof(top=opt.top)["checked_bits"], "bits")
    if opt.compare:
        for name in BOARDS:
            if name != opt.top or not opt.proof:
                verify_proof(top=name)
        print("Register-file projection PASS", relation(), "equalities")
    if opt.project:
        count = project(opt.project, program, measured=opt.measured, top=opt.top)
        print(
            "Observed game states" if opt.measured else "Planned oscillator states",
            "PASS",
            count,
            "edges",
        )


if __name__ == "__main__":
    main()
