"""Adapters for two independent ABC libraries into Weave's physical cells."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from rededa import fabric, gold, rtl
from rededa.frontend import trim
from rededa.logic import Logic


def abc(path: Path, top: str, out: Path):
    """Map a common Yosys pre-ABC netlist twice; consume neither result as gold."""
    if not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*", top):
        raise ValueError("expected a simple top name")
    out.mkdir(parents=True, exist_ok=True)
    (out / "input.sv").write_bytes(path.read_bytes())
    script = f"""read_verilog -sv input.sv
synth -flatten -noabc -top {top}
check -assert
design -save before_abc
abc -g simple
clean
check -assert
write_json simple.json
design -load before_abc
abc -g AND,NAND
clean
check -assert
write_json binary.json
"""
    (out / "map.ys").write_text(script, encoding="ascii", newline="\n")
    exe = shutil.which("yosys")
    if not exe:
        raise ValueError("benchmark requires Yosys with ABC")
    result = subprocess.run(
        [exe, "-s", "map.ys"], cwd=out, capture_output=True, timeout=120, check=False
    )
    if result.returncode:
        why = (
            (result.stdout + result.stderr)
            .decode("utf8", "replace")
            .replace("\x00", "")
        )
        raise ValueError("ABC failed: " + why[-1200:])
    notes = result.stdout.decode("utf8", "replace")
    transcript = [
        row
        for row in notes.splitlines()
        if "ABC RESULTS:" in row
        or "ABC: UC Berkeley" in row
        or "ABC: ABC command" in row
        or row.startswith("Yosys ")
    ]
    (out / "map.log").write_text(
        "\n".join(transcript) + "\n", encoding="utf8", newline="\n"
    )
    nets = {}
    for mode in ("binary", "simple"):
        source = json.loads((out / f"{mode}.json").read_text(encoding="utf8"))
        g = gold.decode(source["modules"][top], (), tool=source["creator"])
        if g.clock or g.state:
            raise ValueError("only combinational cells belong in this benchmark")
        nets[mode] = g
    return nets


def _get(table, x):
    if x not in table:
        raise ValueError(f"undefined ABC signal {x!r}")
    return table[x]


def direct(net):
    """Literal two-input baseline. Retain NOTs and the ABC gate boundaries."""
    c = fabric.Circuit({k: i + 2 for i, k in enumerate(net.inputs)}, {}, None)
    pins = {v: c.inputs[k] for k, v in net.inputs.items()}
    for key in ("0", "1"):
        pins[key] = int(key)
    used = set()

    def pin(v):
        p = _get(pins, v)
        used.add(p)
        return p

    for i, (node, op, args) in enumerate(net.gates, 2 + len(c.inputs)):
        if op not in {"AND", "NAND", "BUF", "NOT"}:
            raise ValueError(f"not an ABC AND,NAND cell: {op}")
        c.gates[i] = fabric.Gate(tuple(map(pin, args)), op in ("NAND", "NOT"))
        pins[node] = i
    c.outputs = {k: pin(v) for k, v in net.outputs.items()}
    c.ties = {t: t for t in (0, 1) if t in used}
    return c


def graph(net):
    """Normalize a mapped ABC DAG to the same signed OR/XOR interface as Slang."""
    g = rtl.Graph()
    values = {"0": -1, "1": 1}
    for name, v in net.inputs.items():
        values[v] = g.inputs[name] = g.make("IN", name)
    logic = Logic(g, "auto")
    for node, op, args in net.gates:
        pins = [_get(values, x) for x in args]
        if op in ("BUF", "NOT"):
            v = pins[0] if op == "BUF" else -pins[0]
        elif op in ("AND", "OR", "XOR", "NAND", "NOR", "XNOR"):
            base = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}.get(op, op)
            v = g.make(base, *pins)
            if base != op:
                v = -v
        elif op in ("ANDNOT", "ORNOT"):
            v = g.make(op[:-3], pins[0], -pins[1])
        elif op in ("MUX", "NMUX"):
            a, b, s = pins
            v = logic.mux(s, b, a)
            if op == "NMUX":
                v = -v
        elif op in ("AOI3", "OAI3", "AOI4", "OAI4"):
            inner, outer = ("AND", "OR") if op[0] == "A" else ("OR", "AND")
            tail = pins[2] if len(pins) == 3 else g.make(inner, *pins[2:])
            v = -g.make(outer, g.make(inner, *pins[:2]), tail)
        else:
            raise ValueError(f"unmodeled ABC primitive {op}")
        values[node] = v
    g.outputs = {k: _get(values, v) for k, v in net.outputs.items()}
    return trim(g)


def canonical(c, interface, fanin):
    """Renumber equivalent structures consistently for the router's tie breaks.

    Reordering is restricted to independent gates and commutative input lists.
    Duplicate gates are retained. No sharing or phase rewriting occurs here.
    """
    if (
        c.clock
        or c.state
        or c.next
        or c.inputs.keys() != interface.inputs.keys()
        or c.outputs.keys() != interface.outputs.keys()
    ):
        raise ValueError("combinational interface mismatch")
    ports = {k: i + 2 for i, k in enumerate(interface.inputs)}
    result = fabric.Circuit(ports, {}, None, ties=dict(sorted(c.ties.items())))
    table = {c.inputs[k]: i for k, i in ports.items()}
    table.update(c.ties)
    if len(table) != len(ports) + len(c.ties):
        raise ValueError("aliased primary sources")
    depth = dict.fromkeys(table, 0)
    signature = {n: hashlib.sha256(str(table[n]).encode()).digest() for n in table}
    for n, gate in c.gates.items():
        if (
            not 1 <= len(gate.args) <= fanin
            or n in depth
            or any(p not in depth for p in gate.args)
        ):
            raise ValueError("invalid fanin or unordered physical cell")
        depth[n] = 1 + max(depth[p] for p in gate.args)
        sig = gate.kind.encode() + b"".join(sorted(signature[p] for p in gate.args))
        signature[n] = hashlib.sha256(sig).digest()
    for i, n in enumerate(
        sorted(c.gates, key=lambda k: (depth[k], signature[k])), 2 + len(ports)
    ):
        cell = c.gates[n]
        result.gates[i] = fabric.Gate(
            tuple(sorted(table[k] for k in cell.args)), cell.inv
        )
        table[n] = i
    result.outputs = {k: table[c.outputs[k]] for k in interface.outputs}
    return result


def variants(path, top, out, pdk):
    native = rtl.read_design(path, top, adder="auto", case_style="priority")
    if native.clock or native.state_bits:
        raise ValueError("benchmark expects combinational RTL")
    mapped = abc(path, top, out)
    modes = ("factor", "parity", "sop", "cut3", "cut4d")
    fanin = pdk["fanin"]
    result = {}
    for name, fn in (("weave", native), ("abc-simple", graph(mapped["simple"]))):
        result[name] = {
            mode: canonical(fabric.cover(fn, mode, fanin), native, fanin)
            for mode in modes
        }
    binary = mapped["binary"]
    result["abc-binary"] = {
        "direct": canonical(direct(binary), native, fanin),
        "factor": canonical(
            fabric.cover(graph(binary), "factor", fanin), native, fanin
        ),
    }
    info = {
        "yosys": binary.tool,
        "inputs": list(native.inputs),
        "outputs": list(native.outputs),
        "abc_cells": {
            key: dict(Counter(op for _, op, _ in net.gates))
            for key, net in mapped.items()
        },
    }
    return result, info
