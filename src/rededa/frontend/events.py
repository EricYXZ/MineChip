"""Normalize independent physical edge events to one symbolic observation step.

A clock input in the miter denotes a rising event, not a sampled level. The
physical edge detectors must establish that correspondence separately.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import tempfile

from .. import reference_rtl_syntax as syntax, rtl

STEP = "__mc_event_step"
LATE = "__mc_release_"


def require(valid, why):
    if not valid:
        raise ValueError(f"events: {why}")


def control(expr):
    invert = expr.op in ("!", "~") and len(expr.args) == 1
    pin = expr.args[0] if invert else expr
    if pin.op == "id":
        return (pin.value, int(not invert))
    return None


def destinations(body):
    names = set()
    for s in body:
        if s.kind in ("if", "case", "casez", "casex", "for"):
            names.update(destinations(s.body))
            names.update(destinations(s.other))
            for _, branch in s.cases:
                names.update(destinations(branch))
        else:
            require(s.kind == "<=", f"{s.where}: event storage requires nonblocking assignments")
            pin = s.lhs
            while pin.op in ("[]", ":", "+:", "-:"):
                pin = pin.args[0]
            require(pin.op == "id", f"{s.where}: assign each register separately")
            names.add(pin.value)
    return names


class Parser(syntax._Parser):
    def __init__(self, source):
        lex = syntax._Sources((), ())
        clean = syntax._COMMENTS.sub(syntax._strip, source)
        require(len(clean) <= 8 * 1024 * 1024, "expanded event RTL exceeds 8 MiB")
        for n, line in enumerate(clean.splitlines(), 1):
            lex.tokenize(line, f"source.sv:{n}")
        super().__init__(lex.tokens)
        self.edits = {}
        self.banks = {}
        self.controls = set()
        self.uses = {}
        self.clocks = []
        self.resets = {}

    def declarations(self, role, end):
        if role == "port":
            self.port_at = self.i
        return super().declarations(role, end)

    def items_once(self):
        if self.token == "always_latch":
            return (self.procedure(),)
        require(
            self.token not in ("generate", "for", "if"),
            f"{self.where}: elaborate one flat domain bank per process",
        )
        return super().items_once()

    def procedure(self):
        start, where = self.i, self.where
        if self.token not in ("always_ff", "always_latch", "always") or (
            self.token == "always"
            and self.tokens[start + 2 : start + 3]
            and self.tokens[start + 2][0] == "*"
        ):
            return super().procedure()
        kind = self.pop()
        latch = kind == "always_latch"
        clock = reset = None
        if not latch:
            self.need("@")
            self.need("(")
            if self.token == "*":
                self.i = start
                return super().procedure()
            self.need("posedge")
            clock = self.name()
            if clock not in self.clocks:
                self.clocks.append(clock)
            self.uses[clock] = self.uses.get(clock, 0) + 1
            if self.take("or") or self.take(","):
                polarity = self.pop()
                require(
                    polarity in ("posedge", "negedge"),
                    f"{where}: specify the asynchronous reset edge",
                )
                name = self.name()
                reset = (name, int(polarity == "posedge"))
                require(
                    self.resets.setdefault(name, reset[1]) == reset[1],
                    f"{where}: inconsistent reset polarity",
                )
            self.need(")")
        index = self.i
        body = self.statement()
        names = destinations(body)
        require(names, f"{where}: empty state process")
        primary = body
        condition = clock
        if reset:
            require(
                len(body) == 1 and body[0].kind == "if" and control(body[0].expr) == reset,
                f"{where}: the first branch must test the matching asynchronous reset",
            )
            require(
                destinations(body[0].body) == names and body[0].other,
                f"{where}: reset every bit in the bank and supply an else branch",
            )
            primary = body[0].other
            condition += " || " + ("" if reset[1] else "!") + reset[0]
        enable = None
        if len(primary) == 1 and primary[0].kind == "if" and not primary[0].other:
            enable = control(primary[0].expr)
        if latch:
            require(enable and enable[1] == 1, f"{where}: use always_latch if (gate) q <= d")
        if enable:
            self.controls.add(enable[0])
        for name in names:
            require(name not in self.banks, f"{where}: multiple writers to {name}")
            self.banks[name] = dict(clock=clock, enable=enable, reset=reset, latch=latch)
        prefix = f"always @(posedge {STEP})"
        self.edits[start] = (index, prefix + (f" if ({condition})" if condition else ""))
        return syntax.Process(kind, "event", None, body, where)

    def normalize(self):
        module = self.module()
        require(
            not self.token and module.ports and self.banks,
            "expected one ANSI module with event storage",
        )
        require(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", module.name), "invalid top name")
        tokens = [t for t, _ in self.tokens[:-1]]
        require(not any(t.startswith("__mc_") for t in tokens), "__mc_ names are reserved")
        scalar = {
            p.name
            for p in module.ports
            if p.direction == "input" and not p.packed and not p.unpacked
        }
        require(
            scalar >= set(self.clocks) | self.controls | self.resets.keys(),
            "clocks, enables and resets must be direct scalar input ports",
        )
        for clk in self.clocks:
            require(
                tokens.count(clk) == self.uses[clk] + 1,
                f"clock {clk} used as data or as another control",
            )
        require(
            self.controls.isdisjoint(self.resets), "separate enable and asynchronous reset inputs"
        )
        self.edits[self.port_at] = (self.port_at + 1, f"input {STEP}, " + tokens[self.port_at])
        for i, (end, value) in sorted(self.edits.items(), reverse=True):
            tokens[i:end] = [value]
        return module.name, " ".join(tokens) + "\n"


def specialize(g, root, forced):
    """Cofactor a data cone on a real write, retaining arbitrary old Q."""
    mapping = {g.inputs[k]: 1 if v else -1 for k, v in forced.items()}
    leaves = set(g.inputs.values()) | set(g.state_bits.values()) | {1}

    def visit(n):
        if n < 0:
            return -visit(-n)
        if n in mapping:
            return mapping[n]
        if n in leaves:
            return n
        op, args = g.nodes[n]
        mapping[n] = g.make(op, *map(visit, args))
        return mapping[n]

    return visit(root)


def cone(g, bit):
    stack = [bit]
    visited = set()
    sources = set(g.inputs.values()) | set(g.state_bits.values())
    while stack:
        k = abs(stack.pop())
        if k not in visited:
            visited.add(k)
            if k not in sources:
                stack.extend(g.nodes[k][1])
    return visited & sources


@dataclass
class Design:
    top: str
    normalized: str
    original: str
    graph: rtl.Graph
    banks: dict
    clocks: list
    resets: dict
    initial: dict
    gated: bool
    copper: bool = False
    rings: dict | None = None
    internal_span: int | None = None
    reset_span: int | None = None

    def bulb(self, name):
        bank = self.banks[name]
        return self.copper and bank["clock"] is not None and not bank["reset"]

    def fabric(self):
        from copy import deepcopy

        g = deepcopy(self.graph)
        require(g.state_bits and g.clock == STEP, "no observable state")
        g.clock = None
        late = {}
        for name in self.resets:
            key = LATE + name
            late[name] = g.inputs[key] = g.make("IN", key)
        pins = {}
        outputs = g.outputs
        g.outputs = {}
        latch_bits = {g.state_bits[n] for n, b in self.banks.items() if b["latch"]}
        for name, bit in g.next_bits.items():
            bank = self.banks[name]
            clock, enable, reset = (bank[k] for k in ("clock", "enable", "reset"))
            conditions = {clock: 1} if clock else {}
            write = g.inputs[clock] if clock else 1
            if enable and (self.gated or not clock):
                pin, high = enable
                conditions[pin] = high
                write = g.make("AND", write, g.inputs[pin] * (1 if high else -1))
            if reset:
                pin, high = reset
                conditions[pin] = 1 - high
            data = specialize(g, bit, conditions)
            refs = cone(g, data)
            require(
                not refs.intersection(g.inputs[pin] for pin in self.clocks),
                f"{name}: clock used as data",
            )
            if not clock:
                require(
                    not refs.intersection(g.state_bits.values()),
                    f"latch {name} data must be feed-forward",
                )
            else:
                require(
                    not refs.intersection(latch_bits),
                    f"{name}: latch to flip-flop crossings require an external sample boundary",
                )
            if reset:
                value = specialize(g, bit, {pin: high})
                require(
                    abs(value) == 1,
                    f"{name}: reset must set a constant independent of data and enable",
                )
                front, back = (x * (1 if high else -1) for x in (g.inputs[pin], late[pin]))
                # Reset the data first and open the write gate only after
                # both rails agree. Release closes it before D may change.
                force = g.make("OR", front, back)
                write = g.make("OR", write, g.make("AND", front, back))
                data = g.make("OR", g.make("AND", force, value), g.make("AND", -force, data))
                if not high:
                    require(
                        self.initial.get(name, int(value > 0)) == int(value > 0),
                        f"{name}: initial value conflicts with asserted active-low reset",
                    )
                    self.initial[name] = int(value > 0)
            # A positive pulse toggles a bulb, rather than writing a level.
            # DFFs use the difference from Q. TFFs reduce to just the request.
            if self.bulb(name):
                q = g.state_bits[name]
                op, args = g.nodes[abs(data)]
                if op == "XOR" and any(abs(x) == q for x in args):
                    left, right = args
                    other = right if abs(left) == q else left
                    data = -other if (data < 0) ^ (-q in args) else other
                else:
                    data = g.make("XOR", q, data)
            pins[name + ".D"] = data
            pins[name + ".W"] = write
        direct = {v: k for k, v in g.state_bits.items()}
        for name, bit in outputs.items():
            if bit not in direct:
                pins[name + ".OUT"] = bit
        g.next_bits = pins
        return g


def parse(source, gated=True, *, copper=False):
    parser = Parser(source)
    top, norm = parser.normalize()
    with tempfile.TemporaryDirectory(prefix="mc-events-") as folder:
        path = Path(folder) / "input.sv"
        path.write_bytes(norm.encode("utf8"))
        g = rtl.read_design(path, top)
    require(g.state_bits, "no observable state")
    banks = {}
    for bit in g.state_bits:
        key = bit.partition("[")[0]
        require(key in parser.banks, f"{bit}: unknown storage process")
        banks[bit] = parser.banks[key]
    require(
        not g.dead_state and len({v for v in g.outputs.values()}) == len(g.outputs),
        "expose each output once and remove unused event storage",
    )
    result = Design(
        top,
        norm,
        source,
        g,
        banks,
        parser.clocks,
        parser.resets,
        dict(g.initial_state),
        gated,
        copper,
    )
    require(
        not copper or any(map(result.bulb, banks)),
        "bulb mapping needs an edge bank without asynchronous reset",
    )
    return result
