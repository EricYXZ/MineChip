"""Select the routed CPU, the optional RAM and the actual compiled ROM cone.

The two views use one immutable layout. A shared voxel is assigned to the CPU
first, then RAM, then ROM. Switching off the memory collection restores the
CPU-only view, including the shorter spans of shared signal and clock lines.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import json

from examples.picorv32.simulate import graph
from rededa import checkpoint, fabric, negotiated


def ensure(ok, why):
    if not ok:
        raise ValueError(why)


def mapping(raw):
    """Recover the exact scheduled graph and any materialized phase of an RTL bit."""
    g = graph()
    if raw["mapper"] == "parity":
        mapper = fabric.Products(g, 6)
        c = mapper.bind(*mapper.translate("parity"))
        ids = {
            key: [mapper.fixed[p] for p in (val, -val) if p in mapper.fixed]
            for key, val in mapper.table.items()
        }
    else:
        from rededa.synth import compact_logic

        c = compact_logic.cover(g, fanin=6)
        ids = c.boundary_nodes
    plan = negotiated.prepare_plan(
        fabric.plan(c, raw["schedule"]), padding=raw["padding"], lamp_panel="4x6"
    )
    ensure(checkpoint.fingerprint(plan) == raw["binding"], "mapped graph differs from route")
    names = {k: ids.get(abs(v), ()) for k, v in g.net_names.items() if abs(v) != 1}
    return plan, names


@dataclass
class Cone:
    active: set = field(default_factory=set)
    cuts: set = field(default_factory=set)
    taps: dict = field(default_factory=lambda: defaultdict(set))
    terms: set = field(default_factory=set)
    ports: set = field(default_factory=set)

    def trace(self, plan, seeds, origin, *, inputs=None, admit=None):
        """Walk from used D pins to actual drivers, following replicated rails."""
        p = plan.c
        authorized = {p.state[k] for k in p.state if k.startswith(("cpu.", "ram["))}
        stack = list(seeds)
        while stack:
            key = d, n = stack.pop()
            if key in self.active:
                continue
            self.active.add(key)
            gate = plan.rows[d][n]
            if inputs and origin(n) in inputs:
                repeating = d and tuple(map(origin, gate.args)) == (origin(n),)
                if not repeating:
                    self.cuts.add(key)
                    self.ports.add(inputs[origin(n)])
                    continue
            if d == 0:
                ensure(n in authorized or n in p.ties, f"external leaf in selected cone {n}")
                continue
            for a in gate.args:
                if admit and not admit(origin(a)):
                    continue
                src = d - 1, a
                self.taps[src].add(key)
                stack.append(src)


def clock_footprint(plan, raw, palette, selected, base):
    from rededa.pnr import terrace

    return terrace.clock_voxels(plan, raw["sites"], palette, selected, base=base)


def memory_roots(plan, origin, names, cpu):
    """Find *used* memory outputs before the external read-data selector.

    A constant bit need not have a cell. A shared function may supply many
    bits and a complemented net may have two physically distinct drivers.
    Stop on the memory side of the interface and omit external selectors.
    """
    names_by_bit = {
        name: {n for n in names.get(name, ())}
        for port in ("firmware.data", "word")
        for name in (f"{port}[{i}]" for i in range(32))
    }
    rom_ids = {n for k, ids in names_by_bit.items() if k.startswith("firmware.") for n in ids}
    ram_ids = {n for k, ids in names_by_bit.items() if k.startswith("word") for n in ids}
    rom, ram, visited = set(), set(), set()
    stack = list(cpu.cuts)
    while stack:
        key = d, n = stack.pop()
        if key in visited:
            continue
        visited.add(key)
        if origin(n) in rom_ids:
            rom.add(key)
        elif origin(n) in ram_ids:
            ram.add(key)
        elif d:
            stack.extend((d - 1, a) for a in plan.rows[d][n].args)
    matched = {origin(n) for _, n in (rom | ram)}
    found = [k for k, ids in names_by_bit.items() if ids & matched]
    ensure(rom and ram, "failed to locate the physically consumed ROM or RAM output cones")
    expected = {k for k in names_by_bit if k in names}
    ensure(set(found) == expected, f"unmapped memory output(s) {expected - set(found)}")
    ensure(sum(k.startswith("word[") for k in found) == 32, "incomplete RAM read word")
    return rom, ram, found


def write_path(c):
    """Trim board-only branches of the scratch RAM writeback cone.

    Follow the feedback, address, mask and CPU data paths. After a gate
    combines a payload with an external condition, only its payload-bearing
    predecessors or pure in-scope inputs are admitted. This cuts off the
    nibble loader, its shift register and the board-level enable logic.
    """
    outside = set(c.inputs.values())
    payload = set()
    for name, n in c.state.items():
        if name.startswith(("ram[", "cpu.mem_wdata[")):
            payload.add(n)
        if not name.startswith(("cpu.", "ram[")):
            outside.add(n)
    for n, cell in c.gates.items():
        if any(a in outside for a in cell.args):
            outside.add(n)
        if any(a in payload for a in cell.args):
            payload.add(n)
    return lambda n: n not in outside or n in payload


class Selection:
    """Map only accepted physical block records to Blender collections."""

    def __init__(self, source, header):
        raw = json.loads((source / "route.json").read_bytes())
        palette = json.loads((source / "process.json").read_bytes())["palette"]
        plan, names = mapping(raw)
        c = plan.c
        copies = getattr(plan, "copies", {})

        def origin(n):
            while n in copies:
                n = copies[n]
            return n

        self.selected = {k for k in c.state if k.startswith("cpu.")}
        self.ram = {k for k in c.state if k.startswith("ram[")}
        ensure(len(self.selected) == 1465 and len(self.ram) == 256, "PicoRV32 state set changed")
        self.regs = {("FF." + name).encode(): name for name in self.selected | self.ram}
        self.seen = set()
        ports = ["cpu.resetn", "cpu.mem_ready", *(f"cpu.mem_rdata[{i}]" for i in range(32))]
        inputs = {n: k for k in ports for n in names[k]}
        cpu, ram, rom = Cone(), Cone(), Cone()
        cpu.terms = {(plan.end(k), c.next[k]) for k in self.selected}
        cpu.trace(plan, cpu.terms, origin, inputs=inputs)
        ensure(cpu.ports == set(ports), f"unmatched CPU inputs {set(ports) - cpu.ports}")
        ensure(
            not ({(0, c.state[k]) for k in self.ram} & cpu.active),
            "RAM leaked into the CPU-only cone",
        )
        rom_outputs, ram_outputs, found = memory_roots(plan, origin, names, cpu)
        ram.terms = {(plan.end(k), c.next[k]) for k in self.ram}
        ram.trace(plan, ram.terms | ram_outputs, origin, admit=write_path(c))
        rom.trace(plan, rom_outputs, origin)
        addresses = {c.state[f"cpu.mem_addr[{i}]"] for i in range(2, 8)}
        rom_leaves = {n for d, n in rom.active if d == 0 and n not in c.ties}
        ensure(rom_leaves == addresses, "ROM cone is not driven by the six address bits")
        ensure({(0, c.state[k]) for k in self.ram} <= ram.active, "incomplete RAM read path")
        self.evidence = {
            "binding": raw["binding"],
            "cpu_input_bits": len(cpu.ports),
            "cpu_input_taps": len(cpu.cuts),
            "cpu_tracks": len(cpu.active),
            "ram_tracks": len(ram.active),
            "rom_tracks": len(rom.active),
            "ram_read_roots": len(ram_outputs),
            "rom_read_roots": len(rom_outputs),
            "physical_read_bits": sorted(found),
            "rom_address_bits": len(rom_leaves),
            "cpu_landings": Counter(plan.end(k) for k in self.selected),
            "ram_landings": Counter(plan.end(k) for k in self.ram),
        }
        # The chunk optimizer translates all physical endpoints together but
        # keeps the checkpoint's coordinates local to the original route.
        offsets = set()
        for name in self.regs.values():
            x, z = raw["sites"][name]
            a, _, b = header["registers"][name]["d"]
            offsets.add((a - x, b - z))
        ensure(len(offsets) == 1, "register sites disagree with the physical origin")
        dx, dz = offsets.pop()
        self.offset = dx, dz
        base = header["stages"][0]["y"]
        self.cpu_clock = clock_footprint(plan, raw, palette, self.selected, base)
        complete = clock_footprint(plan, raw, palette, self.selected | self.ram, base)
        ensure(self.cpu_clock <= complete, "clock pruning is not monotonic")
        self.ram_clock = complete - self.cpu_clock
        self.evidence["cpu_clock_blocks"] = len(self.cpu_clock)
        self.evidence["memory_clock_blocks"] = len(self.ram_clock)

        self.tracks = defaultdict(list)
        tracks = {(d, n): (lane, launch) for d, n, lane, launch, _ in raw["keys"]}
        for owner, cone in (("CPU", cpu), ("RAM", ram), ("ROM", rom)):
            for d, n in cone.active:
                key = d, n
                axis = 2 if d % 2 else 0
                shift = dz if d % 2 else dx
                taps = [tracks[key][1], *(tracks[t][0] for t in cone.taps[key])]
                if key in cone.terms:
                    lo, hi = None, None
                else:
                    lo, hi = 2 * min(taps) + shift, 2 * max(taps) + shift
                self.tracks[f"L{d}.{n}".encode()].append(
                    ((owner, "Signal", f"Layer {d:02d}"), axis, lo, hi, key in cone.cuts)
                )
            for n, value in c.ties.items():
                if (0, n) in cone.active:
                    self.tracks[f"TIE{value}".encode()].append(
                        ((owner, "Signal", "Constants"), 0, None, None, False)
                    )

    def choose(self, p, kind, tag, role):
        if kind in ("redstone_lamp", "lever") or kind.endswith("_sign"):
            return None
        if tag in self.regs:
            name = self.regs[tag]
            self.seen.add(name)
            owner = "CPU" if name in self.selected else "RAM"
            part = "Register file" if name.startswith("cpu.cpuregs[") else "State"
            return owner, "Returns" if role == b"return" else "Storage", part
        if role == b"clock":
            dx, dz = self.offset
            local = (p[0] - dx, p[1], p[2] - dz)
            if local in self.cpu_clock:
                self.cpu_clock.remove(local)
                return "CPU", "Clock", "Distribution"
            if local in self.ram_clock:
                self.ram_clock.remove(local)
                return "RAM", "Clock", "Distribution"
            return None
        for group, axis, lo, hi, cut in self.tracks.get(tag, ()):
            if role in (b"x", b"z"):
                if lo is not None and not lo <= p[axis] <= hi:
                    continue
            elif cut:
                continue
            return group
        return None

    def verify(self):
        ensure(self.seen == self.selected | self.ram, "missing physical register")
        ensure(not self.cpu_clock and not self.ram_clock, "missing physical clock branches")
