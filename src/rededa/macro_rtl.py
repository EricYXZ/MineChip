"""Slang hierarchy boundary for ROM and single-write SRAM macro instances.

Cut every asynchronous read bus into virtual inputs, and expose the drives of
all memory pins as virtual outputs. Combinational scheduling follows only the
read-address cones. Writes see the pre-edge contents, and commit together.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property
from graphlib import CycleError, TopologicalSorter

import pyslang as sl
from pyslang import ast as A

from . import frontend
from .rtl import Graph

_GENERIC = {"rededa_sram": "sram", "rededa_rom": "rom", "rededa_sram_1r1w": "sram_1r1w",
            "rededa_sram_2r1w": "sram_2r1w"}
_GENERIC.update({"minechip_"+kind:kind for kind in tuple(_GENERIC.values())})
_MODULE = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")


def _bus(name, width):
    return [name] if width == 1 else [f"{name}[{bit}]" for bit in range(width)]


@dataclass(frozen=True)
class _Spec:
    module: str
    kind: str
    depth: int
    width: int

    def __post_init__(self):
        if not isinstance(self.module, str) or not _MODULE.fullmatch(self.module):
            raise ValueError("expected a simple macro module name")
        if self.kind not in _GENERIC.values() or (
            self.module in _GENERIC and self.kind != _GENERIC[self.module]
        ):
            raise ValueError(f"{self.module}: expected sram, sram_1r1w, sram_2r1w or rom macro kind")
        if (
            type(self.depth) is not int
            or self.depth < 2
            or type(self.width) is not int
            or self.width < 1
        ):
            raise ValueError(f"{self.module}: depth >= 2 and width >= 1 are required")

    @property
    def aw(self):
        return (self.depth - 1).bit_length()

    @property
    def inputs(self):
        if self.kind=="sram_2r1w":
            return ["we",*_bus("waddr",self.aw),*_bus("din",self.width),*_bus("raddr0",self.aw),*_bus("raddr1",self.aw)]
        if self.kind=="sram_1r1w":
            return ["we",*_bus("waddr",self.aw),*_bus("din",self.width),*_bus("raddr",self.aw)]
        addr = _bus("addr", self.aw)
        return ["we", *addr, *_bus("din", self.width)] if self.kind == "sram" else addr

    @property
    def outputs(self):
        if self.kind=="sram_2r1w":
            return [*_bus("dout0",self.width),*_bus("dout1",self.width)]
        return _bus("dout" if self.kind != "rom" else "data", self.width)

    def declaration(self):
        param = ""
        a, w = str(self.aw - 1), str(self.width - 1)
        if self.module in _GENERIC:
            param = f" #(parameter integer DEPTH = {self.depth}, WIDTH = {self.width}"
            if self.kind == "rom":
                param += ", parameter [DEPTH*WIDTH-1:0] INIT = 0"
            param += ")"
            a, w = "$clog2(DEPTH)-1", "WIDTH-1"
        addr = f"input wire [{a}:0] addr"
        if self.kind == "sram_2r1w":
            ports = ["input wire clk","input wire we",f"input wire [{a}:0] waddr",
                     f"input wire [{w}:0] din",f"input wire [{a}:0] raddr0",f"input wire [{a}:0] raddr1",
                     f"output wire [{w}:0] dout0",f"output wire [{w}:0] dout1"]
        elif self.kind == "sram_1r1w":
            ports = ["input wire clk","input wire we",f"input wire [{a}:0] waddr",
                     f"input wire [{w}:0] din",f"input wire [{a}:0] raddr",f"output wire [{w}:0] dout"]
        elif self.kind == "sram":
            ports = [
                "input wire clk",
                "input wire we",
                addr,
                f"input wire [{w}:0] din",
                f"output wire [{w}:0] dout",
            ]
        else:
            ports = [addr, f"output wire [{w}:0] data"]
        return (
            f"(* blackbox *) module {self.module}{param} ("
            + ", ".join(ports)
            + ");\nendmodule\n"
        )


def _catalog(macros):
    specs = {}
    for item in macros:
        if not isinstance(item, dict):
            raise TypeError("a macro descriptor must be a dictionary")
        spec = _Spec(
            item.get("module"),
            str(item.get("kind", "")).lower(),
            item.get("depth"),
            item.get("width"),
        )
        if spec.module in specs:
            raise ValueError(f"duplicate macro module {spec.module}")
        for key, expected in (("inputs", spec.inputs), ("outputs", spec.outputs)):
            if key in item:
                actual = list(item[key])
                if key == "inputs" and spec.kind != "rom" and "clk" in actual:
                    actual.remove("clk")
                if actual != expected:
                    raise ValueError(
                        f"{spec.module}: incorrect {key} pin names or order"
                    )
        specs[spec.module] = spec
    for module, kind in _GENERIC.items():
        specs.setdefault(module, _Spec(module, kind, 16, 8))
    return specs


def blackboxes(macros):
    """Emit declarations accepted by Slang and Yosys. Excludes behavioral models."""
    return "\n".join(spec.declaration() for spec in _catalog(macros).values())


@dataclass
class MacroInstance:
    path: str
    module: str
    kind: str
    depth: int
    width: int
    inputs: dict[str, str]
    outputs: dict[str, str]
    clock: str | None = None
    words: tuple[int, ...] = ()

    @cached_property
    def state(self):
        if self.kind == "rom":
            return {}
        return {
            pin: f"{self.path}.{pin}"
            for row in range(self.depth)
            for pin in _bus(f"mem[{row}]", self.width)
        }

    @property
    def addr(self):
        if self.kind=="sram_2r1w":
            return [self.inputs[pin] for b in ("raddr0","raddr1")
                    for pin in _bus(b,(self.depth-1).bit_length())]
        bus="raddr" if self.kind=="sram_1r1w" else "addr"
        return [self.inputs[pin] for pin in _bus(bus, (self.depth - 1).bit_length())]


@dataclass
class Island:
    level: int
    graph: Graph
    reads: list[str]
    sources: dict[str, str | None]


@dataclass
class SplitDesign:
    top: str
    inputs: list[str]
    outputs: list[str]
    clock: str | None
    instances: list[MacroInstance]
    graph: Graph
    islands: list[Island]
    registers: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def state_bits(self):
        return [pin for inst in self.instances for pin in inst.state.values()] + list(
            self.registers
        )


class _Cut(frontend.Design):
    """Reuse the native expression and port linker without elaborating macro internals."""

    def __init__(self, root, manager, specs):
        super().__init__(root, manager, "auto", 4096)
        self.case_style = "priority"
        self.external = list(self.input_keys.values())
        self.visible = list(self.output_keys.values())
        self.specs = specs
        self.macros = []
        self.macro_paths = set()

    def instance(self, instance):
        module = instance.definition.name
        if module not in self.specs:
            return super().instance(instance)
        spec = self.specs[module]
        words = ()
        if module in _GENERIC:
            actual = {}
            for p in instance.body.parameters:
                if p.name in ("DEPTH", "WIDTH", "INIT"):
                    n = p.value.value
                    if not isinstance(n, sl.SVInt) or n.hasUnknown:
                        self.fail(
                            instance,
                            f"{instance.hierarchicalPath}.{p.name} must be a known integer without X/Z",
                        )
                    actual[p.name] = int(n)
            spec = _Spec(module, _GENERIC[module], actual["DEPTH"], actual["WIDTH"])
            if spec.kind == "rom":
                mask = (1 << spec.width) - 1
                words = tuple(
                    (actual["INIT"] >> (row * spec.width)) & mask
                    for row in range(spec.depth)
                )
        path = instance.hierarchicalPath.removeprefix(self.top + ".")
        if not path or path in self.macro_paths:
            self.fail(instance, "empty or duplicated macro instance path")
        self.macro_paths.add(path)

        def names(local):
            return {pin: f"{path}.{pin}" for pin in local}

        macro = MacroInstance(
            path,
            module,
            spec.kind,
            spec.depth,
            spec.width,
            names(spec.inputs),
            names(spec.outputs),
            words=words,
        )
        self.macros.append(macro)
        for conn in instance.portConnections:
            p, expr = conn.port, conn.expression
            keys = self.keys(p.internalSymbol)
            pins = _bus(p.name, len(keys))
            if p.direction.name == "In":
                if expr is None or isinstance(expr, A.EmptyArgumentExpression):
                    self.fail(instance, f"unconnected input {path}.{p.name}")
                if p.name == "clk":
                    self.events.append(self.ref(keys[0]))
                else:
                    self.output_keys.update(
                        (k, macro.inputs[pin])
                        for k, pin in zip(keys, pins, strict=True)
                    )
            else:
                self.input_keys.update(
                    (k, macro.outputs[pin]) for k, pin in zip(keys, pins, strict=True)
                )
        # Slang supplies the same conversion, concatenation and net-alias
        # semantics as an ordinary module. The synthetic body has no drivers.
        super().instance(instance)

    def finish(self, allow_registers):
        if not allow_registers and (
            self.next or len(self.events) != sum(i.kind != "rom" for i in self.macros)
        ):
            raise ValueError("flip-flops outside macros are not supported")
        clock = self.clock_name()
        if clock and clock not in self.external:
            raise ValueError("macro clock must be a scalar top-level primary input")
        for inst in self.macros:
            if inst.kind != "rom":
                inst.clock = clock
        # Keep the top clock visible to the existing linker for one step so
        # any use as data is detected, including through aliases and submodules.
        self.events.clear()
        graph = super().link()
        if clock:
            if clock not in graph.unused_inputs:
                raise ValueError(f"clock used as data: {clock}")
            del graph.inputs[clock]
            graph = frontend.trim(graph)
        # The standard linker retains precisely the live FF bits and computes
        # D from the old Q vector using nonblocking assignment semantics. Cut
        # these bits only after trimming, to avoid unobservable extra state.
        registers = {}
        for name, node in graph.state_bits.items():
            q_pin, d_pin = "$Q." + name, "$D." + name
            registers[name] = (q_pin, d_pin)
            graph.inputs[q_pin] = node
            graph.outputs[d_pin] = graph.next_bits[name]
            del graph.cache[graph.nodes[node]]
            graph.nodes[node] = ("IN", (q_pin,))
            graph.cache[graph.nodes[node]] = node
            graph.net_names[q_pin] = node
            graph.net_names[d_pin] = graph.outputs[d_pin]
        graph.state_bits = {}
        graph.next_bits = {}
        external = [pin for pin in self.external if pin != clock]
        expected_inputs = [
            *external,
            *(pin for i in self.macros for pin in i.outputs.values()),
            *(q for q, _ in registers.values()),
        ]
        expected_outputs = [
            *self.visible,
            *(pin for i in self.macros for pin in i.inputs.values()),
            *(d for _, d in registers.values()),
        ]
        if (
            set(graph.inputs) != set(expected_inputs)
            or set(graph.outputs) != set(expected_outputs)
            or len(graph.inputs) != len(expected_inputs)
            or len(graph.outputs) != len(expected_outputs)
        ):
            raise ValueError("ambiguous or incomplete macro boundary")
        graph.inputs = {k: graph.inputs[k] for k in expected_inputs}
        graph.outputs = {k: graph.outputs[k] for k in expected_outputs}
        _ports(graph)
        return SplitDesign(
            self.top,
            external,
            self.visible,
            clock,
            self.macros,
            graph,
            _schedule(graph, self.macros, registers),
            registers,
        )


def _ports(graph):
    graph.ports = {k: ("In", [k]) for k in graph.inputs}
    graph.ports.update((k, ("Out", [k])) for k in graph.outputs)


def _island(g, outputs):
    """Copy a stage's transitive fan-in once, preserving shared literals."""
    keep = {1}
    stack = [abs(g.outputs[k]) for k in outputs]
    while stack:
        n = stack.pop()
        if n in keep:
            continue
        keep.add(n)
        op, args = g.nodes[n]
        if op != "IN":
            stack.extend(map(abs, args))
    result = Graph()
    mapping = {1: 1}

    def pin(n):
        return mapping[abs(n)] if n > 0 else -mapping[abs(n)]

    # Native node IDs are topological. Walk just the live cone instead of
    # scanning the whole bank fabric again for every indirect-read stage.
    for node in sorted(keep):
        op, args = g.nodes[node]
        if op == "IN":
            key = args[0]
            mapping[node] = result.inputs[key] = result.make("IN", key)
        elif op != "TRUE":
            mapping[node] = result.make(op, *(pin(x) for x in args))
    result.outputs = {k: pin(g.outputs[k]) for k in outputs}
    result.net_names = {**result.inputs, **result.outputs}
    _ports(result)
    return result


