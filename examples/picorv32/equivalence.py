"""Optional independent, all-input, one-step PicoRV32 comparison using Yosys.

This standalone check is outside the MineChip synthesis and RedProof path.
It compares *behavioral* case priority in both Verilog inputs. A parallel_case
hint would let a synthesizer choose other values for contradictory decoder
flags, which the unconstrained starting registers can contain. The sole
full_case-only word-size case keeps its invalid fourth encoding as a don't-care.
All such undefined values are resolved to zero after memory lowering.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

from .prepare import HERE, ORIGINAL, REVISION, check

INPUTS = dict(clk=1, resetn=1, mem_ready=1, mem_rdata=32)
OUTPUTS = dict(trap=1, mem_valid=1, mem_instr=1, mem_addr=32, mem_wdata=32, mem_wstrb=4)
COMBINATIONAL = {
    "$add",
    "$and",
    "$eq",
    "$logic_and",
    "$logic_not",
    "$logic_or",
    "$lt",
    "$mux",
    "$ne",
    "$neg",
    "$not",
    "$or",
    "$pmux",
    "$reduce_and",
    "$reduce_bool",
    "$reduce_or",
    "$scopeinfo",
    "$shl",
    "$sub",
    "$xor",
}
WRAPPER = HERE / "proof_wrap.sv"


def expect(condition, msg):
    if not condition:
        raise ValueError(msg)


def priority_source(raw):
    """Ignore only synthesis hints. Retain every behavioral statement."""
    text, removed = re.subn(rb"\(\* parallel_case(?:, full_case)? \*\)", b"", raw)
    expect(removed == 16 and text.count(b"(* full_case *)") == 1, "unexpected upstream hints")
    return text


def script(top, source):
    return f"""read_verilog -sv {source} proof_wrap.sv
hierarchy -check -top pico_wrap
flatten
proc -norom
memory_collect
memory_map
setundef -zero
opt -full
dffunmap
opt_clean
check -assert
rename pico_wrap {top}
write_json {top}.json
design -reset
"""


def miter(gate, *, fault=False):
    option = "-falsify" if fault else "-verify"
    return f"""read_json gold_cut.json
