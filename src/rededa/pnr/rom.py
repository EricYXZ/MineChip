"""A powder-free, mask-programmed ROM macro for Minecraft Java Edition.

No case-tree mapping, game commands as logic, runtime initialization or
lookups. Each input drives a pair of true/complement tracks. Every word
line ORs address mismatches. A standing torch where a word line crosses a
bit line writes a 1, while an empty crossing writes a 0.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .. import constraints
from .layout import LAMP, TORCH

_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")


def _image(words, width):
    if type(width) != int or width <= 0:
        raise ValueError("word width must be a positive integer")
    data = list(words)
    if not data:
        raise ValueError("empty ROM image")
    for i, v in enumerate(data):
        if type(v) != int or not 0 <= v < 1 << width:
            raise ValueError(f"word at address {i} does not fit {width} bits: {v!r}")
    return data, max(1, (len(data) - 1).bit_length())


def read_mem(path, width, *, depth=None, radix=16, fill=0):
    """Read an unsigned readmemh/readmemb-style image with hexadecimal @ addresses."""
    if radix not in (2, 16):
        raise ValueError("expected radix 2 or 16")
    if depth is not None and (type(depth) != int or depth < 1):
        raise ValueError("image depth must be positive")
    _image([fill], width)
    text = Path(path).read_text(encoding="utf-8-sig")
    text = re.sub(r"//[^\r\n]*|#[^\r\n]*|/\*.*?\*/", " ", text, flags=re.DOTALL)
    if "/*" in text:
        raise ValueError("unterminated block comment")
    at = 0
    image = {}
    for raw in text.split():
        token = raw.replace("_", "").lower()
        if token.startswith("@"):
            if not re.fullmatch(r"@[0-9a-f]+", token):
                raise ValueError(f"invalid hexadecimal address {raw!r}")
            at = int(token[1:], 16)
            if depth is not None and at >= depth:
                raise ValueError(f"address {at} is outside specified depth")
            continue
        token = token.removeprefix("0x" if radix == 16 else "0b")
        if not re.fullmatch(r"[01]+" if radix == 2 else r"[0-9a-f]+", token):
            raise ValueError(f"invalid base-{radix} word {raw!r} at address {at}")
        value = int(token, radix)
        if depth is not None and at >= depth:
            raise ValueError(f"address {at} is outside specified depth")
        if at in image:
            raise ValueError(f"duplicate write at address {at}")
        if value.bit_length() > width:
            raise ValueError(f"word at address {at} does not fit {width} bits")
        image[at] = value
        at += 1
    if not image:
        raise ValueError("no words found in ROM file")
    length = depth if depth is not None else max(image) + 1
    if length > 16_777_216:
        raise ValueError("image too large for a dense Minecraft macro")
    return [image.get(i, fill) for i in range(length)]


def verilog(words, width, *, top="rom"):
    """Standalone synthesizable reference. Unused address codes return zero."""
    data, n = _image(words, width)
    if not _NAME.fullmatch(top):
        raise ValueError("expected a simple module name")
    lines = [
        f"module {top}(input [{n - 1}:0] addr, output reg [{width - 1}:0] data);",
        "    always @* begin",
        "        case (addr)",
    ]
    lines.extend(
        f"            {n}'h{i:0{(n + 3) // 4}x}: data = {width}'h{v:0{(width + 3) // 4}x};"
        for i, v in enumerate(data)
    )
    lines += [
        f"            default: data = {width}'h0;",
        "        endcase",
        "    end",
        "endmodule",
    ]
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class InferredROM:
    """Visible word packing follows the original HDL ports, LSB first."""

    words: tuple[int, ...]
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    rtl_sha256: str
    gates: int

    @property
    def width(self):
        return len(self.outputs)


def _options(parameters, include_dirs, defines):
    if isinstance(include_dirs, (str, Path)):
        include_dirs = [include_dirs]
    if isinstance(defines, str):
        defines = [defines]
    if isinstance(defines, dict):
        defines = [k if v is None else f"{k}={v}" for k, v in defines.items()]
    return {
        "parameters": dict(parameters or {}),
        "include_dirs": tuple(map(Path, include_dirs)),
        "defines": list(defines),
    }


def _guard(files, top, tmp, options, max_address_bits, max_table_bits, proof_engine):
    """Inspect word-level ports and memories before memory_map or enumeration."""
    from .. import gold

    if not _NAME.fullmatch(top):
        raise ValueError("expected a simple module name")
    if proof_engine not in ("yosys-z3", "redproof", "redproof-native"):
        raise ValueError(f"unknown proof engine {proof_engine!r}")
    for v, largest, label in (
        (max_address_bits, 10, "max_address_bits"),
        (max_table_bits, 65536, "max_table_bits"),
    ):
        if type(v) != int or not 1 <= v <= largest:
            raise ValueError(f"{label} must be in 1..{largest}")
    params = []
    for k, v in options["parameters"].items():
        if not _NAME.fullmatch(k) or not re.fullmatch(r"-?[0-9]+", str(v)):
            raise ValueError("expected simple names and integer parameters")
        params.append(f"-chparam {k} {v}")
    args, digest = gold._stage_sources(
        files, tmp, options["include_dirs"], options["defines"]
    )
    if proof_engine in ("redproof", "redproof-native"):
        if proof_engine == "redproof-native":
            from ..frontend.reference_rtl_native import rom_shape
        else:
            from ..frontend.reference_rtl import rom_shape

        roots = json.loads((tmp / "rtl" / "manifest.json").read_bytes())["roots"]
        ports, memory_bits, sequential = rom_shape(
            [tmp / name for name in roots],
            top,
            parameters=options["parameters"],
            include_dirs=[tmp],
            defines=options["defines"],
        )
        return _bounds(ports, memory_bits, sequential, max_address_bits, max_table_bits, digest)
    script = (
        f"read_verilog -sv {args}\nhierarchy -check -top {top} {' '.join(params)}\n"
        "proc -norom\nflatten\nopt_clean\nwrite_json shape.json\n"
    )
    executable = shutil.which("yosys")
    if not executable:
        raise ValueError("Yosys unavailable for bounded ROM recognition")
    (tmp / "shape.ys").write_text(script, encoding="utf8", newline="\n")
    proc = subprocess.run(
        [executable, "-q", "-s", "shape.ys"],
        cwd=tmp,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if proc.returncode:
        why = proc.stderr.decode("utf8", "replace").replace("\x00", "")
        raise ValueError(f"cannot elaborate candidate ROM: {why[-750:]}")
    shape = tmp / "shape.json"
    if shape.stat().st_size > 32 * 1024**2:
        raise ValueError("word-level ROM candidate exceeds 32 MiB")
    mod = json.loads(shape.read_text(encoding="utf8"))["modules"][top]
    ports = [(p["direction"], len(p["bits"])) for p in mod["ports"].values()]
    memory_bits = sum(m["width"] * m["size"] for m in mod.get("memories", {}).values())
    sequential = any(
        re.search("dff|latch|memwr|^\\$sr$", cell["type"], re.IGNORECASE)
        for cell in mod["cells"].values()
    )
    return _bounds(ports, memory_bits, sequential, max_address_bits, max_table_bits, digest)


def _bounds(ports, memory_bits, sequential, max_address_bits, max_table_bits, digest):
    addr = [size for direction, size in ports if direction == "input"]
    if len(addr) != 1 or any(direction == "inout" for direction, _ in ports):
        raise ValueError("ROM inference requires exactly one input bus and no inout")
    n = addr[0]
    width = sum(size for direction, size in ports if direction == "output")
    if not 1 <= n <= max_address_bits:
        raise ValueError(
            f"address width {n} outside inference budget 1..{max_address_bits}"
        )
    if not 1 <= width <= 256 or (1 << n) * width > max_table_bits:
        raise ValueError(
            f"output width {width} or lookup table exceeds inference budget"
        )
    if memory_bits > max_table_bits:
        raise ValueError("declared RTL memory exceeds inference budget")
    if sequential:
        raise ValueError("ROM inference requires a stateless combinational module")
    return n, width, digest


def _plane(op, pins):
    """Bit-parallel (may-be-zero, may-be-one) values, preserving visible X/Z."""

    def both(a, b):
        return a[0] | b[0], a[1] & b[1]

    def either(a, b):
        return a[0] & b[0], a[1] | b[1]

    a = pins[0]
    if op in ("BUF", "NOT"):
        return a if op == "BUF" else a[::-1]
    b = pins[1]
    if op in ("ANDNOT", "ORNOT"):
        return (both if op == "ANDNOT" else either)(a, b[::-1])
    if op in ("AND", "NAND", "OR", "NOR"):
        value = (both if op.endswith("AND") else either)(a, b)
        return value[::-1] if op.startswith("N") else value
    if op in ("XOR", "XNOR"):
        x = (a[0] & b[0] | a[1] & b[1], a[0] & b[1] | a[1] & b[0])
        return x if op == "XOR" else x[::-1]
    if op in ("MUX", "NMUX"):
        z, o = pins[2]
        x = z & a[0] | o & b[0], z & a[1] | o & b[1]
        return x if op == "MUX" else x[::-1]
    if op in ("AOI3", "AOI4", "OAI3", "OAI4"):
        inner, outer = (both, either) if op.startswith("A") else (either, both)
        tail = pins[2] if len(pins) == 3 else inner(*pins[2:])
        return outer(inner(a, b), tail)[::-1]
    raise ValueError(f"unsupported table operation {op}")


def _table(g, n, width):
    if g.clock or g.state or (len(g.inputs), len(g.outputs)) != (n, width):
        raise ValueError("ROM interface changed between width check and lowering")
    depth = 1 << n
    if len(g.gates) > 100_000 or depth * len(g.gates) > 16_777_216:
        raise ValueError("elaborated circuit exceeds ROM evaluation budget")
    full = (1 << depth) - 1
    planes = {"0": (full, 0), "1": (0, full), "x": (full, full), "z": (full, full)}
    for i, pin in enumerate(g.inputs.values()):
        stride = 1 << i
        ones = full // ((1 << stride) + 1) << stride
        planes[pin] = (full ^ ones, ones)
    for net, op, pins in g.gates:
        planes[net] = _plane(op, [planes[v] for v in pins])
    words = [0] * depth
    for bit, (name, net) in enumerate(g.outputs.items()):
        zeros, ones = planes[net]
        unknown = full ^ (zeros ^ ones)
        if unknown:
            addr = (unknown & -unknown).bit_length() - 1
            raise ValueError(f"unresolved RTL X/Z at {name}, address {addr}")
        while ones:
            one = ones & -ones
            words[one.bit_length() - 1] |= 1 << bit
            ones ^= one
    return InferredROM(
        tuple(words), tuple(g.inputs), tuple(g.outputs), g.source_digest, len(g.gates)
    )


def candidate(files, top, *, parameters=None, include_dirs=(), defines=()):
    """Recognize an eligible stateless table by its elaborated interface.

    This inexpensive shape pass has no external tool dependency. A match still
    needs the all-address truth table, independently extracted LVS and proof.
    """
    from ..frontend.reference_rtl_native import rom_shape

    try:
        ports, bits, sequential = rom_shape(
            files, top, parameters=parameters, include_dirs=include_dirs, defines=defines
        )
        _bounds(ports, bits, sequential, 8, 16384, "")
    except (KeyError, ValueError):
        return False
    return True


def infer(
    path,
    top,
    *,
    parameters=None,
    include_dirs=(),
    defines=(),
    max_address_bits=8,
    max_table_bits=16384,
    proof_engine="redproof-native",
):
    """Recognize a bounded single-input lookup function without executing RTL."""
    from .. import gold

    files = [path] if isinstance(path, (str, Path)) else list(path)
    options = _options(parameters, include_dirs, defines)
    with tempfile.TemporaryDirectory(prefix="rededa-rom-") as scratch:
        folder = Path(scratch)
        n, width, digest = _guard(
            files, top, folder, options, max_address_bits, max_table_bits, proof_engine
        )
        try:
            reference = gold.elaborate(files, top, (), folder, proof_engine=proof_engine, **options)
        except ValueError as exc:
            if "reachable X/Z value" in str(exc):
                raise ValueError(f"unresolved RTL X/Z in ROM {top}: {exc}") from exc
            raise
        if reference.source_digest != digest:
            raise ValueError("source changed during ROM inference")
        return _table(reference, n, width)


def _reduce(data, n, compress):
    """Cover coincident output planes with nonoverlapping ternary address cubes.

    Neighbor cubes (matching all but one cared-for address bit) share outputs.
    Pull up the intersection only if it consumes at least one parent. Thus the
    number of rows never grows and the count of programmed bit-sites falls.
    Each rewrite is an exact mask decomposition, including implicit zero rows.
    """
    full = (1 << n) - 1
    terms = {(full, i): word for i, word in enumerate(data) if word}
    if compress:
        while True:
            best = ()
            for bit in range(n):
                mask = 1 << bit
                pairs = []
                saved_rows = 0
                saved_bits = 0
                for (care, addr), word in terms.items():
                    if not care & mask or addr & mask:
                        continue
                    other = terms.get((care, addr | mask), 0)
                    both = word & other
                    if not both or both not in (word, other):
                        continue
                    saved_rows += int(word == other) + int((care ^ mask, addr) in terms)
                    saved_bits += both.bit_count()
                    pairs.append((care, addr, both))
                if pairs:
                    best = max(best, (saved_rows, saved_bits, -bit, pairs))
            if not best:
                break
            b = 1 << -best[2]
            for care, addr, bits in best[3]:
                for k in ((care, addr), (care, addr | b)):
                    rest = terms[k] ^ bits
                    if rest:
                        terms[k] = rest
                    else:
                        del terms[k]
                merged = (care ^ b, addr)
                terms[merged] = terms.get(merged, 0) | bits
    return [
        (care, addr, terms[care, addr])
        for care, addr in sorted(terms, key=lambda k: (k[1], k[0]))
    ]


def _name(name, k, width):
    return f"{name}[{k}]" if width > 1 else name


class _Array:
    """Only the physical constructor knows the ROM geometry."""

    def __init__(self, base):
        self.base = base
        self.blocks = {}
        self.inputs = {}
        self.outputs = {}
        self.pads = []
        self.vias = []
        self.cells = []
        self.owner = ""
        self.role = ""

    def put(self, x, h, z, state):
        p = x, self.base + h, z
        if p in self.blocks:
            raise ValueError(f"physical ROM overlap at {p}")
        self.blocks[p] = [x, self.base + h, z, state, self.owner, self.role]
        return list(p)

    def diode(self, x, h, z):
        along_x = h != 4
        self.put(x, h - 1, z, "cyan_stained_glass" if along_x else "blue_stained_glass")
        return self.put(
            x, h, z, "repeater[delay=1,facing=" + ("west" if along_x else "north") + "]"
        )

    def port(self, name, kind, contact, socket, face):
        self.pads.append(
            {
                "name": name,
                "kind": kind,
                "contact": contact,
                "socket": socket,
                "facing": face,
            }
        )
        (self.inputs if kind == "input" else self.outputs)[name] = contact

    def tap(self, stage, src, dst, x, h, z, kind):
        pos = self.put(x, h, z, TORCH)
        self.vias.append(
            {
                "stage": stage,
                "src": src,
                "dst": dst,
                "kind": kind,
                "start": [x, self.base + h - 1, z],
                "end": [x, self.base + h + 1, z],
            }
        )
        return pos

    def address(self, names, loads):
        n = len(names)
        for k, name in enumerate(names):
            self.owner = "IN." + name
            self.role = "input"
            z = 4 * k
            socket = self.put(0, 0, z, "lime_concrete")
            port = self.put(-1, 0, z, "lever[face=wall,facing=west]")
            self.port(name, "input", port, socket, "west")
            for sign in (0, 1):
                lane = z + 2 * sign
                if lane not in loads:
                    continue
                self.owner = f"A{k}." + ("T" if sign else "F")
                self.role = "gate"
                if sign:
                    self.put(0, 0, z + 1, "redstone_wall_torch[facing=south]")
                    self.put(0, 1, z + 1, "yellow_concrete")
                    pos = self.put(0, 1, z + 2, "redstone_wall_torch[facing=south]")
                else:
                    pos = self.put(0, 1, z, TORCH)
                self.role = "x"
                for x in range(loads[lane] + 1):
                    if x % 2:
                        self.diode(x, 2, lane)
                    else:
                        self.put(x, 2, lane, "cyan_concrete")
                self.cells.append(
                    {
                        "stage": 1,
                        "id": n + 2 * k + sign,
                        "kind": "BUF" if sign else "INV",
                        "pins": [k],
                        "pos": pos,
                        "bypass": False,
                    }
                )

    def row(self, row, n, index, maskpos):
        care, addr, bits = row
        x = 2 * (index + 1)
        rid = 3 * n + index
        self.owner = f"ROW.{index}"
        self.role = "join"
        pins = []
        contacts = set()
        for k in range(n):
            if not care >> k & 1:
                continue
            bit = addr >> k & 1
            lane = 4 * k + 2 * bit
            pin = n + 2 * k + bit
            pins.append(pin)
            contacts.add(lane)
            self.tap(2, pin, rid, x, 3, lane, "address_mismatch")
        # Blank rows are elided. A cube with no address literals is a
        # hard-wired match; its mismatch rail starts at the PDK zero tie.
        start = 2 * (min(pins) - n) if pins else 4 * n - 2
        final = maskpos[bits.bit_length() - 1]
        for z in range(start, final + 1):
            self.role = "join" if z in contacts else "z"
            if z % 2:
                self.diode(x, 4, z)
            else:
                material = "orange_concrete" if z in contacts else "blue_concrete"
                if not pins and z == start:
                    material = "black_terracotta"
                self.put(x, 4, z, material)
        self.cells.append(
            {
                "stage": 2,
                "id": rid,
                "kind": "MISMATCH",
                "pins": pins,
                "pos": [x, self.base + 4, 4 * n - 1],
                "bypass": False,
            }
        )

    def output(self, rows, n, b, name, z):
        self.owner = "OUT." + name
        self.role = "gate"
        oid = 3 * n + len(rows) + b
        last = 2 * max(1, len(rows))
        sites = [j for j, (_, _, word) in enumerate(rows) if word >> b & 1]
        for j in sites:
            self.tap(3, 3 * n + j, oid, 2 * (j + 1), 5, z, "programmed_one")
        self.role = "x"
        start = 2 * (sites[0] + 1) if sites else last
        programmed = {2 * (j + 1) for j in sites}
        for x in range(start, last + 1):
            self.role = "gate" if x in programmed else "x"
            if x % 2:
                self.diode(x, 6, z)
            else:
                # The material is a readable map of the actual torch mask,
                # not a substitute for the electrical connection underneath.
                block = "yellow_concrete" if x in programmed else "cyan_concrete"
                self.put(x, 6, z, block if sites else "black_terracotta")
        self.role = "output"
        pos = self.diode(last + 1, 6, z)
        socket = self.put(last + 2, 6, z, "yellow_concrete")
        lamp = self.put(last + 3, 6, z, LAMP)
        self.port(name, "output", lamp, socket, "east")
        self.cells.append(
            {
                "stage": 3,
                "id": oid,
                "kind": "BITLINE",
                "pins": [3 * n + j for j in sites],
                "pos": pos,
                "bypass": False,
            }
        )


def make(
    words: list[int],
    width: int,
    *,
    base=68,
    top="rom",
    compress=True,
    input_names=None,
    output_names=None,
    fixed=False,
):
    """Build a portable Weave layout with physical west/east connector banks."""
    data, n = _image(words, width)
    if not _NAME.fullmatch(top):
        raise ValueError("expected a simple module name")
    if type(base) != int or not -64 <= base <= 313:
        raise ValueError("base must allow seven levels in the Java Overworld")

    def names(raw, bus, size):
        pins = [_name(bus, j, size) for j in range(size)] if raw is None else list(raw)
        if len(pins) != size or any(not isinstance(p, str) or not p for p in pins):
            raise ValueError(f"expected {size} distinct {bus} pin names")
        return pins

    ins = names(input_names, "addr", n)
    outs = names(output_names, "data", width)
    if len(set(ins + outs)) != n + width:
        raise ValueError("duplicate ROM pin names")
    # Fixed hard macros reserve every address row, even an all-zero word.
    # The programmable mask may change without moving the pad geometry.
    rows = ([( (1 << n) - 1, i, word) for i, word in enumerate(data)]
            if fixed else _reduce(data, n, compress))
    matrix = _Array(base)
    loads = defaultdict(int)
    for j, (care, addr, _) in enumerate(rows):
        for i in range(n):
            if care >> i & 1:
                loads[4 * i + 2 * (addr >> i & 1)] = 2 * (j + 1)
    matrix.address(ins, loads)
    locations = [4 * n + 2 * b for b in range(width)]
    for i, r in enumerate(rows):
        matrix.row(r, n, i, locations)
    for b, z in enumerate(locations):
        matrix.output(rows, n, b, outs[b], z)
    lo = [min(p[j] for p in matrix.blocks) for j in range(3)]
    hi = [max(p[j] for p in matrix.blocks) for j in range(3)]
    stages = [
        {
            "stage": j,
            "axis": axis,
            "y": base + 2 * j,
            "nets": list(range(n))
            if j == 0
            else [c["id"] for c in matrix.cells if c["stage"] == j],
        }
        for j, axis in enumerate(("X", "X", "Z", "X"))
    ]
    macro = {
        "kind": "ROM",
        "width": width,
        "depth": len(data),
        "address_bits": n,
        "encoded_rows": len(rows),
        "programmed_sites": sum(mask.bit_count() for _, _, mask in rows),
        "raw_ones": sum(w.bit_count() for w in data),
        "cubes": [
            {"care": a, "value": b, "mask": c, "x": 2 * (i + 1)}
            for i, (a, b, c) in enumerate(rows)
        ],
    }
    return {
        "top": top,
        "format": "weave/3",
        "clock": None,
        "registers": {},
        "events": [],
        "inputs": matrix.inputs,
        "outputs": matrix.outputs,
        "pads": matrix.pads,
        "stages": stages,
        "cells": matrix.cells,
        "vias": matrix.vias,
        "low": lo,
        "high": hi,
        "size": [b - a + 1 for a, b in zip(lo, hi)],
        "spawn": [-5, 59, 0],
        "macro": macro,
        "idle_outputs": {outs[b]: data[0] >> b & 1 for b in range(width)},
        "blocks": list(matrix.blocks.values()),
    }


def _emitter_model(layout):
    """Adapt the macro to the same construction/inspection writer as mapped RTL."""
    from types import SimpleNamespace

    chip = SimpleNamespace(
        **{
            key: layout[key]
            for key in (
                "inputs",
                "outputs",
                "clock",
                "registers",
                "stages",
                "events",
                "cells",
                "vias",
                "low",
                "high",
                "size",
                "pads",
            )
        }
    )
    chip.blocks = {}
    chip.tags = {}
    chip.classes = {}
    for x, y, z, block, owner, role in layout["blocks"]:
        q = x, y, z
        chip.blocks[q] = block
        chip.tags[q] = owner
        chip.classes[q] = role
    return chip


def build(
    words,
    width,
    out,
    *,
    base=68,
    top="rom",
    compress=True,
    display=True,
    timeout_ms=60000,
    world_name=None,
    process=None,
    proof_engine="redproof-native",
):
    """Write a complete offline project, eligible for the regular release gate."""
    return _build(
        words,
        width,
        out,
        base=base,
        top=top,
        compress=compress,
        display=display,
        timeout_ms=timeout_ms,
        world_name=world_name,
        process=process,
        proof_engine=proof_engine,
        original=None,
        started=time.perf_counter(),
    )


def build_rtl(
    path,
    top,
    out,
    *,
    parameters=None,
    include_dirs=(),
    defines=(),
    max_address_bits=8,
    max_table_bits=16384,
    base=68,
    compress=True,
    display=True,
    timeout_ms=60000,
    world_name=None,
    process=None,
    proof_engine="redproof-native",
):
    """Infer a table, then prove the extracted array against the original RTL."""
    started = time.perf_counter()
    files = [path] if isinstance(path, (str, Path)) else list(path)
    if (Path(out) / "report.json").exists():
        raise ValueError(
            "choose a fresh output directory to preserve previous evidence"
        )
    opts = _options(parameters, include_dirs, defines)
    table = infer(
        files,
        top,
        max_address_bits=max_address_bits,
        max_table_bits=max_table_bits,
        proof_engine=proof_engine,
        **opts,
    )
    return _build(
        table.words,
        table.width,
        out,
        base=base,
        top=top,
        compress=compress,
        display=display,
        timeout_ms=timeout_ms,
        world_name=world_name,
        process=process,
        proof_engine=proof_engine,
        original=(list(map(Path, files)), opts, table),
        started=started,
    )


def _build(
    words,
    width,
    out,
    *,
    base,
    top,
    compress,
    display,
    timeout_ms,
    world_name,
    process,
    proof_engine,
    original,
    started,
):
    from types import SimpleNamespace

    from .. import emission, formal, inspector, lvs, padcheck, patterns
    from ..export import dump

    out = Path(out)
    if (out / "report.json").exists():
        raise ValueError(
            "choose a fresh output directory to preserve previous evidence"
        )
    process = constraints.array_process("rom", process)
    data, n = _image(words, width)
    named = {}
    if original:
        files, opts, table = original
        named = {"input_names": table.inputs, "output_names": table.outputs}
    l = make(data, width, base=base, top=top, compress=compress, **named)
    if l["low"][1] < process["min_y"] or l["high"][1] > process["max_y"]:
        raise ValueError("ROM exceeds process height constraints")
    out.mkdir(parents=True, exist_ok=True)
    src = out / "input.sv"
    if original:
        if any(src.resolve() == p.resolve() for p in files):
            raise ValueError("use an output folder separate from the source files")
        src.write_bytes(b"\n".join(p.read_bytes() for p in files))
        l["macro"].update(
            source="rtl",
            rtl_sha256=table.rtl_sha256,
            reference_gates=table.gates,
            address_order=list(table.inputs),
            word_order=list(table.outputs),
        )
    else:
        src.write_text(verilog(data, width, top=top), encoding="utf8")
        files, opts = [src], _options(None, (), ())
    (out / "image.hex").write_text(
        "".join(f"{v:0{(width + 3) // 4}x}\n" for v in data), encoding="ascii"
    )
    dump(out / "process.json", process)
    dump(
        out / "recipe.json",
        {
            "top": top,
            "files": [f.name for f in files],
            "parameters": opts["parameters"],
            "defines": opts["defines"],
            "proof_engine": proof_engine,
            "frontend": {"yosys-z3": "yosys", "redproof": "slang", "redproof-native": "native"}[proof_engine],
            "display": display,
            "limit": 1 << n,
            "physical": {
                "macro": "rom",
                "base": base,
                "width": width,
                "depth": len(data),
                "compress": compress,
            },
        },
    )
    dump(
        out / "netlist.json",
        {
            "inputs": list(l["inputs"]),
            "outputs": list(l["outputs"]),
            "macro": l["macro"],
        },
    )
    physical = lvs.extract(l)
    dump(out / "physical.json", physical.graph)
    proof = formal.prove(
        files, top, physical.graph, out / "formal", timeout_ms=timeout_ms,
        proof_engine=proof_engine, **opts
    )
    if original and proof.get("rtl_sha256", table.rtl_sha256) != table.rtl_sha256:
        raise ValueError("RTL source or image changed between inference and proof")
    sx, sy, sz = l["size"]
    area = sx * sz
    stats = physical.stats
    period = max(64, 2 * stats["delay_rt"] + process["clock_guard_gt"] + 4)
    row = {
        "mapper": "mask-merge" if compress else "mask",
        "topology": "rom",
        "gates": len(l["cells"]),
        "blocks": len(l["blocks"]),
        "area": area,
        "volume": area * sy,
        "size": l["size"],
        "delay_rt": stats["delay_rt"],
        "stages": 3,
        "score": area * sy,
    }
    dump(out / "candidates.json", [row])
    report = {
        **stats,
        "top": top,
        "engine": "yosys-rom" if original and proof_engine == "yosys-z3" else "native",
        "format": "weave/3",
        "stages": 3,
        "area": area,
        "volume": area * sy,
        "size": l["size"],
        "vias": len(l["vias"]),
        "registers": 0,
        "core": row,
        "objective": "ROM array",
        "period_gt": period,
        "formal": proof,
        "drc_errors": 0,
        "timing_scope": "settled unclocked ROM, address held to quiescence",
        "game": {"status": "NOT_RUN"},
        "macro": {k: v for k, v in l["macro"].items() if k != "cubes"},
    }
    dump(out / "report.json", report)
    if proof["status"] != "PROVED":
        raise ValueError(
            f"ROM equivalence {proof['status']}: {proof.get('reason', 'see counterexample.json')}"
        )
    # Drive every binary address, including padding positions in a non-power-
    # of-two image. Check both the independent RTL oracle and the source words.
    interface = SimpleNamespace(
        inputs=l["inputs"], outputs=l["outputs"], state={}, clock=None
    )
    prog = patterns.Oracle(out, top, interface).generate(1 << n, None, None)
    for addr, (a, b) in enumerate(prog.vectors):
        v = data[addr] if addr < len(data) else 0
        if a != patterns.word(addr, n) or b != patterns.word(v, width):
            raise ValueError(f"image vs independent RTL readback mismatch at {addr}")
    if len(prog.vectors) != 1 << n:
        raise ValueError("incomplete ROM address coverage")
    dump(out / "vectors.json", prog.vectors)
    dump(out / "states.json", prog.states)
    chip = _emitter_model(l)
    written = emission.chip_files(
        chip, top, out, prog.vectors, period, program=prog, display=display
    )
    written["idle_outputs"] = l["idle_outputs"]
    written["macro"] = l["macro"]
    written["world_name"] = (
        world_name or f"MineChip  ·  {top}  |  ROM {len(data)}×{width}"
    )
    written["blocks"] = written.pop("blocks")
    dump(out / "layout.json", written)
    report["pads"] = padcheck.publish(out, written, physical)
    if display:
        report["display"] = written["display"]
    report.update(
        vectors=len(prog.vectors),
        coverage=prog.coverage,
        clock_edges=0,
        trace="all ROM addresses",
        return_to_zero=prog.restore,
        transitions=0,
        clock=None,
    )
    cfg = {
        "fast": True,
        "dynamic": True,
        "forceChunks": True,
        "keepChunks": True,
        "maxTicks": max(period * 2, 512),
        "settleTicks": max(period * 4, 1024),
        "quietTicks": 14,
        "minTicks": 16,
        "failFast": True,
        "heapMB": 2700 if area > 10000 else 2200,
        "timeoutSeconds": 1800,
    }
    dump(out / "lab.json", cfg)
    report["elapsed_s"] = round(time.perf_counter() - started, 3)
    dump(out / "report.json", report)
    from minechip.paths import desktop_mode
    if not desktop_mode():
        inspector.render(out)
    return report


def _parameter(value):
    name, _, literal = value.partition("=")
    try:
        return name, int(literal, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a parameter NAME=integer") from exc


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    rtl = args[:1] == ["rtl"]
    parser = argparse.ArgumentParser(
        prog="python -m rededa.rom" + (" rtl" if rtl else ""),
        description="Build a physical ROM with all-address equivalence and external pins.",
        epilog=None
        if rtl
        else "Use 'python -m rededa.rom rtl --help' to infer the table from HDL.",
    )
    if rtl:
        parser.add_argument("files", type=Path, nargs="+")
        parser.add_argument(
            "-P", "--parameter", type=_parameter, action="append", default=[]
        )
        parser.add_argument("-I", "--include", type=Path, action="append", default=[])
        parser.add_argument("-D", "--define", action="append", default=[])
        parser.add_argument("--max-address-bits", type=int, default=8)
        parser.add_argument("--max-table-bits", type=int, default=16384)
    else:
        parser.add_argument("image", type=Path)
        parser.add_argument("--width", required=True, type=int)
        parser.add_argument("--depth", type=int)
        parser.add_argument("--radix", type=int, choices=(2, 16), default=16)
    parser.add_argument("--base", type=int, default=68)
    parser.add_argument("--top")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--no-display", action="store_true")
    parser.add_argument("--no-merge", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    parser.add_argument("--proof-engine", choices=("yosys-z3", "redproof", "redproof-native"), default="redproof-native")
    args = parser.parse_args(args[1:] if rtl else args)
    top = args.top or (args.files[0] if rtl else args.image).stem
    out = args.out or Path("build") / top
    options = {
        "base": args.base,
        "display": not args.no_display,
        "compress": not args.no_merge,
        "timeout_ms": args.timeout_ms,
        "proof_engine": args.proof_engine,
    }
    try:
        if rtl:
            report = build_rtl(
                args.files,
                top,
                out,
                parameters=dict(args.parameter),
                include_dirs=args.include,
                defines=args.define,
                max_address_bits=args.max_address_bits,
                max_table_bits=args.max_table_bits,
                **options,
            )
        else:
            words = read_mem(args.image, args.width, depth=args.depth, radix=args.radix)
            report = build(words, args.width, out, top=top, **options)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    macro = report["macro"]
    print(
        f"{top} | {macro['depth']}x{macro['width']} | {report['size']} | {report['blocks']} blocks | "
        f"{report['vectors']} addresses | {report['formal']['status']}"
    )
    print(out.resolve() / "index.html")


if __name__ == "__main__":
    main()
