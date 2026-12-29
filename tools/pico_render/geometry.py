"""Reconstruct the PicoRV32 core and optional RAM/ROM from a MineChip Java world.

Run with the repository Python, e.g.
python -m tools.pico_render.geometry build/picorv32 build/study/before

The normal path reopens the ZIP, reproduces the signed snapshot digest and
uses the game's actual optical states. --offline is for provisional framing
only. It reads the placement states, which do not describe powered operation.
"""

from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
import hashlib
import json
import mmap
from pathlib import Path
import re
import time

import numpy as np

from rededa.export import anvil
from .scope import Selection


def read(file):
    return json.loads(file.read_bytes())


def write(file, value, *, compact=False):
    options = {"separators": (",", ":")} if compact else {"indent": 2}
    file.write_text(json.dumps(value, ensure_ascii=False, **options) + "\n", encoding="utf8")


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def load_world(source, seal):
    archive = source / (seal["top"] + ".zip")
    check(seal["status"] == "CLOSED" and seal["game"] == "PASS", "expected a closed Java world")
    check(digest(archive) == seal["archive_sha256"], "world archive changed")
    die = seal["die"]
    blocks = anvil.read_blocks(archive, die["low"], die["high"], margin=1)
    snapshot = hashlib.sha256()
    for p in sorted(blocks):
        x, y, z = p
        snapshot.update(f"{x},{y},{z} {blocks[p]}\n".encode())
    check(snapshot.hexdigest() == seal["snapshot_sha256"], "archive snapshot differs from closure")
    return blocks


@lru_cache(maxsize=4096)
def placement(spec):
    kind, attrs = anvil._parse(spec)
    return anvil._state(kind, attrs)


def measure(blocks):
    """Count the selected physical cells and occupied XZ chunks without margins."""
    lo = blocks[:, :3].min(0)
    hi = blocks[:, :3].max(0)
    x, y, z = (hi - lo + 1).tolist()
    ix = blocks[:, 0] // 16 - lo[0] // 16
    iz = blocks[:, 2] // 16 - lo[2] // 16
    return {
        "blocks": len(blocks),
        "die": {"low": lo.tolist(), "high": hi.tolist()},
        "size": [x, y, z],
        "volume": x * y * z,
        "area": x * z,
        "occupied_chunks": len(np.unique(ix * (iz.max() + 1) + iz)),
    }


# This is the unescaped six-field block record emitted for PicoRV32. Scan the
# final array rather than allocating several GB for Python objects and strings.
# The signed count and one-to-one position test reject any skipped record.
RECORD = re.compile(
    rb'\[\s*(-?\d+),\s*(-?\d+),\s*(-?\d+),\s*"([^"\\]+)",'
    rb'\s*"([^"\\]+)",\s*"([^"\\]+)"\s*\]'
)


def extract(source, offline):
    contract = read(source / "signoff.json")
    seal = read(source / "closure.json")
    check(digest(source / "signoff.json") == seal["signoff_sha256"], "signoff changed")
    check(contract["top"] == "pico_board", "expected the PicoRV32 source board")
    for key in ("blocks", "size", "die", "timing", "physical_graph_sha256", "formal"):
        check(contract[key] == seal[key], f"closure differs from signoff at {key}")
    for key in ("layout.json", "input.sv", "route.json", "process.json", "recipe.json"):
        check(digest(source / key) == contract["bindings"][key], f"{key} changed")
    check(contract["formal"]["status"] == "PROVED", "unproved layout")
    blocks = np.empty((seal["blocks"], 5), dtype=np.int32)
    lookup, sections = {}, {}
    seen, roles, owners, categories = Counter(), Counter(), Counter(), Counter()
    with (source / "layout.json").open("rb") as stream:
        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            start = buf.find(b'"blocks": [')
            check(start > 0, "missing layout block array")
            header = json.loads(buf[:start] + b'"blocks":[]}')
            check(header["size"] == seal["size"], "invalid layout size")
            selection = Selection(source, header)
            print("Recovered the exact CPU and memory cones from the route", flush=True)
            saved = None if offline else load_world(source, seal)
            n = total = 0
            for record in RECORD.finditer(buf, start):
                total += 1
                x, y, z, design, tag, role = record.groups()
                p = (int(x), int(y), int(z))
                kind = design.partition(b"[")[0].removeprefix(b"minecraft:").decode()
                state = placement(design.decode()) if offline else saved.pop(p, None)
                if not state or state.partition("[")[0] != kind:
                    raise ValueError(f"missing, repeated or mismatched {kind} at {p}")
                group = selection.choose(p, kind, tag, role)
                if group is None:
                    continue
                seen[kind] += 1
                roles[role.decode()] += 1
                owners[group[0]] += 1
                categories[group[0] + "/" + group[1]] += 1
                i = sections.setdefault(group, len(sections))
                j = lookup.setdefault(state, len(lookup))
                blocks[n] = (*p, j, i)
                n += 1
    check(total == len(blocks), "layout block count disagrees with signoff")
    selection.verify()
    blocks = blocks[:n]
    check(
        not set(seen) & {"lever", "redstone_lamp", "lime_concrete", "lime_stained_glass"},
        "peripheral blocks leaked into the CPU and memory view",
    )
    check(set(owners) == {"CPU", "RAM", "ROM"}, "incomplete memory scope")
    check(len(header["registers"]) == 1779, "unexpected PicoRV32 variant")
    anchors = {}
    for name in ("cpu.cpuregs[1][0]", "cpu.cpuregs[16][16]", "ram[0][0]", "cpu.reg_pc[0]"):
        anchors[name] = header["registers"][name]
    metadata = {
        "sample": "placement" if offline else "Java archive, stopped before first edge",
        "archive_sha256": None if offline else seal["archive_sha256"],
        "snapshot_sha256": None if offline else seal["snapshot_sha256"],
        "layout_sha256": contract["bindings"]["layout.json"],
        "input_sha256": contract["bindings"]["input.sv"],
        "physical_graph_sha256": seal["physical_graph_sha256"],
        "source_board": {
            "formal_bits": seal["formal"]["checked_bits"],
            "blocks": total,
            "period_gt": seal["timing"]["oscillator_gt"],
            "sample_gt": seal["timing"]["sample_gt"],
        },
        **measure(blocks),
        "cpu": measure(blocks[np.array([k[0] == "CPU" for k in sections])[blocks[:, 4]]]),
        "owners": owners,
        "categories": categories,
        "selection": selection.evidence,
        "stages": max(stage["stage"] for stage in header["stages"]),
        "stage_y": [stage["y"] for stage in header["stages"]],
        "register_y": Counter(header["registers"][k]["slave"][1] for k in selection.regs.values()),
        "registers": len(selection.regs),
        "anchors": anchors,
        "materials": seen,
        "roles": roles,
        "palette": list(lookup),
        "sections": list(sections),
    }
    return blocks, metadata