def _schedule(g, macros, registers):
    owners = {
        name: k for k, macro in enumerate(macros) for name in macro.outputs.values()
    }
    masks = {1: 0}
    for node, (op, args) in g.nodes.items():
        if op == "IN":
            name = args[0]
            masks[node] = 1 << owners[name] if name in owners else 0
        elif op != "TRUE":
            mask = 0
            for pin in args:
                mask |= masks[abs(pin)]
            masks[node] = mask

    def parents(output):
        bits = masks[abs(g.outputs[output])]
        while bits:
            mask = bits & -bits
            yield macros[mask.bit_length() - 1].path
            bits -= mask

    dependencies = {
        m.path: tuple(dict.fromkeys(owner for k in m.addr for owner in parents(k)))
        for m in macros
    }
    level = {}
    try:
        for name in TopologicalSorter(dependencies).static_order():
            level[name] = max(
                (level[owner] + 1 for owner in dependencies[name]), default=0
            )
    except CycleError as exc:
        raise ValueError(
            "combinational macro address loop: " + " -> ".join(exc.args[1])
        ) from exc

    # Keep the address of each asynchronous read in a single stage. DIN/WE
    # can depend on any previously read value, including their own bank.
    address_at = {pin: level[m.path] for m in macros for pin in m.addr}
    reads_at = {}
    for m in macros:
        reads_at.setdefault(level[m.path], []).append(m.path)
    stages = {}
    for name in g.outputs:
        stage = address_at.get(name)
        if stage is None:
            stage = max((level[owner] + 1 for owner in parents(name)), default=0)
        stages.setdefault(stage, []).append(name)
    islands = []
    q_owner = {q: k for k, (q, _) in registers.items()}
    for stage, keys in sorted(stages.items()):
        subgraph = _island(g, keys)
        reads = reads_at.get(stage, [])
        sources = {
            key: macros[owners[key]].path if key in owners else q_owner.get(key)
            for key in subgraph.inputs
        }
        islands.append(Island(stage, subgraph, reads, sources))
    return islands


