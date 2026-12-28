"""Replay measured Studio I/O on the sealed SystemVerilog using Icarus.

Only the pin words, their physical names, the accepted edge schedule and
the power-on contract enter the simulation. No extracted logic or expected
output data enters the test bench. Compare every observed lamp and Q bit.

This checks functional samples, not propagation delays. Run only for the
trusted, self-contained, single-clock templates distributed with MineChip.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from benchmarks.studio.templates import need
from rededa import studio
from rededa.qualify import read

ROOT = Path(__file__).resolve().parents[2]
NAME = r"[a-zA-Z_][a-zA-Z0-9_]*"
PIN = re.compile(rf"({NAME})(?:\[(\d+)])?")
SEGMENT = NAME + r"(?:\[\d+])*"
PATH = re.compile(rf"{SEGMENT}(?:\.{SEGMENT})*")


@dataclass(frozen=True)
class Ports:
    top: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    state: tuple[str, ...]
    clock: str | None


@dataclass(frozen=True)
class Reading:
    pins: str
    lamps: str
    state: str


def sources(folder, reference):
    """Inspect the exact archived compilation units, including the chosen models."""
    proof = read(folder / "formal/equivalence.json")
    directory = folder / "formal/rtl"
    raw = (directory / "manifest.json").read_bytes()
    m = json.loads(raw)
    need(
        m["format"] == "rededa/rtl-1" and not m["images"], "expected self-contained RTL"
    )
    need(
        proof["status"] == "PROVED"
        and proof["top"] == folder.name
        and sha256(raw).hexdigest() == proof["source_manifest_sha256"],
        "source manifest differs from proof",
    )
    need(
        m["roots"] in (["gold.sv"], ["gold.sv", "gold_1.sv"]),
        "unexpected compilation units",
    )
    chunks = []
    for i, (name, unit) in enumerate(zip(m["roots"], m["units"], strict=True)):
        data = (directory / name).read_bytes()
        filename = ("source.sv", "memory-models.v")[i]
        need(
            name == unit["id"]
            and unit["name"] == filename
            and not unit["images"]
            and not unit["includes"]
            and len(data) == unit["bytes"]
            and sha256(data).hexdigest() == unit["sha256"]
            and data == (folder / filename).read_bytes(),
            f"wrong compilation unit {name}",
        )
        chunks.append(data)
    digest = sha256(
        b"".join(len(data).to_bytes(8, "big") + data for data in chunks)
    ).hexdigest()
    need(
        proof["rtl_sha256"] == m["rtl_sha256"] == digest
        and chunks[0] == reference
        and b"\n".join(chunks) == (folder / "input.sv").read_bytes(),
        "signed template is not the requested RTL",
    )
    return chunks, digest


def port_bindings(names, signal):
    """Connect contiguous [N:0] vectors by subscript, preserving arbitrary pin order."""
    groups = {}
    for position, name in enumerate(names):
        match = PIN.fullmatch(name)
        need(match, "unsupported port name")
        base, index = match.groups()
        key = None if index is None else int(index)
        bits = groups.setdefault(base, {})
        need(key not in bits, "duplicate port bit")
        bits[key] = f"{signal}[{len(names) - 1 - position}]"
    parts = []
    for base, bits in groups.items():
        if set(bits) == {None}:
            wire = bits[None]
        else:
            need(set(bits) == set(range(len(bits))), "sparse or mixed port")
            wire = "{" + ",".join(bits[i] for i in reversed(range(len(bits)))) + "}"
        parts.append(f".{base}({wire})")
    return parts


def bench(ports):
    """The MC clean save has Q=0. Initialize the live design exactly once per launch."""
    need(
        re.fullmatch(NAME, ports.top) and ports.inputs and ports.outputs,
        "invalid interface",
    )
    need(
        len(ports.state) == len(set(ports.state))
        and all(PATH.fullmatch(name) for name in ports.state),
        "unexpected state probe",
    )
    need(
        (not ports.state and not ports.clock)
        or (ports.state and ports.clock == ports.inputs[-1]),
        "expected one final clock pin",
    )
    bindings = port_bindings(ports.inputs, "drive") + port_bindings(
        ports.outputs, "lamp"
    )
    initial = "\n  ".join(f"dut.{name} = 1'b0;" for name in ports.state)
    if ports.state:
        probe = "{" + ",".join("dut." + name for name in ports.state) + "}"
        readout = f'$display("%b %b %b",drive,lamp,{probe});'
        expect_zero = (
            f'if({probe} !== {len(ports.state)}\'b0) $fatal(1,"initial value");'
        )
    else:
        readout = '$display("%b %b -",drive,lamp);'
        expect_zero = ""
    return f"""module minechip_probe;
 reg [{len(ports.inputs) - 1}:0] drive;
 wire [{len(ports.outputs) - 1}:0] lamp;
 {ports.top} dut({",".join(bindings)});
 integer i,fd,count,ok;
 initial begin
  drive=0;
  #1;
  {initial}
  #1;
  {expect_zero}
  fd=$fopen("pins.txt","r");
  if (!fd || !$value$plusargs("N=%d",count)) $fatal(1,"missing pin stream");
  for(i=0;i<count;i=i+1) begin
   ok=$fscanf(fd,"%b",drive);
   if(ok!=1) $fatal(1,"incomplete pin stream");
   #1;
   {readout}
  end
  $fclose(fd);
 end
