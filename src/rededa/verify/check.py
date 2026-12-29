"""Independent RTL oracle and rule-based physical extraction for the stack PDK."""

import random
import re
import subprocess
from collections import Counter, deque
from graphlib import TopologicalSorter

from ..pnr.layout import DIR, DUST, LAMP, SOLID, TORCH


def reference(path, top, ports, out, limit):
    """Port bits are ordered by declaration, LSB first inside each port."""
    ins, outs, signals, bindings = [], [], [], []
    for name, (direction, bits) in ports.items():
        is_in = direction == "In"
        kind = "reg" if is_in else "wire"
        signals.append(f"{kind} [{len(bits) - 1}:0] p_{name};")
        bindings.append(f".{name}(p_{name})")
        (ins if is_in else outs).append("p_" + name)
    n = sum(len(b) for d, b in ports.values() if d == "In")
    m = sum(len(b) for d, b in ports.values() if d == "Out")
    if not m:
        raise ValueError("no output port")
    rng = random.Random(2604)
    words = list(range(min(limit, 1 << n)))
    if len(words) < 1 << n:
        words = [0, (1 << n) - 1] + [rng.getrandbits(n) for _ in range(limit - 2)]
        words = list(dict.fromkeys(words))
        while len(words) < limit:
            x = rng.getrandbits(n)
            if x not in words:
                words.append(x)
    labels = [format(v, f"0{n}b")[::-1] if n else "" for v in words]
    tb = [
        "module __rededa_test;",
        *signals,
        f"{top} dut({','.join(bindings)});",
        "initial begin",
    ]
    for a in labels:
        if n:
            tb.append(
                "{" + ",".join(ins[::-1]) + "} = " + str(n) + "'b" + a[::-1] + ";"
            )
        tb.append('#1 $display("EDA %b", {' + ",".join(outs[::-1]) + "});")
    tb += ["$finish;", "end", "endmodule"]
    (out / "tb.sv").write_text("\n".join(tb), encoding="utf8")
    (out / "input.sv").write_bytes(path.read_bytes())
    for cmd in [
        [
            "iverilog",
            "-g2012",
            "-s",
            "__rededa_test",
            "-o",
            "oracle.vvp",
            "input.sv",
            "tb.sv",
        ],
        ["vvp", "oracle.vvp"],
    ]:
        r = subprocess.run(
            cmd, cwd=out, capture_output=True, text=True, errors="replace", timeout=60
        )
        if r.returncode:
            raise ValueError(r.stderr or r.stdout)
    results = [x[4:][::-1] for x in r.stdout.splitlines() if x.startswith("EDA ")]
    if len(results) != len(labels) or any(
        len(a) != m or set(a) - set("01") for a in results
    ):
        raise ValueError("RTL simulation failed or returned X/Z")
    return list(zip(labels, results))


def add(p, d, s=1):
    return tuple(x + s * y for x, y in zip(p, d))


UP = (0, 1, 0)


def extract(l, vectors):
    """Read only voxel types and I/O locations. Reverse flood over dust, stopping
    at driver boundaries. Simulate the extracted DAG in parallel bit lanes."""
    blocks = l.blocks
    kinds = {p: b.split("[")[0] for p, b in blocks.items()}

    def at(p):
        return kinds.get(p, "air")

    def glass(p):
        return at(p).endswith("glass")

    facing = {
        p: DIR[re.search("facing=(\\w+)", b)[1]]
        for p, b in blocks.items()
        if at(p) == "repeater"
    }
    for p, b in kinds.items():
        below = add(p, UP, -1)
        if b in (DUST, "repeater", TORCH, "lever") and at(below) in (
            "air",
            DUST,
            "repeater",
            TORCH,
            "lever",
        ):
            raise ValueError(f"unsupported device {p}")
        if b == TORCH and (at(below) != SOLID or at(add(p, UP)) != SOLID):
            raise ValueError(f"bad torch column {p}")
        if b == "repeater":
            for d in DIR.values():
                q = add(p, d, -1)
                if facing.get(q) == d and d != facing[p]:
                    raise ValueError(f"possible lock at {p}")
    sources = {p for p in kinds if at(p) in ("lever", "redstone_block")}
    devices = set(facing) | {p for p in kinds if at(p) in (TORCH, LAMP)}
    edges = {}
    for p in kinds:
        if at(p) != DUST:
            continue
        links = []
        below = add(p, UP, -1)
        if at(below) == SOLID and at(add(p, UP, -2)) == TORCH:
            links.append(add(p, UP, -2))
        for d in DIR.values():
            q = add(p, d, -1)
            if at(q) == DUST or q in sources or facing.get(q) == d:
                links.append(q)
            low, high = add(q, UP, -1), add(q, UP)
            if at(low) == DUST and (at(q) == "air" or glass(q)):
                links.append(low)
            if at(high) == DUST and not glass(q) and at(q) != "air":
                links.append(high)
        edges[p] = links

    longest = 0
    deps = {}
    for p in sorted(devices):
        if p in facing:
            starts = [add(p, facing[p], -1)]
        else:
            # In this PDK a torch's support is driven only by a repeater.
            goal = add(p, UP, -1) if at(p) == TORCH else p
            starts = [
                add(goal, d, -1)
                for d in DIR.values()
                if facing.get(add(goal, d, -1)) == d
                or (at(p) == LAMP and at(add(goal, d, -1)) == DUST)
            ]
        queue = deque((q, 0) for q in starts)
        seen, drivers = set(), set()
        while queue:
            q, length = queue.popleft()
            if q in seen:
                continue
            seen.add(q)
            if q in devices or q in sources:
                if length <= l.pdk["dust_power"]:
                    drivers.add(q)
                    longest = max(longest, length)
            elif q in edges:
                queue.extend((v, length + 1) for v in edges[q])
        if not drivers:
            # Constant zero is a deliberately unpowered glass-terminated rail.
            if not any(
                q in edges and l.tags[q] == "IO" and at(add(q, (1, 0, 0))) == "glass"
                for q in seen
            ):
                raise ValueError(f"open or attenuated signal at {p}")
        deps[p] = drivers
    mask = (1 << len(vectors)) - 1
    values = {p: mask for p in sources}
    timing = {p: 0 for p in sources}
    prev = {}
    for j, p in enumerate(l.inputs.values()):
        values[p] = sum(int(a[j]) << i for i, (a, _) in enumerate(vectors))
    for p in TopologicalSorter(deps).static_order():
        if p in sources:
            continue
        parents = deps[p]
        bits = 0
        for q in parents:
            bits |= values[q]
        values[p] = mask ^ bits if at(p) == TORCH else bits
        prev[p] = max(sorted(parents), key=timing.get, default=None)
        timing[p] = timing.get(prev[p], 0) + (0 if at(p) == LAMP else 1)
    for i, (a, b) in enumerate(vectors):
        actual = "".join(str(values[p] >> i & 1) for p in l.outputs.values())
        if b != actual:
            raise ValueError(f"physical vs RTL mismatch {a}: {actual} expected {b}")
    p = max(l.outputs.values(), key=timing.get)
    delay = timing[p]
    chain = []
    while p is not None:
        chain.append([*p, at(p)])
        p = prev.get(p)
    return dict(
        delay_rt=delay,
        settle_gt=delay * l.pdk["tick_gt"] + l.pdk["lamp_off_gt"],
        critical_path=chain[::-1],
        max_dust=longest,
        devices=len(devices),
        vectors=len(vectors),
        coverage="exhaustive" if len(vectors) == 1 << len(l.inputs) else "sampled",
        materials=dict(Counter(kinds.values())),
    )
