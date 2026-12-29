"""Single-clock, rising-edge bank with a real redstone return path."""

import subprocess
from collections import deque

from ..pnr.layout import BUS, DUST, GLASS, LAMP, SOLID, VIA


def reference(g, path, top, out, limit):
    # Enumerate one-step RTL transitions. The physical circuit is never forced:
    # a second pass finds a walk through the reachable state/input pairs.
    n = len(g.outputs)
    controls = list(g.inputs)[n:]
    m = len(controls)
    if 1 << (n + m) > limit:
        raise ValueError("sequential signoff requires the complete transition table")
    lines = ["module __rededa_test;"]
    bindings, inputs = [], []
    for name, (direction, bits) in g.ports.items():
        kind = "wire" if direction == "Out" else "reg"
        lines.append(f"{kind} [{len(bits) - 1}:0] p_{name};")
        bindings.append(f".{name}(p_{name})")
        if direction == "In" and name != g.clock:
            inputs.append("p_" + name)
    lines += [f"{top} dut({','.join(bindings)});", "initial begin"]
    labels = []
    for i in range(1 << (n + m)):
        label = format(i, f"0{n + m}b")[::-1]
        labels.append(label)
        lines += [f"p_{g.clock}=0; dut.{g.state}={i % (1 << n)};"]
        if inputs:
            lines.append("{" + ",".join(inputs[::-1]) + "}=" + str(i >> n) + ";")
        lines.append(f'#1 p_{g.clock}=1; #1 $display("EDA %b", p_{g.state});')
    lines += ["$finish; end", "endmodule"]
    (out / "tb.sv").write_text("\n".join(lines))
    (out / "input.sv").write_bytes(path.read_bytes())
    subprocess.run(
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
        cwd=out,
        check=True,
        timeout=60,
    )
    sim = subprocess.check_output(["vvp", "oracle.vvp"], cwd=out, text=True, timeout=60)
    table = dict(
        zip(
            labels,
            [v[4:][::-1] for v in sim.splitlines() if v.startswith("EDA ")],
            strict=True,
        )
    )
    if any(set(v) - set("01") for v in table.values()):
        raise ValueError("unknown sequential result")
    zero = q = "0" * n
    actions = list(dict.fromkeys(v[n:] for v in table))
    trace, visited = [("0" * (m + 1), q)], set()

    def path_to(predicate):
        queue, seen = deque([(q, [])]), set()
        while queue:
            state, steps = queue.popleft()
            if state in seen:
                continue
            seen.add(state)
            if predicate(state):
                return steps
            for a in actions:
                queue.append((table[state + a], steps + [a]))
        raise ValueError(
            "state machine needs a path back to reset for repeatable game testing"
        )

    def advance(a):
        nonlocal q
        trace.append((a + "0", q))
        visited.add(q + a)
        q = table[q + a]
        trace.append((a + "1", q))
        # Exercise hold by changing data while the clock is high.
        flip = "".join("0" if c == "1" else "1" for c in a)
        trace.extend([(flip + "1", q), (flip + "0", q)])

    reachable = {zero}
    while True:
        more = {table[s + a] for s in reachable for a in actions}
        if more <= reachable:
            break
        reachable |= more
    for state in sorted(reachable):
        for a in actions:
            if state + a not in visited:
                for b in path_to(lambda s: s == state):
                    advance(b)
                advance(a)
    for a in path_to(lambda s: s == zero):
        advance(a)
    if len(trace) > 4096:
        raise ValueError("sequential walk exceeds 4096 samples")
    return list(table.items()), trace, len(visited)


def align(nl):
    """Give each D pin a separate track and return on the X axis."""

    def depth(i):
        if i not in levels:
            levels[i] = 1 + max(depth(abs(t)) for t in nl.cells[i][0])
        return levels[i]

    levels = {i: 0 for i in [*nl.inputs.values(), *nl.constants]}
    d = max(map(depth, nl.outputs.values()))
    pad = d % 2 or (
        2 if not d or len(set(nl.outputs.values())) != len(nl.outputs) else 0
    )
    for _ in range(pad):
        for name, v in nl.outputs.items():
            i = max([*nl.cells, *nl.inputs.values(), *nl.constants]) + 1
            nl.cells[i] = ([v], False)
            nl.outputs[name] = i


