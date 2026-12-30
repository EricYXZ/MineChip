"""Small-cut technology mapper. The technology primitive is a wired OR with
independent input and output phases. Each input is a real vertical connection.
"""

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from functools import cache
from itertools import product
from pathlib import Path


@dataclass
class Netlist:
    inputs: dict
    outputs: dict = field(default_factory=dict)
    cells: dict = field(default_factory=dict)
    constants: dict = field(default_factory=dict)


@cache
def cover(n, target):
    """Minimum literal/term cost prime cover for a truth table of <= 4 inputs."""
    allbits = (1 << (1 << n)) - 1
    if not target:
        return ()
    cubes = {}
    for pat in product((-1, 0, 1), repeat=n):
        bits = allbits
        for j, s in enumerate(pat):
            if s:
                bits &= sum(
                    1 << i for i in range(1 << n) if bool(i >> j & 1) == (s > 0)
                )
        if not bits & ~target:
            cubes[bits] = tuple((j + 1) * s for j, s in enumerate(pat) if s)
    primes = [
        (b, c)
        for b, c in cubes.items()
        if not any(b != v and b & v == b for v in cubes)
    ]

    @cache
    def solve(rest):
        if not rest:
            return 0, ()
        return min(
            (8 + len(term) + cost, (term,) + tail)
            for b, term in primes
            if b & (rest & -rest)
            for cost, tail in [solve(rest & ~b)]
        )

    return solve(target)[1]