def split(
    paths,
    top,
    macros,
    *,
    parameters=None,
    include_dirs=(),
    defines=(),
    allow_registers=False,
):
    """Elaborate the user modules and partition logic at typed memory pins.

    Supply wrapper sources only. Black-box declarations are generated here.
    Each rededa_sram or rededa_rom may independently override DEPTH and
    WIDTH. ROM INIT is sliced into rows, starting with row 0 in the low bits.
    With allow_registers, every ordinary positive-edge register is cut at a
    virtual Q input and D output. All state shares the same primary clock.
    """
    specs = _catalog(macros)
    if not isinstance(top, str) or not _MODULE.fullmatch(top) or top in specs:
        raise ValueError("expected a wrapper module as the top")
    files = frontend._sources(paths)
    if not files:
        raise ValueError("empty top source list")
    opts = A.CompilationOptions()
    opts.topModules = {top}
    # An untimed generated declaration must also coexist with user modules
    # that declare a timescale. The normal front end still rejects RTL delays.
    opts.defaultTimeScale = sl.TimeScale.fromString("1ns/1ps")
    opts.paramOverrides = frontend._options(parameters)
    manager = sl.SourceManager()
    for folder in frontend._sources(include_dirs):
        manager.addUserDirectories(folder)
    pp = sl.parsing.PreprocessorOptions()
    pp.predefines = frontend._options(defines)
    options = sl.Bag([opts, pp])
    compilation = A.Compilation(options)
    text = "\n".join(spec.declaration() for spec in specs.values())
    compilation.addSyntaxTree(
        sl.syntax.SyntaxTree.fromText(
            text, manager, name="rededa_macro_boxes.sv", options=options
        )
    )
    compilation.addSyntaxTree(sl.syntax.SyntaxTree.fromFiles(files, manager, options))
    roots = compilation.getRoot().topInstances
    diagnostics = compilation.getAllDiagnostics()
    if (
        compilation.hasIssuedErrors
        or any(d.isError() for d in diagnostics)
        or len(roots) != 1
    ):
        raise ValueError(
            sl.DiagnosticEngine.reportAll(compilation.sourceManager, diagnostics)
            or "top module not found"
        )
    design = _Cut(roots[0], manager, specs)
    design.walk(roots[0].body)
    return design.finish(allow_registers)
