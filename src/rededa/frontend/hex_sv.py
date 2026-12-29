"""Infer a physical Hex flow from native RTL. RedProof certifies the result.

Word signatures are a candidate-search heuristic only. The common proof path
checks every input and every independent held bit against the user's actual
RTL, even when the complete input space is too large to enumerate.
"""

from __future__ import annotations

from collections import defaultdict, deque
from functools import reduce
import hashlib
import operator
from pathlib import Path
import random
import re
import tempfile

from . import events, hexflow, reference_rtl_syntax as syntax, rtl
from .hex import BINARY, require


class Parser(events.Parser):
    """Expose arbitrary old Q for each level-sensitive storage process."""

    def procedure(self):
        if self.token != "always_latch":
            require(
                self.token != "always_ff", "use transparent analog latches instead of flip-flops"
            )
            return syntax._Parser.procedure(self)
        start, where = self.i, self.where
        self.pop()
        body = self.statement()
        require(
            len(body) == 1
            and body[0].kind == "if"
            and not body[0].other
            and len(body[0].body) == 1,
            f"{where}: expected always_latch if (enable) q <= d",
        )
        branch = body[0]
        assign = branch.body[0]
        require(
            branch.expr.op == "id"
            and assign.kind in ("=", "<=")
            and assign.lhs.op == "id"
            and assign.rhs.op == "id",
            f"{where}: name the latch data, enable and output explicitly",
        )
        name, enable = assign.lhs.value, branch.expr.value
        require(name not in self.banks, f"{where}: multiple writers to {name}")
        self.banks[name] = enable
        held, stored = (hexflow.cut(kind, name) for kind in ("held", "stored"))
        self.edits[start] = (
            self.i,
            f"assign {name} = {enable} ? {assign.rhs.value} : {held}; assign {stored} = {name};",
        )
        return syntax.Process("always_latch", "event", None, body, where)

    def oracle(self, source, digest):
        module = self.module()
        require(not self.token and module.ports, "expected one ANSI SystemVerilog module")
        tokens = [t for t, _ in self.tokens[:-1]]
        require(not any(t.startswith("__mc_") for t in tokens), "__mc_ names are reserved")
        self.binary = [
            p.name
            for p in module.ports
            if p.direction == "output" and not p.packed and not p.unpacked
        ]
        if not self.banks and not self.binary:
            return module.name, source
        defs = {
            obj.name: obj for obj in (*module.ports, *module.items) if isinstance(obj, syntax.Decl)
        }
        extra = []
        for name, enable in self.banks.items():
            pin = defs.get(enable)
            require(
                pin and pin.direction == "input" and pin.packed is None and pin.unpacked is None,
                f"expected a scalar input for {enable}",
            )
            q = defs.get(name)
            require(
                q
                and q.init is None
                and q.unpacked is None
                and q.packed
                and tuple(e.value for e in q.packed) == ("3", "0"),
                f"{name} must be an uninitialized 4-bit latch",
            )
            extra.extend(
                [
                    f"input [3:0] {hexflow.cut('held', name)}",
                    f"output [3:0] {hexflow.cut('stored', name)}",
                ]
            )
        # Keep the scalar port and expose its four replicated bits as a proof
        # obligation. Even a noncanonical physical true level (e.g. 1) fails.
        for name in self.binary:
            mirror = hexflow.cut("logic", name)
            extra.append(f"output [3:0] {mirror}")
            tokens.insert(-1, f"assign {mirror} = {{4{{{name}}}}};")
        for i, (end, text) in sorted(self.edits.items(), reverse=True):
            tokens[i:end] = [text]
        tokens[self.port_at : self.port_at] = [", ".join(extra) + ","]
        return module.name, f"// Original RTL SHA256 {digest}\n" + " ".join(tokens) + "\n"


def signatures(graph):
    """Evaluate many test lanes with one Python integer per Boolean node."""
    count = 384
    mask = (1 << count) - 1
    lanes = {1: mask}
    inputs = {}
    rng = random.Random(0x2604)
    level = 0
    for name, (direction, bits) in graph.ports.items():
        if direction != "In":
            continue
        if len(bits) == 4 and not name.startswith("__mc_") and level < 2:
            word = bytes((i >> (4 * level)) & 15 for i in range(count))
            level += 1
        else:
            word = bytes(rng.randrange(1 << len(bits)) for _ in range(count))
        inputs[name] = word
        for bit, key in enumerate(bits):
            lanes[graph.inputs[key]] = sum(((v >> bit) & 1) << i for i, v in enumerate(word))

    def read(bit):
        return lanes[bit] if bit > 0 else mask ^ lanes[-bit]

    for key, (op, args) in graph.nodes.items():
        if key not in lanes:
            require(op in ("AND", "OR", "XOR"), f"unsupported native gate {op}")
            lanes[key] = reduce(
                {"AND": operator.and_, "OR": operator.or_, "XOR": operator.xor}[op], map(read, args)
            )

    def samples(bits):
        words = [read(b) for b in bits]
        return bytes(sum(((v >> i) & 1) << j for j, v in enumerate(words)) for i in range(count))

    groups = defaultdict(dict)
    for net, bit in graph.net_names.items():
        part = re.fullmatch(r"(.+)\[([0-3])\]", net)
        if part:
            groups[part[1]][int(part[2])] = bit
    wires = {samples([word[i] for i in range(4)]) for word in groups.values() if len(word) == 4}
    targets = {
        name.removeprefix("__mc_logic_"): samples([graph.outputs[k] for k in bits])
        for name, (direction, bits) in graph.ports.items()
        if direction == "Out" and len(bits) == 4
    }
    wires.update(targets.values())
    return inputs, wires, targets