read_json {gate}.json
miter -equiv -make_outputs -flatten gold gate pair
hierarchy -check -top pair
opt -full
check -assert
sat {option} -prove trigger 0 -show in_resetn
"""


def extract(tree, name):
    """Remove each rising-edge DFF, retaining exactly its Q and D net IDs."""
    expect(list(tree["modules"]) == [name], "expected one flattened module")
    module = tree["modules"][name]
    ports = module["ports"]
    for direction, group in (("input", INPUTS), ("output", OUTPUTS)):
        actual = {
            k: len(port["bits"]) for k, port in ports.items() if port["direction"] == direction
        }
        expect(actual == group, f"{name} {direction} interface differs")
    expect(set(ports) == (INPUTS.keys() | OUTPUTS.keys()), "unexpected port")
    flops = {}
    for k, cell in list(module["cells"].items()):
        if cell["type"] in COMBINATIONAL:
            continue
        expect(cell["type"] == "$dff", f"unexpected state or cell {cell['type']}")
        pins = cell["connections"]
        expect(
            pins["CLK"] == ports["clk"]["bits"] and int(cell["parameters"]["CLK_POLARITY"], 2) == 1,
            "expected rising edge on clk",
        )
        for q, d in zip(pins["Q"], pins["D"], strict=True):
            expect(type(q) is int and q not in flops, "multiple Q drivers")
            expect(type(d) is int or d in ("0", "1"), "unknown D")
            flops[q] = d
        del module["cells"][k]
    # Use interface and storage names ahead of debug and PCPI aliases
    # present only in the upstream module. Never pair bits by net ID.
    names = {}

    def priority(item):
        wire = item[0]
        return wire.startswith(("cpu.dbg_", "cpu.pcpi_")), wire not in ports, wire

    for wire, signal in sorted(module["netnames"].items(), key=priority):
        if signal["hide_name"]:
            continue
        for bit, net in enumerate(signal["bits"], signal.get("offset", 0)):
            if net in flops:
                names.setdefault(net, (wire, bit))
    expect(names.keys() == flops.keys(), "unmatched state bit")
    pairs = {key: (q, flops[q]) for q, key in names.items()}
    expect(len(pairs) == len(flops), "ambiguous state mapping")
    return module, pairs


def expose(module, name, direction, bits):
    expect(name not in module["ports"] and name not in module["netnames"], "cut port collision")
    module["ports"][name] = dict(bits=bits, direction=direction)
    module["netnames"][name] = dict(hide_name=0, bits=bits, attributes={})


def cut(gold, gate):
    """Compare all common next-state bits and the complete native bus.

    The original register file can retain an unobservable x0 storage word.
    Its present value is free on the gold side, so a dependence on *any*
    of those bits would be visible to the solver.
    """
    gm, gf = extract(gold, "gold")
    rm, rf = extract(gate, "gate")
    x0 = sorted(gf.keys() - rf.keys())
    expect(not rf.keys() - gf.keys(), "adapter introduced unmatched state")
    expect(not x0 or set(x0) == {("cpu.cpuregs[0]", i) for i in range(32)}, "lost CPU state")
    expect(
        {(f"cpu.cpuregs[{r}]", j) for r in range(1, 32) for j in range(32)} <= rf.keys(),
        "incomplete register file",
    )
    keys = sorted(rf)
    for module, ff in ((gm, gf), (rm, rf)):
        expose(module, "current", "input", [ff[k][0] for k in keys])
        expose(module, "following", "output", [ff[k][1] for k in keys])
    if x0:
        expose(gm, "ignored_x0", "input", [gf[k][0] for k in x0])
        largest = max(n for w in rm["netnames"].values() for n in w["bits"] if type(n) is int)
        expose(rm, "ignored_x0", "input", list(range(largest + 1, largest + 1 + len(x0))))
    return keys, len(x0)


def dump(path, data):
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode("utf8"))


def prove(out):
    executable = shutil.which("yosys")
    if not executable:
        raise RuntimeError("this optional comparison requires Yosys on PATH")
    adapter = check()
    work = Path(out).resolve()
    work.mkdir(parents=True, exist_ok=False)
    (work / "original.v").write_bytes(priority_source(ORIGINAL.read_bytes()))
    shutil.copyfile(WRAPPER, work / WRAPPER.name)
    shutil.copyfile(adapter, work / adapter.name)

    def yosys(label, commands):
        (work / f"{label}.ys").write_bytes(commands.encode("ascii"))
        log = work / f"{label}.log"
        with log.open("wb") as file:
            result = subprocess.run(
                [executable, "-Q", "-T", "-s", f"{label}.ys"],
                cwd=work,
                stdout=file,
                stderr=subprocess.STDOUT,
                timeout=240,
            )
        expect(result.returncode == 0, f"{label} failed, see {log}")
        return log.read_text(encoding="utf8", errors="replace")

    yosys("lower", script("gold", "-DORIGINAL original.v") + script("gate", adapter.name))
    gold, gate = (json.loads((work / f"{n}.json").read_bytes()) for n in ("gold", "gate"))
    keys, x0 = cut(gold, gate)
    dump(work / "matched.json", keys)
    dump(work / "gold_cut.json", gold)
    dump(work / "gate_cut.json", gate)
    text = yosys("compare", miter("gate_cut"))
    expect("SAT proof finished - no model found: SUCCESS!" in text, "no equivalence result")
    # Negative control on an independent copy. Forcing next x31[0] low
    # must yield a counterexample with a matching present state.
    index = keys.index(("cpu.cpuregs[31]", 0))
    gate["modules"]["gate"]["ports"]["following"]["bits"][index] = "0"
    dump(work / "fault_gate.json", gate)
    text = yosys("control", miter("fault_gate", fault=True))
    expect("SAT proof finished - model found: FAIL!" in text, "missed stuck-at fault")
    result = dict(
        status="PROVED",
        engine="yosys-sat",
        scope="single rising edge, matching Q, all bus inputs, two-state behavioral case priority",
        undefined="zero including invalid mem_wordsize",
        upstream=REVISION,
        sha256={
            f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in (ORIGINAL, adapter, WRAPPER)
        },
        common_state_bits=len(keys),
        unconstrained_unused_x0_bits=x0,
        bus_output_bits=sum(OUTPUTS.values()),
        negative_control="DETECTED: next x31[0] stuck at zero",
    )
    dump(work / "summary.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new evidence directory")
    result = prove(**vars(parser.parse_args()))
    print(
        result["status"],
        result["common_state_bits"],
        "next-state bits and",
        result["bus_output_bits"],
        "output bits.",
        result["negative_control"],
    )
