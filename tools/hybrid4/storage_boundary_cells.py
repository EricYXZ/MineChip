"""Typed, sign-preserving imports of two independently replayed physical arrays.

Every equation comes from the frozen voxel extractor or from its local
RedProof oracle. Interface and sample ordinals come from that extractor's
public order. An RTL name is never used to decide which register to move.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import array_obligations as ao, lab_io as io
from .storage_boundary_topology import Shape

INTERNAL = ("inhibit", "suppress", "arrival", "contribution")


@dataclass(frozen=True)
class Circuit:
    sources: dict
    nodes: dict
    outputs: dict
    observed: tuple


@dataclass(frozen=True)
class Unit:
    index: int
    terminals: dict
    oracle: Circuit
    physical: Circuit
    proof: dict


@dataclass(frozen=True)
class Array:
    shape: Shape
    members: dict
    binding: dict


def _sources(shape, bits):
    n = shape.address_bits
    groups = tuple(dict.fromkeys(j // (shape.width // shape.groups) for j in bits))
    return (
        *(("data", j) for j in bits),
        *(("wa", i) for i in range(n)), *(("ra", i) for i in range(n)),
        *(("enable", g) for g in groups), ("pulse",),
    )


def _points(shape, board, bits, binary):
    n, w = shape.address_bits, shape.width
    boundaries = _sources(shape, bits)
    starts = {"data": 0, "wa": w, "ra": w + n, "enable": w + 2*n}
    all_pins = {}
    for key in boundaries:
        if key == ("pulse",):
            p = board.inputs[-1] if binary else board.clocked.pulse
        else:
            p = board.inputs[starts[key[0]] + key[1]]
        all_pins[key] = (p, 0)
    states = {}
    for slot in range(shape.depth):
        for bit in bits:
            index, offset = (bit, 0) if binary else divmod(bit, 4)
            states["q", slot, bit] = (board.q[slot, index], offset)
    require(len(set(all_pins.values())) == len(all_pins)
            and len(set(states.values())) == len(states)
            and not set(all_pins.values()).intersection(states.values()), "aliased physical pin")
    return all_pins, states


def _ordered(inputs):
    return tuple(sorted(inputs, key=inputs.__getitem__))


def _electrodes(shape, board, bits, paths, index):
    """Map each voltage bit and control to a measured physical electrode."""
    rows = {}
    positions = {}
    if board.side == "A":
        require(len(paths) == 1, "more than one binary port bank")
        for code, bit, q, data, lock, off, sense in paths[0]["cells"]:
            slot = shape.codes.index(code)
            require(board.q[slot, bit] == tuple(q), "misordered binary row in electrode table")
            for tag, role, p in (
                ("inhibit", "inhibit", lock), ("suppress", "suppress", off),
                ("write_data", "arrival", data), ("sense", "contribution", sense),
            ):
                key = (role, slot, bit)
                positions[key] = (tuple(p), 0)
                rows.setdefault((tag, tuple(p)), []).append((key, 0))
    else:
        bindings = paths[index]
        require(bindings["lane"] == index and len(bindings["cells"]) == shape.depth,
                "mismatched electrical slice")
        for slot, cell in enumerate(bindings["cells"]):
            code, sample, _, _, _, gate, _ = cell
            require(code == shape.codes[slot] and board.q[slot, index] == tuple(sample)
                    and board.electrodes[index, "read", slot] == tuple(gate),
                    "voltage sample or read contribution differs from the physical cut")
            for tag, role, probe, magnitude in (
                ("write_gate", "inhibit", "write_gate", False),
                ("read_gate", "suppress", "sense_gate", False),
                ("data_in", "arrival", "din", True),
                ("previous_read", "contribution", "read", True),
            ):
                p = board.electrodes[index, probe, slot]
                for bit in bits:
                    key = (role, slot, bit)
                    offset = bit % 4 if magnitude else 0
                    positions[key] = (p, offset)
                    rows.setdefault((tag, p), []).append((key, offset))
    require(len(positions) == len(INTERNAL)*len(bits)*shape.depth, "missing storage electrode")
    return rows, positions


def _contacts(rows, outlets, bits, electrodes):
    ports = {}
    count = 0
    for kind, point, index, width, public in rows:
        require(index == count and width in (1, 4) and public == (kind in ("before", "after")),
                "truncated or incorrectly classified electrode sequence")
        count += width
        if public:
            bit = outlets.index(tuple(point))
            require(bit in bits and (kind, bit) not in ports, "wrong output electrode or repeated flag")
            ports[kind, bit] = index
        for key, offset in electrodes.pop((kind, tuple(point)), ()):
            require(offset < width and key not in ports, "unbound or aliased physical significance")
            ports[key] = index + offset
    require(not electrodes and sum(len(key) == 2 for key in ports) == 2 * len(bits),
            "missing pre/post-edge signal or masked electrode")
    return ports, count


def _decode(rows, inp, state, public, count, *, physical):
    """Keep the local IDs and signs; input and state maps remain separate."""
    order = _ordered(rows["inputs"])
    qs = _ordered(rows["state"])
    inputs = dict(zip(inp, (rows["inputs"][name] for name in order), strict=True))
    cells = dict(zip(state, (rows["state"][name] for name in qs), strict=True))
    roots = {**inputs, **cells}
    require(len(set(roots.values())) == len(roots) and min(roots.values()) > 1,
            "source or state ID aliases the constant supply")
    if physical:
        nodes = {}
        for key, (op, args) in rows["nodes"].items():
            k = int(key)
            if k == 1 or k in roots.values():
                expected = "TRUE" if k == 1 else "IN" if k in inputs.values() else "STATE"
                require(op == expected and not args, "logical pin does not use its signed electrical source")
            else:
                require(op not in ("TRUE", "IN", "STATE"), "unknown or unbound circuit driver")
                nodes[k] = (op, tuple(args))
        step = rows["next"]
    else:
        def resolve(x):
            return {"1": 1, "0": -1}[x] if isinstance(x, str) else x

        nodes = {k: (op, tuple(resolve(x) for x in args)) for k, op, args in rows["gates"]}
        step = rows["next_state"]
    pins = rows["outputs"]
    require(len(pins) == count and set(step) == set(qs), "uncovered physical terminal")
    taps = tuple(pins[f"t{i}"] for i in range(count))
    outputs = {key: taps[i] for key, i in public.items()}
    outputs.update({("next", *key[1:]): step[name] for key, name in zip(state, qs, strict=True)})
    if not physical:
        outputs = {name: resolve(v) for name, v in outputs.items()}
        taps = tuple(resolve(v) for v in taps)
    require(not set(nodes).intersection(roots.values()) and 1 not in nodes,
            "an input pin was overwritten")
    return Circuit(roots, nodes, outputs, taps)


def _unit(folder, shape, board, proof, index):
    binary = board.side == "A"
    bits = tuple(range(shape.width) if binary else range(4*index, 4*index+4))
    pins, states = _points(shape, board, bits, binary)
    outlets = list(board.drivers if binary else board.sockets)
    require(all(digest(folder / name) == h for name, h in proof["hashes"].items())
            and proof["contacts_sha256"] == digest(folder / "contacts.json")
            and proof["free_state_bits"] == len(states)
            and proof["free_inputs"] == len(pins), "different circuit, trace or electrode binding")
    raw = io.read(folder.parent / "bindings.json")["paths"]
    electrodes, internal = _electrodes(shape, board, bits, raw, index)
    ports, count = _contacts(io.read(folder / "contacts.json"), outlets, bits, electrodes)
    require(proof["checked_bits"] == count + len(states), "wrong internal endpoint count")
    oracle, physical = (io.read(folder / name) for name in ("reference.json", "physical.json"))
    for key in ("inputs", "state"):
        require(_ordered(oracle[key]) == _ordered(physical[key]),
                "the oracle and extractor number their terminals differently")
    require(not oracle["initial_state"] and not physical["initial_state"],
            "physical cell proof imposes a startup value")
    actual = _decode(physical, pins, states, ports, count, physical=True)
    reference = _decode(oracle, pins, states, ports, count, physical=False)
    require(actual.sources.keys() == reference.sources.keys()
            and actual.outputs.keys() == reference.outputs.keys(), "unmatched memory shell")
    endpoints = {
        ("next", *key[1:]): value for key, value in states.items()
    }
    endpoints.update({k: (outlets[k[1]], 0) for k in ports if len(k) == 2})
    endpoints.update(internal)
    binding = dict(slice=index, goals=proof["checked_bits"], data=len(pins), q=len(states),
                   contacts=proof["contacts_sha256"], miter=proof["miter_sha256"],
                   trace=proof["hashes"]["redproof.trace"],
                   pins=list(pins.items()), state=list(states.items()), results=list(endpoints.items()))
    return Unit(index, {**pins, **states, **endpoints}, reference, actual, binding)


def load(folder):
    """Regenerate layouts, masked failures, clock and full interface proofs from raw blocks."""
    folder = Path(folder)
    header = io.read(folder / "result.json")
    signed = ao.replay(folder, expected_sha256=header["files_sha256"])
    require(signed == header and signed["status"] == "PROVED" and signed["lvs"] == "PASS",
            "no independent 4/1-bit electrical witness")
    a = signed["sides"]["A"]
    shape = Shape(a["width"], a["groups"], tuple(a["codes"]))
    members, bills = {}, {}
    for side in ("A", "B"):
        record = signed["sides"][side]
        root = folder / side
        board = ao.load_board(root)
        bad = record["negative"]
        require(record["status"] == "PROVED" and record["lvs"] == "PASS"
                and bad and bad["status"] == "COUNTEREXAMPLE" and bad["public"]["status"] == "PROVED"
                and shape.width * shape.depth == record["free_state_bits"]
                and record["proofs"]["clock"]["status"] == record["proofs"]["windows"]["status"]
                == "PROVED", "inactive, constrained or untested write controls")
        slices = 1 if side == "A" else shape.width // 4
        active = tuple(_unit(root / f"slice-{index:02d}", shape, board,
                             record["proofs"][f"slice-{index:02d}"], index)
                       for index in range(slices))
        ownership = [k for unit in active for k in unit.physical.outputs]
        required = {(tag, slot, bit) for tag in ("next", *INTERNAL)
                    for slot in range(shape.depth) for bit in range(shape.width)}
        required.update((role, i) for role in ("before", "after") for i in range(shape.width))
        require(set(ownership) == required and len(ownership) == len(required),
                "absent or multiply driven word endpoint")
        members[side] = active
        bills[side] = dict(
            board=record["layout_sha256"], installation=record["fixture_sha256"],
            aperture=record["proofs"]["windows"]["miter_sha256"],
            generator=record["proofs"]["clock"]["miter_sha256"],
            clock_pin=board.inputs[-1], checked=record["checked_bits"],
            local_fault=bad["fault"], local_falsification=bad["files"]["counterexample.json"],
            splices=[unit.proof for unit in active],
        )
    return Array(shape, members, dict(format=signed["format"], sides=bills,
                                     result=digest(folder / "result.json"),
                                     inventory=signed["files_sha256"]))
