"""Emit a standalone trace viewer bound to this board's signed input and pin order."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
from pathlib import Path

from minechip.paths import WEB
from rededa import clockaudit
from rededa.verify.qualify import verify_trace
from rededa.rv32_assembler import assemble

from .build import AUTO_EDGES, manual
from .firmware import HERE, TOP, bits, boot, sources
from .qualify import check_boot, require
from .simulate import graph, run


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def observations(project, rows, game):
    """Replay every setup, capture and hold vector, including the first idle sample."""
    q = "0" * len(rows[0].state)
    out = "0" * 24
    samples = [("0" * 9, out, q)]
    for row in rows:
        pins = bits(row.switches)
        samples.append((pins + "0", out, q))
        q, out = row.state, row.lamps
        samples.extend([(pins + "1", out, q), (pins + "0", out, q)])
    vectors = json.loads((project / "vectors.json").read_bytes())
    states = json.loads((project / "states.json").read_bytes())
    for n, (exp, (x, lamps), state) in enumerate(zip(samples, vectors, states, strict=True)):
        require(exp == (x, lamps, state), f"manual vector {n} differs from the native graph")
    ticks = []
    for label in game:
        require(verify_trace(project, label) == len(samples), f"{label} vector count differs")
        observed = read_csv(project / f"{label}.csv")
        internal = read_csv(project / f"{label}_states.csv")
        ticks = []
        for n, (exp, lamps, state) in enumerate(zip(samples, observed, internal, strict=True)):
            require(
                lamps["status"] == state["status"] == "PASS"
                and lamps["inputs"] == state["inputs"]
                and int(state["vector"]) == n
                and lamps["tick"] == state["tick"]
                and (lamps["inputs"], lamps["observed"], state["observed_q"]) == exp,
                f"{label} sample {n} differs from the synthesis graph",
            )
            if n % 3 == 2:
                ticks.append(int(lamps["tick"]))
    return ticks


def oscillator(project, rows, game):
    spec = json.loads((project / "osc.json").read_bytes())
    for row, expected in zip(rows, spec["expected"], strict=True):
        require(
            (row.lamps, row.state) == (expected["out"], expected["q"]),
            f"automatic edge {row.cycle} differs from the native graph",
        )
    ticks = []
    if game:
        for row, actual in zip(rows, read_csv(project / "run-trace.csv"), strict=True):
            require(
                actual["status"] == "PASS"
                and int(actual["edge"]) == row.cycle - 1
                and actual["inputs"] == "0" * 9
                and (row.lamps, row.state) == (actual["observed"], actual["observed_q"]),
                f"Java clock sample differs at edge {row.cycle}",
            )
            ticks.append(int(actual["sample_gt"]))
    return ticks


def records(g, rows, image, ticks):
    order = {name: i for i, name in enumerate(g.state_bits)}
    before = "0" * len(order)
    result = []
    for r in rows:

        def word(name, width=32):
            return sum(int(r.state[order[f"{name}[{bit}]"]]) << bit for bit in range(width))

        instruction = ""
        if r.event == "fetch" and r.address // 4 < len(image.words):
            i = r.address // 4
            require(image.words[i] == r.data, f"instruction differs at byte {r.address}")
            instruction = " ".join(image.lines[i][1].split())
        changed = (int(before, 2) ^ int(r.state, 2)).bit_count()
        before = r.state
        result.append(
            dict(
                edge=r.cycle,
                pins=r.switches,
                event=r.event,
                addr=r.address,
                data=r.data,
                strobe=r.strobe,
                rd=r.rd,
                result=r.result,
                lamps=r.lamps,
                led=r.led,
                pc=word("cpu.reg_pc"),
                phase=word("cpu.cpu_state", 8),
                flips=changed,
                asm=instruction,
                sample=ticks[r.cycle - 1] if ticks else None,
            )
        )
    return result


def dataset(project, *, game=False):
    project = Path(project)
    closure = json.loads((project / "closure.json").read_bytes())
    signed = json.loads((project / "signoff.json").read_bytes())
    require(
        closure["top"] == TOP and closure["status"] in ("LAYOUT_PROVED", "CLOSED"),
        "a signed pico_board is required",
    )
    require(
        digest(project / "signoff.json") == closure["signoff_sha256"], "signoff receipt differs"
    )
    for name in (
        "input.sv",
        "netlist.json",
        "pin-map.json",
        "osc.json",
        "test.txt",
        "vectors.json",
        "states.json",
        "formal/equivalence.json",
    ):
        require(signed["bindings"][name] == digest(project / name), f"binding differs for {name}")
    require(
        (project / "input.sv").read_bytes() == b"\n".join(f.read_bytes() for f in sources()),
        "board source does not match the local pinned RTL",
    )
    g = graph()
    net = json.loads((project / "netlist.json").read_bytes())
    for key, table in (("inputs", g.inputs), ("outputs", g.outputs), ("state", g.state_bits)):
        require(list(net[key]) == list(table), f"{key} order differs")
    runs = []
    if game:
        require(
            closure["status"] == "CLOSED"
            and closure["game"] == "PASS"
            and closure["archive_sha256"] == digest(project / f"{TOP}.zip"),
            "Java data requires a CLOSED build and the verified world",
        )
        runs = json.loads((project / "report.json").read_bytes())["game"]["runs"]
        loads = closure["loads"]
        require(type(loads) is int and 1 <= loads <= 20, "invalid Java load count")
        order = ["placed", *(f"repeat_{n}" for n in range(1, loads - 1)), "reloaded"]
        require(
            runs == order[-loads:],
            "manual loads differ from closure",
        )
        require(clockaudit.verify(project) == closure["clock"], "clock audit differs")
    auto, hand = run([0] * AUTO_EDGES, g), run(manual(), g)
    check_boot(auto)
    ticks = oscillator(project, auto, game)
    samples = observations(project, hand, runs)
    report = json.loads((project / "formal" / "equivalence.json").read_bytes())
    require(
        report["status"] == "PROVED"
        and report["physical_graph_sha256"] == signed["physical_graph_sha256"],
        "proof graph differs",
    )
    return dict(
        game=game,
        loads=len(runs),
        count=signed["blocks"],
        size=signed["size"],
        timing=signed["timing"],
        q=len(g.state_bits),
        proof=report["checked_bits"],
        pins={
            r["name"]: r["contact"]
            for r in json.loads((project / "pin-map.json").read_bytes())["pins"]
        },
        program=[
            records(g, auto, boot(), ticks),
            records(g, hand, assemble((HERE / "ram.S").read_text(encoding="utf8")), samples),
        ],
    )


def render(project, target, *, game=False):
    payload = dataset(project, game=game)
    text = (HERE / "replay.html").read_text(encoding="utf8")
    font = base64.b64encode((WEB / "MineChipUI.woff2").read_bytes()).decode("ascii")
    notice = (WEB / "MineChip-LICENSE.txt").read_text(encoding="utf8")
    text = text.replace("__FONT__", font).replace("__NOTICE__", notice.replace("-->", "-- >"))
    for name in ("mark", "wordmark"):
        text = text.replace(
            f"__{name.upper()}__", (WEB / f"minechip-{name}.svg").read_text(encoding="utf8")
        )
    text = text.replace(
        "__TRACE__", json.dumps(payload, separators=(",", ":")).replace("<", "\\u003c")
    )
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf8"))
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--out", dest="target", required=True, type=Path)
    parser.add_argument(
        "--game", action="store_true", help="require and compare the Java observations"
    )
    data = render(**vars(parser.parse_args()))
    print("PASS", [len(rows) for rows in data["program"]], "Java loads", data["loads"])