endmodule
"""


def circuit(folder):
    layout = read(folder / "layout.json")
    return Ports(
        folder.name,
        tuple(layout["inputs"]),
        tuple(layout["outputs"]),
        tuple(layout["registers"]),
        layout["clock"],
    ), layout["inputs"]


def run(work, words):
    need(words, "empty replay")
    (work / "pins.txt").write_text(
        "\n".join(words) + "\n", encoding="ascii", newline="\n"
    )
    log = subprocess.run(
        ["vvp", "test.vvp", f"+N={len(words)}"],
        cwd=work,
        timeout=120,
        capture_output=True,
        check=True,
        text=True,
    ).stdout.splitlines()
    need(len(log) == len(words), "incomplete simulator output")
    samples = []
    for number, (line, drive) in enumerate(zip(log, words, strict=True), 1):
        d, lamps, q = line.split()
        need(d == drive, f"input word {number} changed in simulation")
        samples.append(Reading(d, lamps, "" if q == "-" else q))
    return samples


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def readings(folder, label, ports):
    clock = label == "run-trace"
    data = rows(folder / (label + ".csv"))
    states = data if clock else rows(folder / (label + "_states.csv"))
    result = []
    for i, (y, q) in enumerate(zip(data, states, strict=True)):
        need(
            y["status"] == q["status"] == "PASS"
            and y["inputs"] == q["inputs"]
            and int(q["edge" if clock else "vector"]) == i,
            f"{label}: unaligned or failed row {i + 1}",
        )
        if not clock:
            need(
                y["tick"] == q["tick"]
                and q["q_checked"] == ("true" if ports.state else "false"),
                f"{label}: unverified probes at row {i + 1}",
            )
        value = Reading(y["inputs"], y["observed"], q["observed_q"])
        for observed, order in (
            (value.pins, ports.inputs),
            (value.lamps, ports.outputs),
            (value.state, ports.state),
        ):
            need(
                len(observed) == len(order) and not (set(observed) - {"0", "1"}),
                f"{label}: invalid game bits at row {i + 1}",
            )
        result.append(value)
    need(result, f"{label}: empty measurement")
    return result


def match(ports, campaign, model, observed):
    """Report the first bad named port or physical state bit. X/Z never pass."""
    for number, (rtl, game) in enumerate(zip(model, observed, strict=True), 1):
        for key, names in (
            ("pins", ports.inputs),
            ("lamps", ports.outputs),
            ("state", ports.state),
        ):
            for name, a, b in zip(
                names, getattr(rtl, key), getattr(game, key), strict=True
            ):
                if a not in "01" or a != b:
                    raise ValueError(
                        f"{ports.top} {campaign} #{number} {name}: RTL={a}, game={b}"
                    )


def clock_program(samples, addresses, reset):
    """Reproduce a synchronous setup pulse if present. Never reset at resume."""
    first = samples[0].pins
    need(
        first.endswith("0") and all(s.pins == first for s in samples),
        "expected static lever levels",
    )
    high = first[:-1] + "1"
    words = []
    if reset is not None:
        matches = [j for j, v in enumerate(addresses.values()) if v == reset]
        need(len(matches) == 1 and matches[0] < len(first) - 1, "unmapped reset pin")
        i = matches[0]
        need(first[i] == "0", "active reset during program")
        active = first[:i] + "1" + first[i + 1 :]
        words.extend([active, active[:-1] + "1", active])
    words.append(first)
    for _ in samples:
        words.extend([high, first])
    return words


def replay(folder, reference):
    c = read(folder / "closure.json")
    report = read(folder / "report.json")
    recipe = read(folder / "recipe.json")
    need(
        c["status"] == "CLOSED"
        and c["game"] == "PASS"
        and c["loads"] == 2
        and not recipe["parameters"]
        and not recipe["defines"],
        "requires a qualified, default-parameter Studio template",
    )
    need(c["top"] == folder.name and recipe["top"] == folder.name, "wrong top")
    with (folder / (folder.name + ".zip")).open("rb") as stream:
        need(
            hashlib.file_digest(stream, "sha256").hexdigest() == c["archive_sha256"],
            "wrong world archive",
        )
    units, signature = sources(folder, reference)
    need(
        recipe["files"] == ["source.sv", "memory-models.v"][: len(units)],
        "wrong compiled file list",
    )
    ports, addresses = circuit(folder)
    need(
        signature == c["formal"]["rtl_sha256"]
        and len(ports.state) == report["formal"]["state_bits"]
        and len(ports.outputs) == report["formal"]["output_bits"]
        and len(ports.state) + len(ports.outputs) == c["formal"]["checked_bits"],
        "probe count mismatch",
    )
    saved = []
    for field, subdir in (("cold_reload", "cold"), ("retention", "retention")):
        if c.get(field):
            key = report["game"]["lab"]
            need(
                not saved and re.fullmatch("[a-f0-9]{10}", key),
                "invalid retained evidence",
            )
            saved = readings(folder / subdir / key, "retained", ports)
            need(all(t.pins.endswith("0") for t in saved), "unexpected clock on reload")
            if field == "cold_reload":
                need(len(saved) == c[field]["vectors"], "incomplete cold test")
            else:
                need(len(saved) == c[field]["readback"] + 1, "incomplete SRAM readback")
    ring = []
    record = sha256()
    with tempfile.TemporaryDirectory(prefix="minechip-rtl-") as tmp:
        work = Path(tmp)
        names = []
        for i, data in enumerate(units):
            names.append(f"source_{i}.sv")
            (work / names[-1]).write_bytes(data)
        (work / "bench.sv").write_text(bench(ports), encoding="ascii", newline="\n")
        subprocess.run(
            [
                "iverilog",
                "-g2012",
                "-s",
                "minechip_probe",
                "-o",
                "test.vvp",
                *names,
                "bench.sv",
            ],
            cwd=work,
            check=True,
            timeout=90,
        )
        for phase in ("placed", "reloaded"):
            data = readings(folder, phase, ports)
            need(len(data) == c["samples_per_load"], "manual sample count")
            tail = saved if phase == "reloaded" else []
            observed = data + tail
            rtl = run(work, [r.pins for r in observed])
            match(ports, phase, rtl[: len(data)], data)
            if tail:
                match(ports, "retained", rtl[len(data) :], tail)
            for s in rtl:
                record.update(f"{phase} {s.pins} {s.lamps} {s.state}\n".encode())
        if c["clock"]:
            spec = read(folder / "osc.json")
            ring = readings(folder, "run-trace", ports)
            need(len(ring) == c["clock"]["edges"] and ports.clock, "clock count")
            words = clock_program(ring, addresses, spec.get("reset"))
            values = run(work, words)
            # Every recorded edge is sampled after driving a complete high-low pulse.
            first_low = len(words) - 2 * len(ring) + 1
            predicted = values[first_low::2]
            match(ports, "clock", predicted, ring)
            for s in predicted:
                record.update(f"clock {s.pins} {s.lamps} {s.state}\n".encode())
    need(c["sampled_vectors"] == 2 * c["samples_per_load"], "manual total")
    count = c["sampled_vectors"] + len(saved) + len(ring)
    return dict(
        top=ports.top,
        manual=c["sampled_vectors"],
        retained=len(saved),
        automatic=len(ring),
        samples=count,
        lamp_bits=count * len(ports.outputs),
        state_bits=count * len(ports.state),
        rtl_sha256=signature,
        archive_sha256=c["archive_sha256"],
        replay_sha256=record.hexdigest(),
    )


def suite(root, only=()):
    records = []
    for relative in studio.TEMPLATES:
        top = Path(relative).stem
        if only and top not in only:
            continue
        reference = (
            (root / "examples" / (relative + ".sv"))
            .read_text(encoding="utf-8-sig")
            .encode()
        )
        row = replay(root / "build/template-validation" / top, reference)
        print(
            "PASS",
            top,
            row["samples"],
            "samples",
            row["lamp_bits"] + row["state_bits"],
            "bits",
            flush=True,
        )
        records.append(row)
    need(records and (not only or len(records) == len(set(only))), "invalid selection")
    totals = {
        k: sum(row[k] for row in records)
        for k in (
            "manual",
            "retained",
            "automatic",
            "samples",
            "lamp_bits",
            "state_bits",
        )
    }
    return dict(
        format="minechip/rtl-replay-1",
        simulator="Icarus Verilog",
        initial_q=0,
        count=len(records),
        totals=totals,
        projects=records,
    )


def main(args=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--only", nargs="+", help="replay selected tops only")
    cli.add_argument(
        "--write", action="store_true", help="publish the complete replay summary"
    )
    opt = cli.parse_args(args)
    need(not (opt.write and opt.only), "cannot publish partial results")
    summary = suite(ROOT, opt.only)
    file = ROOT / "build/template-validation/rtl-replay.json"
    if opt.write:
        file.write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf8", newline="\n"
        )
    elif file.exists() and not opt.only:
        need(read(file) == summary, "published Icarus replay summary changed")
    print("PASS", summary["count"], summary["totals"])


if __name__ == "__main__":
    main()
