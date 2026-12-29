"""Optional local ABC mapping of Weave's combinational transition relation.

This is a separate producer of physical circuit candidates. It never elaborates
the user's RTL a second time or passes it to a script. The independent gold
elaboration and post-layout proof still have to be run by the signoff flow.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path

from .. import fabric, rtl, selection

_LIBRARIES = {
    "simple": "simple",
    "binary": "AND,NAND",
    "gates": "gates",
    "cmos": "cmos",
}
_RECIPES = {
    **{
        f"abc-simple-{mode}": ("simple", mode)
        for mode in ("factor", "parity", "sop", "cut3", "cut4d")
    },
    "abc-binary-direct": ("binary", "direct"),
    "abc-binary-factor": ("binary", "factor"),
    "abc-gates-guard": ("gates", "select-guard"),
    "abc-cmos-kernel": ("cmos", "select-kernel-care"),
}
MODES = tuple(_RECIPES)
_TOP = "rededa_transition"
_PINS = {
    **dict.fromkeys(("BUF", "NOT"), "A"),
    **dict.fromkeys(
        ("AND", "OR", "NAND", "NOR", "XOR", "XNOR", "ANDNOT", "ORNOT"), "AB"
    ),
    **dict.fromkeys(("MUX", "NMUX"), "ABS"),
    **dict.fromkeys(("AOI3", "OAI3"), "ABC"),
    **dict.fromkeys(("AOI4", "OAI4"), "ABCD"),
}


def _cut(g):
    """Serialize only validated Boolean operators and generated identifiers."""
    if (
        g.state_bits.keys() != g.next_bits.keys()
        or (g.clock is not None and (not isinstance(g.clock, str) or not g.clock))
        or bool(g.state_bits) != bool(g.clock)
        or g.clock in g.inputs
        or not g.inputs.keys().isdisjoint(g.state_bits)
    ):
        raise ValueError("ABC needs matching Q/D names and a single clock for state")
    sources = [*g.inputs.values(), *g.state_bits.values()]
    sinks = [*g.outputs.values(), *g.next_bits.values()]
    if not sinks:
        raise ValueError("ABC needs at least one output or next-state bit")
    if len(set(sources)) != len(sources) or any(
        type(v) is not int or v <= 1 for v in sources
    ):
        raise ValueError("aliased or invalid primary inputs")
    labels = {n: f"i{j}" for j, n in enumerate(sources)}
    if {
        n for n, (op, _) in g.nodes.items() if op == "IN"
    } != labels.keys() or g.nodes.get(1) != ("TRUE", ()):
        raise ValueError("ABC input boundary does not match the RTL sources")
    ports = ["input " + p for p in labels.values()] + [
        f"output z{i}" for i in range(len(sinks))
    ]
    lines = [f"module {_TOP}(\n  " + ",\n  ".join(ports) + "\n);"]

    def literal(v):
        if type(v) is not int or not v:
            raise ValueError("invalid RTL literal")
        if abs(v) == 1:
            return "1'b1" if v > 0 else "1'b0"
        if abs(v) not in labels:
            raise ValueError("missing or unordered RTL driver")
        return ("~" if v < 0 else "") + labels[abs(v)]

    for n, (op, args) in g.nodes.items():
        if type(n) is not int or n <= 0:
            raise ValueError("invalid RTL node")
        if n == 1 or op == "IN":
            continue
        if op == "XOR" and len(args) == 2:
            rhs = f"{literal(args[0])} ^ {literal(args[1])}"
        elif op == "OR" and args:
            rhs = "|{" + ", ".join(map(literal, args)) + "}"
        else:
            raise ValueError("ABC expects a signed OR/XOR graph")
        labels[n] = f"t{n}"
        lines.append(f"wire t{n} = {rhs};")
    lines.extend(f"assign z{i} = {literal(v)};" for i, v in enumerate(sinks))
    return "\n".join([*lines, "endmodule", ""])


def _script():
    # Every run starts each ABC library from one identical pre-ABC snapshot.
    # No caller strings or paths are interpolated in the script.
    lines = [
        "read_verilog cut.v",
        f"synth -flatten -noabc -top {_TOP}",
        "check -assert",
        "design -save common",
    ]
    for library, types in _LIBRARIES.items():
        lines.extend(
            (
                "design -load common",
                "abc -g " + types,
                "clean",
                "check -assert",
                f"write_json {library}.json",
            )
        )
    return "\n".join([*lines, ""])


@dataclass
class _Net:
    inputs: dict[str, int]
    outputs: dict[str, int | str]
    gates: list[tuple[int, str, tuple[int | str, ...]]]


def _decode(doc, nin, nout):
    """Decode only the scalar combinational subset emitted by these scripts."""

    def bit(pins, *, driver=False):
        if isinstance(pins, list) and len(pins) == 1:
            v = pins[0]
            if type(v) is int and v >= 2:
                return v
            if not driver and v in ("0", "1"):
                return v
        raise ValueError("ABC returned an undefined, aliased or non-scalar pin")

    mod = doc["modules"][_TOP]
    ports = mod["ports"]
    inputs = {f"i{i}": None for i in range(nin)}
    outputs = {f"z{i}": None for i in range(nout)}
    if ports.keys() != inputs.keys() | outputs.keys():
        raise ValueError("ABC changed the cut boundary")
    for fields, direction in ((inputs, "input"), (outputs, "output")):
        for name in fields:
            if ports[name]["direction"] != direction:
                raise ValueError("ABC changed port direction")
            fields[name] = bit(ports[name]["bits"], driver=direction == "input")
    drivers = set(inputs.values())
    if len(drivers) != nin:
        raise ValueError("ABC aliased primary inputs")
    cells = {}
    for cell in mod["cells"].values():
        kind = cell["type"]
        op = kind[2:-1]
        if op not in _PINS or kind != f"$_{op}_":
            raise ValueError(f"unsupported ABC primitive {kind}")
        pins = cell["connections"]
        if pins.keys() != set(_PINS[op] + "Y"):
            raise ValueError(f"unexpected {kind} pins")
        node = bit(pins["Y"], driver=True)
        if node in drivers or node in cells:
            raise ValueError("multiple ABC drivers")
        cells[node] = (op, tuple(bit(pins[k]) for k in _PINS[op]))
    known = drivers | cells.keys() | {"0", "1"}
    if not known.issuperset(outputs.values()):
        raise ValueError("undriven ABC output")
    order = TopologicalSorter()
    for node in sorted(cells):
        _, args = cells[node]
        if not known.issuperset(args):
            raise ValueError("undriven ABC input")
        order.add(node, *(v for v in args if v in cells))
    return _Net(inputs, outputs, [(n, *cells[n]) for n in order.static_order()])


def _primitive(g, op, pins):
    if op in ("NOT", "BUF"):
        return -pins[0] if op == "NOT" else pins[0]
    if op in ("MUX", "NMUX"):
        a, b, s = pins
        y = g.make("OR", g.make("AND", -s, a), g.make("AND", s, b))
        return y if op == "MUX" else -y
    if op in ("AOI3", "OAI3", "AOI4", "OAI4"):
        inner, outer = ("AND", "OR") if op.startswith("A") else ("OR", "AND")
        left = g.make(inner, *pins[:2])
        right = g.make(inner, *pins[2:]) if len(pins) == 4 else pins[2]
        return -g.make(outer, left, right)
    if op in ("ANDNOT", "ORNOT"):
        return g.make(op[:-3], pins[0], -pins[1])
    base = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}.get(op, op)
    if base not in ("AND", "OR", "XOR"):
        raise ValueError(f"unsupported ABC operation {op}")
    result = g.make(base, *pins)
    return result if base == op else -result


def _graph(net):
    g = rtl.Graph()
    values = {"0": -1, "1": 1}
    for name, v in net.inputs.items():
        values[v] = g.inputs[name] = g.make("IN", name)
    for n, op, args in net.gates:
        values[n] = _primitive(g, op, tuple(values[v] for v in args))
    g.outputs = {k: values[v] for k, v in net.outputs.items()}
    return g


def _direct(net):
    c = fabric.Circuit(net.inputs.copy(), {}, None)

    def pin(v):
        if v in ("0", "1"):
            v = int(v)
            c.ties[v] = v
        return v

    for n, op, args in net.gates:
        if op not in ("AND", "NAND", "BUF", "NOT"):
            raise ValueError(f"unexpected {op} in binary ABC library")
        c.gates[n] = fabric.Gate(tuple(map(pin, args)), op in ("NAND", "NOT"))
    c.outputs = {k: pin(v) for k, v in net.outputs.items()}
    return c


def _restore(g, c, fanin):
    """Restore original source IDs and independent flip-flop egresses.

    Structural ordering reduces sensitivity to Yosys-generated names and IDs
    when the router breaks ties or a saved floorplan is replayed.
    """
    result = fabric.Circuit(
        dict(g.inputs), dict(g.state_bits), g.clock, ties=dict(sorted(c.ties.items()))
    )
    sources = [*g.inputs.values(), *g.state_bits.values()]
    old = {c.inputs[f"i{j}"]: v for j, v in enumerate(sources)}
    old.update(c.ties)
    level = dict.fromkeys(old, 0)
    signature = {v: hashlib.sha256(str(v2).encode()).digest() for v, v2 in old.items()}
    for n, gate in c.gates.items():
        if (
            n in old
            or not 1 <= len(gate.args) <= fanin
            or any(p not in level for p in gate.args)
        ):
            raise ValueError("illegal mapped ABC cell")
        level[n] = 1 + max(level[p] for p in gate.args)
        data = gate.kind.encode() + b"".join(sorted(signature[p] for p in gate.args))
        signature[n] = hashlib.sha256(data).digest()
    node = max([1, *sources])
    for n in sorted(c.gates, key=lambda v: (level[v], signature[v])):
        gate = c.gates[n]
        node += 1
        old[n] = node
        result.gates[node] = fabric.Gate(
            tuple(sorted(old[p] for p in gate.args)), gate.inv
        )
    outs = [old[c.outputs[f"z{i}"]] for i in range(len(c.outputs))]
    result.outputs = dict(zip(g.outputs, outs[: len(g.outputs)], strict=True))
    occupied = set(result.outputs.values())
    for name, v in zip(g.next_bits, outs[len(g.outputs) :], strict=True):
        if v in occupied:
            node += 1
            result.gates[node] = fabric.Gate((v,))
            v = node
        occupied.add(v)
        result.next[name] = v
    return result


def _invoke(work):
    exe = shutil.which("yosys")
    if not exe:
        raise ValueError("ABC mapping needs a local Yosys installation with ABC")
    env = dict(
        os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1"
    )
    try:
        run = subprocess.run(
            [exe, "-s", "map.ys"],
            cwd=work,
            capture_output=True,
            timeout=120,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Yosys/ABC mapping exceeded 120 seconds") from exc
    except OSError as exc:
        raise ValueError(f"Yosys/ABC could not start: {exc}") from exc
    if run.returncode:
        tail = (
            (run.stdout + run.stderr)
            .decode("utf8", "replace")
            .replace("\x00", "")[-1600:]
        )
        raise ValueError(f"Yosys/ABC mapping failed ({run.returncode}): {tail}")
    lines = run.stdout.decode("utf8", "replace").splitlines()
    logs = [
        line
        for line in lines
        if line.startswith(
            ("Yosys ", "ABC: UC Berkeley", "ABC: ABC command", "ABC RESULTS:")
        )
    ]
    (work / "map.log").write_text("\n".join(logs) + "\n", encoding="utf8", newline="\n")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _publish(work, target, g, fanin, tool, candidates, skipped):
    # Never execute a pre-existing script or read an old mapping as a result.
    # A repeat may use the same destination only for a byte-identical run.
    manifest = {
        "format": "rededa/abcmap-1",
        "tool": tool,
        "fanin": fanin,
        "clock": g.clock,
        "inputs": list(g.inputs.items()),
        "state": list(g.state_bits.items()),
        "outputs": list(g.outputs.items()),
        "next": list(g.next_bits.items()),
        "modes": {
            mode: _digest(json.dumps(c.as_dict(), separators=(",", ":")).encode())
            for mode, c in candidates.items()
        },
        "skipped": skipped,
    }
    files = ["cut.v", "map.ys", "map.log", *(f"{lib}.json" for lib in _LIBRARIES)]
    manifest["sha256"] = {name: _digest((work / name).read_bytes()) for name in files}
    (work / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    files.append("manifest.json")
    target.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError("ABC evidence folder cannot be a symlink")
    if any(target.iterdir()):
        if not all(
            (target / name).is_file()
            and not (target / name).is_symlink()
            and (target / name).read_bytes() == (work / name).read_bytes()
            for name in files
        ):
            raise ValueError(
                "use an empty ABC evidence directory or an identical previous run"
            )
        return
    for name in files:
        with (target / name).open("xb") as f:
            f.write((work / name).read_bytes())


def _map(g, fanin, modes, workdir=None):
    if type(fanin) is not int or not 2 <= fanin <= 8:
        raise ValueError("ABC expects fanin in [2, 8]")
    source = _cut(g)
    with tempfile.TemporaryDirectory(prefix="rededa-abc-") as tmp:
        work = Path(tmp)
        (work / "cut.v").write_text(source, encoding="ascii", newline="\n")
        (work / "map.ys").write_text(_script(), encoding="ascii", newline="\n")
        _invoke(work)
        graphs = {}
        result = {}
        skipped = {}
        nets = {}
        tool = None
        for mode in modes:
            library, recipe = _RECIPES[mode]
            if library not in nets:
                try:
                    data = json.loads((work / f"{library}.json").read_bytes())
                    nets[library] = _decode(
                        data,
                        len(g.inputs) + len(g.state_bits),
                        len(g.outputs) + len(g.next_bits),
                    )
                    tool = data["creator"]
                except (
                    OSError,
                    KeyError,
                    TypeError,
                    IndexError,
                    ValueError,
                    AttributeError,
                ) as exc:
                    raise ValueError(f"invalid ABC {library} netlist: {exc}") from exc
            if recipe == "direct":
                mapped = _direct(nets[library])
            else:
                if library not in graphs:
                    graphs[library] = _graph(nets[library])
                graph = graphs[library]
                if recipe.startswith("select-"):
                    mapped = selection.cover(graph, recipe, fanin)
                else:
                    try:
                        mapped = selection._native(graph, recipe, fanin)
                    except RecursionError as exc:
                        if not recipe.startswith("cut") or len(modes) == 1:
                            raise ValueError(
                                f"{mode} exceeded the native covering depth"
                            ) from exc
                        skipped[mode] = "cut enumeration depth exceeded"
                        continue
            result[mode] = _restore(g, mapped, fanin)
        if workdir is not None:
            _publish(work, Path(workdir), g, fanin, tool, result, skipped)
        return result


def candidates(g: rtl.Graph, fanin=6, *, workdir=None) -> dict[str, fabric.Circuit]:
    """Build optional ABC and hybrid candidates from a single local invocation.

    The default leaves no artifacts. Supply a dedicated empty directory to
    retain the generated transition logic, ABC script, logs and cell netlists.
    """
    return _map(g, fanin, MODES, workdir)


def cover(g: rtl.Graph, mode: str, fanin=6) -> fabric.Circuit:
    """Rebuild one named candidate using the same deterministic mapping script."""
    if mode not in MODES:
        raise ValueError(f"unknown ABC recipe {mode!r}")
    return _map(g, fanin, (mode,))[mode]
