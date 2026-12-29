"""Elaborate hierarchical event clocks with the ordinary MineChip HDL linker.

Each process gets a distinct source line in the symbolic step module. Native
elaboration then supplies the exact state names for every generated instance,
and maps local clock ports to the physical pins of the top module.
"""

from __future__ import annotations

from pathlib import Path
import tempfile

from .. import reference_rtl_syntax as syntax, rtl
from .events import Parser, STEP, Design, require, cone


class Hierarchy(Parser):
    def __init__(self, source):
        super().__init__(source)
        self.process_lines = {}
        self.roots = {}
        self.instantiated = set()

    def declarations(self, role, end):
        if role == "port" and self.port_at is None:
            self.port_at = self.i
        return syntax._Parser.declarations(self, role, end)

    def items_once(self):
        if self.token == "always_latch":
            return (self.procedure(),)
        return syntax._Parser.items_once(self)

    def connections(self):
        self.arguments = self.i + 1
        return super().connections()

    def instance(self):
        obj = super().instance()
        if obj.module not in syntax._GATES:
            self.instantiated.add(obj.module)
            argument = f".{STEP}({STEP})" if obj.ports and obj.ports[0][0] else STEP
            self.edits[self.arguments] = (self.arguments, argument + (", " if obj.ports else ""))
        return obj

    def procedure(self):
        start = self.i
        self.banks, self.resets = {}, {}
        process = super().procedure()
        if self.banks:
            bank = next(iter(self.banks.values()))
            reads = {t for t, _ in self.tokens[self.edits[start][0] : self.i] if t.isidentifier()}
            self.process_lines[start] = dict(bank, reads=reads)
            require(
                bank["clock"] not in reads,
                "clock used as process data",
            )
        return process

    def normalize(self, top, parameters):
        while self.token:
            self.port_at = None
            start = self.i
            module = self.module()
            require(module.name not in self.roots, f"duplicate module {module.name}")
            require(self.port_at is not None, f"{module.name}: expected ANSI ports")
            self.roots[module.name] = (start, self.port_at, module)
            self.edits[self.port_at] = (self.port_at, f"input {STEP}, ")
        if top is None:
            candidates = self.roots.keys() - self.instantiated
            require(len(candidates) == 1, "choose a unique root with --top")
            top = next(iter(candidates))
        require(top in self.roots, f"unknown top module {top}")
        start, end, module = self.roots[top]
        tokens = [t for t, _ in self.tokens[:-1]]
        require(not any(t.startswith("__mc_") for t in tokens), "__mc_ names are reserved")
        available = {p.name for p in module.parameters if p.kind == "parameter"}
        require(parameters.keys() <= available, "unknown top parameter")
        for name, value in parameters.items():
            require(type(value) is int, f"{name}: integer parameter required")
            left = next(j + 2 for j in range(start, end - 1) if tokens[j : j + 2] == [name, "="])
            depth = 0
            for j in range(left, end):
                t = tokens[j]
                if depth == 0 and t in (",", ")"):
                    self.edits[left] = (j, str(value))
                    break
                depth += int(t in ("(", "[", "{")) - int(t in (")", "]", "}"))
        lines = {}
        output = []
        i = 0
        while i < len(tokens):
            if i in self.process_lines:
                output.append("\n")
                lines[len(lines) + 2] = self.process_lines[i]
            if i in self.edits:
                stop, replacement = self.edits[i]
                output.append(replacement)
                if stop > i:
                    i = stop
                    continue
            output.append(tokens[i])
            i += 1
        require(lines, "no state processes")
        return top, " ".join(output) + "\n", lines


def sources(paths, include_dirs=(), defines=()):
    """Freeze the preprocessed compilation unit, with original event controls."""
    lex = syntax._Sources(include_dirs, defines)
    for path in paths:
        lex.read(Path(path))
    # Keep original statement boundaries legible in the archived source.
    return " ".join(t + ("\n" if t in (";", "endmodule") else "") for t, _ in lex.tokens) + "\n"


def parse(source, top=None, parameters=None, *, gated=True, copper=False):
    top, normalized, lines = Hierarchy(source).normalize(top, parameters or {})
    with tempfile.TemporaryDirectory(prefix="mc-soc-") as folder:
        path = Path(folder) / "input.sv"
        path.write_bytes(normalized.encode("utf8"))
        g = rtl.read_design(path, top)
    require(g.state_bits and g.clock == STEP, "no observable event registers")
    externals = {v: k for k, v in g.inputs.items() if k in g.ports and len(g.ports[k][1]) == 1}
    banks, resets, clocks = {}, {}, []
    data_nodes = set()
    for bit in g.state_bits:
        line = int(g.source_sites[bit].rsplit(":", 2)[-2])
        require(line in lines, f"{bit}: no unique process")
        bank = lines[line]

        def lookup(name):
            prefix = bit.rpartition(".")[0]
            while True:
                key = prefix + "." + name if prefix else name
                if key in g.net_names:
                    return g.net_names[key]
                if not prefix:
                    return None
                prefix = prefix.rpartition(".")[0]

        def resolve(name):
            return externals.get(lookup(name))

        # A child data alias can be wired to its own clock at the parent,
        # where symbolic edge substitution would otherwise hide this misuse.
        data_nodes.update(node for name in bank["reads"] if (node := lookup(name)) is not None)
        clk = bank["clock"]
        if clk:
            clk = resolve(clk)
            require(clk, f"{bit}: clock must resolve to a direct scalar input")
            if clk not in clocks:
                clocks.append(clk)
        enable = bank["enable"]
        if enable:
            pin = resolve(enable[0])
            require(pin or clk, f"{bit}: latch enable must be an external scalar pin")
            enable = (pin, enable[1]) if pin else None
        reset = bank["reset"]
        if reset:
            pin = resolve(reset[0])
            require(pin and resets.setdefault(pin, reset[1]) == reset[1], f"{bit}: invalid reset")
            reset = (pin, reset[1])
        banks[bit] = dict(clock=clk, enable=enable, reset=reset, latch=bank["latch"])
    clock_nodes = {g.inputs[k] for k in clocks}
    require(
        not any(cone(g, node) & clock_nodes for node in data_nodes), "clock used as process data"
    )
    require(
        not any(cone(g, v) & clock_nodes for v in g.outputs.values()), "clock used as data output"
    )
    controls = {b["enable"][0] for b in banks.values() if b["enable"]}
    require(
        not (set(clocks) & (controls | resets.keys())) and not (controls & resets.keys()),
        "separate top-level clock, enable, and reset ports",
    )
    require(len(set(g.outputs.values())) == len(g.outputs), "expose each output once")
    design = Design(
        top, normalized, source, g, banks, clocks, resets, dict(g.initial_state), gated, copper
    )
    require(not copper or any(map(design.bulb, banks)), "no eligible copper bank")
    return design