_TABLES = {
    op: bytes(hexflow.operate(op, a, b) for a in range(16) for b in range(16))
    for op in (*BINARY, *hexflow.MODULAR)
}


def _selector(src, target, inputs, data):
    """Derive a permutation of sixteen real data pins from the selected lanes."""
    result = []
    for addr in range(16):
        lanes = [i for i, level in enumerate(src) if level == addr]
        if not lanes:
            return None
        matches = [key for key in data if all(inputs[key][i] == target[i] for i in lanes)]
        if len(matches) != 1 or matches[0] in result:
            return None
        result.append(matches[0])
    return result


def _infer(top, root, inputs, wires, targets, banks, data, pins, joins, wrapping):
    known = {inputs[root]: root}
    queue = deque([inputs[root]])
    stages = []
    names = set(pins) | set(targets) | set(banks)
    operands = [(name, inputs[name]) for name in data if name != root]
    operands += [(arg, bytes([arg]) * len(inputs[root])) for arg in range(16)]
    number = 0

    def match(result, op, *, name=None, primary=None, **args):
        nonlocal number
        if result not in wires or result in known:
            return
        if name is None:
            while f"node{number}" in names:
                number += 1
            name = f"node{number}"
            number += 1
        stages.append(
            {"id": name, "from": known[primary if primary is not None else src], "op": op, **args}
        )
        known[result] = name
        queue.append(result)

    while queue and len(stages) <= 128:
        if all(t in known for t in targets.values()):
            break
        src = queue.popleft()
        for name, gate in banks.items():
            held = inputs[hexflow.cut("held", name)]
            result = bytes(a if en else q for a, en, q in zip(src, inputs[gate], held, strict=True))
            if result == targets[hexflow.cut("stored", name)]:
                match(result, "latch", name=name, enable=gate)
        match(bytes(15 - v for v in src), "invert")
        for arg, word in operands:
            pair = bytes((a << 4) | b for a, b in zip(src, word, strict=True))
            for op, table in _TABLES.items():
                if wrapping or op not in hexflow.MODULAR:
                    match(pair.translate(table), op, arg=arg)
        if len(data) >= 17:
            for result in sorted(wires - known.keys()):
                selection = _selector(src, result, inputs, [n for n in data if n != root])
                if selection:
                    match(result, "mux16", data=selection)
        if joins:
            # The second operand can itself be an earlier strength net.
            # Test both polarities because compare and subtract are ordered.
            for word in list(known):
                for a, b in ((src, word), (word, src)):
                    pair = bytes((u << 4) | v for u, v in zip(a, b, strict=True))
                    for op in BINARY:
                        match(pair.translate(_TABLES[op]), op, primary=a, arg=known[b])
    if not all(t in known for t in targets.values()):
        return None
    used = {known[t] for t in targets.values()}
    for s in reversed(stages):
        if s["id"] in used:
            used.add(s["from"])
            if isinstance(s.get("arg"), str):
                used.add(s["arg"])
    selected = [s for s in stages if s["id"] in used]
    spec = dict(
        top=top,
        format=hexflow.FORMAT,
        input=root,
        stages=selected,
        outputs={name: known[t] for name, t in targets.items() if not name.startswith("__mc_")},
    )
    try:
        if hexflow.ports(spec) == pins and set(hexflow.state(spec)) == banks.keys():
            return spec
    except ValueError:
        pass
    return None


def synthesize(raw):
    require(
        isinstance(raw, bytes) and len(raw) <= 8 * 1024 * 1024,
        "use one local RTL source up to 8 MiB",
    )
    digest = hashlib.sha256(raw).hexdigest()
    source = raw.decode("utf-8-sig")
    parser = Parser(source)
    top, oracle = parser.oracle(source, digest)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "input.sv"
        path.write_bytes(oracle.encode("utf8"))
        graph = rtl.read_design(path, top)
    require(not graph.state_bits and not graph.clock, "expected combinational data or always_latch")
    require(1 <= len(graph.ports) <= 256, "too many strength ports")
    pins = {}
    for name, (direction, bits) in graph.ports.items():
        require(
            list(bits) == [f"{name}[{i}]" for i in range(4)]
            or (direction == "In" and list(bits) == [name] and name in parser.banks.values())
            or (direction == "Out" and list(bits) == [name] and name in parser.binary),
            f"expected [3:0] strength pin or a scalar enable at {name}",
        )
        if direction == "In" and not name.startswith("__mc_"):
            pins[name] = len(bits)
    data = [name for name, width in pins.items() if width == 4]
    require(data and len(pins) <= 64, "expected a 4-bit source and up to 64 external inputs")
    inputs, wires, targets = signatures(graph)
    for joins, wrapping in ((False, False), (True, False), (False, True), (True, True)):
        for root in data:
            spec = _infer(
                top, root, inputs, wires, targets, parser.banks, data, pins, joins, wrapping
            )
            if spec:
                if parser.binary:
                    spec["binary_outputs"] = parser.binary
                return {**spec, "rtl_sha256": digest}, oracle
    raise ValueError(
        "Hex: cannot cover RTL with strength cells. Name intermediate four-bit nets, "
        "and provide independent operands for modular arithmetic."
    )