def find_strips(coords, group):
    """Partition one section into short repeated runs, with integer displacements."""
    x, y, z, state, _ = coords.T
    _, family, name = group
    if family == "Signal" and name.startswith("Layer"):
        along_x = int(name.split()[1]) % 2 == 0
        size = (8, 2, 1) if along_x else (1, 2, 8)
    elif family == "Returns":
        size = (1, 32, 1)
    else:
        size = (4, 4, 4)
    u, v, w = size
    # Use the actual min corner of each tile as its origin. A half-cell
    # shift in Y pairs the repeater bed with the glass supporting it.
    a, b, c = x // u * u, (y + 1) // v * v - 1, z // w * w
    order = np.lexsort((z, y, x, c, b, a))
    bases = np.column_stack([a, b, c])[order]
    starts = np.r_[0, np.flatnonzero((bases[1:] != bases[:-1]).any(axis=1)) + 1, len(order)]
    tokens = np.column_stack([x - a, y - b, z - c, state])[order].astype(np.int16)
    keys = [tokens[i:j].tobytes() for i, j in zip(starts[:-1], starts[1:], strict=True)]
    return bases[starts[:-1]], keys


def pack(blocks, metadata):
    """Dictionary-code common patterns. Decompose uncommon ones into single blocks."""
    check(len(metadata["palette"]) < 32768, "palette cannot be encoded as int16")
    masters = {}
    instances = np.empty_like(blocks)
    cursor = 0
    for group_id, group in enumerate(metadata["sections"]):
        selected = blocks[blocks[:, 4] == group_id]
        origins, keys = find_strips(selected, group)
        frequency = Counter(keys)
        for origin, key in zip(origins.tolist(), keys, strict=True):
            if frequency[key] >= 12:
                mid = masters.setdefault(key, len(masters))
                instances[cursor] = (*origin, mid, group_id)
                cursor += 1
                continue
            x, y, z = origin
            for a, b, c, state in np.frombuffer(key, np.int16).reshape(-1, 4).tolist():
                token = np.array([0, 0, 0, state], np.int16).tobytes()
                mid = masters.setdefault(token, len(masters))
                instances[cursor] = (x + a, y + b, z + c, mid, group_id)
                cursor += 1
    templates = [np.frombuffer(k, np.int16).reshape(-1, 4).tolist() for k in masters]
    return instances[:cursor], templates


def verify(blocks, metadata, instances, templates):
    """Independently expand master offsets and compare position, group and full state."""
    order = np.argsort(instances[:, 3])
    bounds = np.r_[0, np.cumsum(np.bincount(instances[:, 3]))]
    expanded = np.empty_like(blocks)
    n = 0
    for i, master in enumerate(templates):
        rows = instances[order[bounds[i] : bounds[i + 1]]]
        for dx, dy, dz, code in master:
            items = expanded[n : n + len(rows)]
            items[:, :3] = rows[:, :3] + (dx, dy, dz)
            items[:, 3] = code
            items[:, 4] = rows[:, 4]
            n += len(rows)
    check(n == len(blocks) == metadata["blocks"], "instance count mismatch")

    def ordered(data):
        return data[np.lexsort((data[:, 2], data[:, 1], data[:, 0]))]

    expected = ordered(blocks)
    check(not (expected[1:, :3] == expected[:-1, :3]).all(axis=1).any(), "duplicate position")
    check(np.array_equal(ordered(expanded), expected), "instances do not reproduce layout")
    return hashlib.sha256(expected.astype("<i4", copy=False).tobytes()).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--offline", action="store_true", help="provisional framing before release")
    args = parser.parse_args(argv)
    dest = args.output.resolve()
    check(dest != args.project.resolve(), "keep the render outside the MineChip release")
    dest.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    blocks, info = extract(args.project, args.offline)
    print(
        f"Read {len(blocks):,} signed positions in {time.perf_counter() - started:.1f}s", flush=True
    )
    instances, templates = pack(blocks, info)
    info["expanded_sha256"] = verify(blocks, info, instances, templates)
    info["instances"] = len(instances)
    info["masters"] = len(templates)
    np.save(dest / "instances.npy", instances)
    write(dest / "masters.json", templates, compact=True)
    info["instances_sha256"] = digest(dest / "instances.npy")
    info["masters_sha256"] = digest(dest / "masters.json")
    write(dest / "board.json", info)
    print(f"PASS {len(instances):,} instances, {len(templates):,} masters, {len(blocks):,} cells")


if __name__ == "__main__":
    main()