def close_loop(l, clock):
    """Replace virtual Q levers and D lamps by master/slave locks, a shared
    two-phase clock tree and solid descending staircases. The bank is at Y=64."""
    ff = l.pdk["cells"]["DFF_P"]
    stair = l.pdk["cells"]["DOWN"]
    if (ff["master_x"], ff["slave_x"], ff["pitch"]) != (14, 8, 4) or len(
        l.outputs
    ) > ff["max_bits"]:
        raise ValueError("unsupported register bank geometry")
    if stair["support"] != "smooth_quartz" or not 3 <= stair["max_run"] <= 12:
        raise ValueError(
            "return steps must use solid quartz with sufficient power margin"
        )
    if l.pdk["pitch"] != ff["pitch"]:
        raise ValueError("DFF bank requires pitch 4")
    y = l.base
    top = l.stages[-1]["y"]
    l.tag = "CLK"
    l.clock = clock
    l.inputs[clock] = (9, y - 2, 8)
    l.device(l.inputs[clock], "lever[face=floor,facing=west]", "white_concrete")
    count = len(l.outputs)
    for x in range(6, 13):
        l.wire((x, y - 2, 7), BUS)
    for x in (6, 12):
        l.rep((x, y - 2, 6), "south")
        if x == 6:
            l.put((x, y - 2, 5), SOLID)
            l.put((x, y - 2, 4), "redstone_wall_torch[facing=north]")
        else:
            for z in (4, 5):
                l.wire((x, y - 2, z), BUS)
        for z in range(3, 1 - 4 * (count - 1), -1):
            l.wire((x, y - 2, z), BUS)
    for j, name in enumerate(l.outputs):
        z = -4 * j
        l.tag = "FF." + name
        for p in [(5, y, z), (5, y - 1, z), (2, top, z), (3, top, z), (3, top - 1, z)]:
            del l.blocks[p], l.tags[p]
        del l.inputs[name]
        for x in (8, 14):
            l.wire((x - 1, y - 1, z + 2), VIA)
            l.wire((x, y, z + 2), VIA)
            l.rep((x, y, z + 1), "south")
        for x in range(5, 15):
            if x in (8, 11, 14):
                l.rep((x, y, z), "east")
            else:
                l.wire((x, y, z), GLASS)
        l.rep((5, y, z + 1), "north")
        l.outputs[name] = 5, y, z + 2
        l.put(l.outputs[name], LAMP)
        # OR's folded stair exposes a lower step at x=6. NOR has a flat exit.
        if (5, top, z) not in l.blocks:
            for x in (5, 6):
                l.wire((x, top, z), GLASS)
        l.wire((7, top, z), GLASS)
        l.rep((8, top, z), "west")
        for b in range(z, z - 3, -1):
            l.wire((9, top, b), stair["support"] if b == z - 2 else GLASS)
        x, h, run = 9, top, 3
        while h > y:
            if run == stair["max_run"]:
                x += 1
                l.rep((x, h, z - 2), "west")
                x += 1
                l.wire((x, h, z - 2), "smooth_quartz")
                run = 1
            x, h, run = x + 1, h - 1, run + 1
            l.wire((x, h, z - 2), "smooth_quartz")
        for b in (z - 1, z):
            l.wire((x, y, b), GLASS)
        for u in range(x - 1, 14, -1):
            if (x - 1 - u) % 13 == 0:
                l.rep((u, y, z), "east")
            else:
                l.wire((u, y, z), GLASS)
    l.size = [max(a) - min(a) + 1 for a in zip(*l.blocks)]
    verify_bank(l)


def verify_bank(l):
    """Check the return stair and lock sites omitted by the combinational cut."""
    for name, (_, y, b) in l.outputs.items():
        z = b - 2
        for x in (8, 14):
            if (
                l.blocks.get((x, y, z)) != "repeater[facing=east,delay=1]"
                or l.blocks.get((x, y, z + 1)) != "repeater[facing=south,delay=1]"
            ):
                raise ValueError(f"bad clock lock for {name}")
        h = l.stages[-1]["y"]
        x = 9
        while h > y:
            if l.blocks.get((x, h - 1, z - 2)) != "smooth_quartz":
                raise ValueError(f"nonconductive descent at {(x, h, z - 2)}")
            if l.blocks.get((x + 1, h, z - 2)) == "repeater[facing=west,delay=1]":
                x += 2
            x, h = x + 1, h - 1
            if l.blocks.get((x, h, z - 2)) != DUST:
                raise ValueError(f"open feedback stair for {name}")