def native(g, pdk, k=4, speed=False):
    # Dynamic programming over feasible cuts. Include structural candidates for
    # wide reductions by first decomposing them to a balanced binary tree.
    nodes = dict(g.nodes)

    def binary(args):
        if len(args) == 1:
            return args[0]
        m = len(args) // 2
        pair = (binary(args[:m]), binary(args[m:]))
        i = len(nodes) + 1
        nodes[i] = ("OR", pair)
        return i

    for i, (op, args) in g.nodes.items():
        if op == "OR" and len(args) > 2:
            nodes[i] = (
                "OR",
                (binary(args[: len(args) // 2]), binary(args[len(args) // 2 :])),
            )
    choices, cuts = {}, {}
    costs = pdk["cells"]

    def plan(i):
        if i in cuts:
            return cuts[i]
        op, args = nodes[i]
        cuts[i] = {(i,)}
        if op in ("IN", "TRUE"):
            choices[i] = (0, 0, None)
            return cuts[i]
        left, right = [plan(abs(a)) for a in args]
        cand = {
            tuple(sorted(set(a + b)))
            for a in left
            for b in right
            if len(set(a + b)) <= k
        }
        cuts[i].update(cand)
        best = None
        for leaves in sorted(cand):
            n = len(leaves)
            mask = (1 << (1 << n)) - 1
            env = {
                v: sum(1 << r for r in range(1 << n) if r >> j & 1)
                for j, v in enumerate(leaves)
            }

            def truth(lit):
                t = abs(lit)
                if t not in env:
                    name, pins = nodes[t]
                    x, y = map(truth, pins)
                    env[t] = x | y if name == "OR" else x ^ y
                return env[t] if lit > 0 else mask ^ env[t]

            word = truth(i)
            for neg in (False, True):
                terms = cover(n, word ^ (mask if neg else 0))
                if len(terms) > pdk["max_fanin"]:
                    continue
                cubes = tuple(
                    tuple(leaves[abs(v) - 1] * (1 if v > 0 else -1) for v in term)
                    for term in terms
                )
                used = {abs(v) for term in cubes for v in term}
                depth = max(
                    (
                        choices[v][0] + int(len(t) > 1) + int(len(cubes) > 1)
                        for t in cubes
                        for v in map(abs, t)
                    ),
                    default=0,
                )
                cost = sum(choices[v][1] for v in used)
                for t in cubes:
                    if len(t) > 1:
                        cost += costs["NOR"]["cost"] + sum(
                            costs["UP3" if v < 0 else "INV_UP3"]["cost"] for v in t
                        )
                if len(cubes) > 1:
                    cost += costs["NOR" if neg else "OR"]["cost"] + sum(
                        costs["INV_UP3" if len(t) == 1 and t[0] < 0 else "UP3"]["cost"]
                        for t in cubes
                    )
                score = (
                    depth * (pdk["weights"]["stage"] if speed else 10) + cost,
                    depth,
                    cost,
                    cubes,
                    neg,
                )
                if best is None or score < best:
                    best = score
        _, d, a, cubes, neg = best
        choices[i] = (d, a, (cubes, neg))
        return cuts[i]

    # Canonical signed physical ORs share common products between outputs.
    table, raw = {}, {}

    def make(xs):
        xs = set(xs) - {-1}
        if any(-v in xs for v in xs) or 1 in xs:
            return 1
        if len(xs) < 2:
            return next(iter(xs), -1)
        key = tuple(sorted(xs))
        if key not in table:
            t = len(nodes) + 1 + len(raw)
            raw[t] = key
            table[key] = t
        return table[key]

    @cache
    def build(i):
        if i < 0:
            return -build(-i)
        plan(i)
        recipe = choices[i][2]
        if recipe is None:
            return i
        cubes, negative = recipe
        y = make(-make(-build(v) for v in term) for term in cubes)
        return -y if negative else y

    outs = {name: build(lit) for name, lit in g.outputs.items()}
    nl = Netlist(dict(g.inputs))
    # Pick each producer's phase according to its actual consumers.
    wanted = set(outs.values())
    phase = {}
    for i in reversed(raw):
        if i not in wanted and -i not in wanted:
            continue
        users = [v for j in phase for v in raw[j] if abs(v) == i]
        phase[i] = (
            -1
            if (
                -i in outs.values()
                or (
                    i not in outs.values()
                    and sum(v < 0 for v in users) > sum(v > 0 for v in users)
                )
            )
            else 1
        )
        wanted.update(raw[i])
    for i, pins in raw.items():
        if i in phase:
            nl.cells[i] = ([v * phase.get(abs(v), 1) for v in pins], phase[i] < 0)
    if 1 in wanted or -1 in wanted:
        nl.constants[1] = True
    for name, lit in outs.items():
        v = lit * phase.get(abs(lit), 1)
        if v < 0:
            if v == -1:
                nl.constants[0] = False
                v = 0
            else:
                t = len(nodes) + len(raw) + len(nl.outputs) + 2
                nl.cells[t] = ([-v], True)
                v = t
        nl.outputs[name] = v
    return nl


def yosys(path, top, out):
    """Reference OR/NOR technology mapping, with Yosys also usable independently."""
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        d = Path(tmp)
        (d / "input.sv").write_bytes(path.read_bytes())
        (d / "run.ys").write_text(f"""read_verilog -sv input.sv
synth -top {top} -flatten -noabc
abc -g OR,NOR
clean
check -assert
write_json mapped.json
""")
        r = subprocess.run(
            [shutil.which("yosys") or "yosys", "-s", "run.ys"],
            cwd=d,
            capture_output=True,
            timeout=120,
        )
        (out / "yosys.log").write_bytes(r.stdout + r.stderr)
        if r.returncode:
            raise ValueError("Yosys failed, see yosys.log")
        m = json.loads((d / "mapped.json").read_text())["modules"][top]
    nl = Netlist({})
    ports = {}

    def val(x):
        if isinstance(x, int):
            return x
        if x not in ("0", "1"):
            raise ValueError("undefined Yosys bit")
        nl.constants[int(x)] = bool(int(x))
        return int(x)

    for name, p in m["ports"].items():
        if (
            p["direction"] not in ("input", "output")
            or p.get("upto")
            or p.get("offset")
        ):
            raise ValueError("unsupported port")
        names = [
            name if len(p["bits"]) == 1 else f"{name}[{j}]"
            for j in range(len(p["bits"]))
        ]
        is_in = p["direction"] == "input"
        ports[name] = ("In" if is_in else "Out", names)
        (nl.inputs if is_in else nl.outputs).update(zip(names, map(val, p["bits"])))
    for cell in m["cells"].values():
        kind = cell["type"]
        if kind not in ("$_OR_", "$_NOR_", "$_NOT_", "$_BUF_"):
            raise ValueError("unsupported cell (combinational only): " + kind)
        pins = cell["connections"]
        nl.cells[val(pins["Y"][0])] = (
            [val(pins[k][0]) for k in ("A", "B") if k in pins],
            kind in ("$_NOR_", "$_NOT_"),
        )
    return nl, ports
