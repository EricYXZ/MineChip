"""Read official Pure Engineering proof/world data, with no game execution.

Only archives pinned below are accepted. There is no filesystem extraction,
command evaluation, or use of foreign datapacks. Outputs contain counts, not
build files or a reproduction of any vendor's circuit.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import struct
import urllib.request
import zlib
from pathlib import Path
from zipfile import ZipFile

import nbtlib
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PAGE = "https://www.pureengineering.com/projects/verilog-to-redstone-chip-compiler/"
BASE = "https://www.pureengineering.com/assets/downloads/"
FILES = {
    "proof": (
        "redstone-chip-compiler-proof-bundle.zip",
        "4c9cedb2efae476b04462c818d972c24c2bd5c071d439f5cd5e1cc5c7ec40b69",
    ),
    "showcase": (
        "redstone-chip-compiler-world-mc1.21.4.zip",
        "74a436e3d35d90ad1fceb78cfb4bf2f76924901315f2a28d500b1b1aa1877cbc",
    ),
    "campus": (
        "serv-riscv-standalone-mc1.21.4.zip",
        "2dc19ce010e25735ef71983c4ca736446a8fc56e57833acab859a4f4f89fe81a",
    ),
    "gen3": (
        "gen3-compact-sierpinski-mc1.21.4.zip",
        "deccb82dec5a1cea841eb38d83a6daac264b317b471f08a20564e6918f521b36",
    ),
}
TERRAIN = {"air", "void_air", "cave_air", "grass_block", "dirt", "bedrock"}
DIGITAL = {
    "repeater",
    "comparator",
    "redstone_wire",
    "redstone_torch",
    "redstone_wall_torch",
    "observer",
    "redstone_block",
    "lever",
    "redstone_lamp",
    "waxed_copper_bulb",
    "powered_rail",
}
NAMES = ["air"]
INDEX = {"air": 0}


def archive(folder: Path, key: str, fetch: bool) -> ZipFile:
    name, digest = FILES[key]
    path = folder / name
    if not path.exists() and fetch:
        folder.mkdir(exist_ok=True, parents=True)
        with urllib.request.urlopen(BASE + name, timeout=90) as res:
            blob = res.read(16 * 1024 * 1024)
        if hashlib.sha256(blob).hexdigest() != digest:
            raise ValueError(f"unrecognized download: {name}")
        path.write_bytes(blob)
    if not path.is_file():
        raise FileNotFoundError(
            f"missing {path}; pass --fetch to obtain the public release"
        )
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"unrecognized archive: {path}")
    return ZipFile(path)


def palette(name: str) -> int:
    if name in TERRAIN:
        return 0
    if name not in INDEX:
        INDEX[name] = len(NAMES)
        NAMES.append(name)
    return INDEX[name]


def chunks(z: ZipFile, bounds=None):
    """Decode the overworld only. Bounds use inclusive world X/Y/Z."""
    for filename in sorted(z.namelist()):
        match = re.fullmatch(r"[^/]+/region/r\.(-?\d+)\.(-?\d+)\.mca", filename)
        if not match:
            continue
        rx, rz = map(int, match.groups())
        if bounds:
            (x0, _, z0), (x1, _, z1) = bounds
            if not (x0 // 512 <= rx <= x1 // 512 and z0 // 512 <= rz <= z1 // 512):
                continue
        region = z.read(filename)
        for i in range(1024):
            off = int.from_bytes(region[4 * i : 4 * i + 3], "big") * 4096
            if not off:
                continue
            cx = rx * 32 + i % 32
            cz = rz * 32 + i // 32
            if bounds and not (
                x0 // 16 <= cx <= x1 // 16 and z0 // 16 <= cz <= z1 // 16
            ):
                continue
            n, kind = struct.unpack_from(">IB", region, off)
            if kind != 2:
                raise ValueError(f"unexpected Anvil compression {kind}")
            raw = zlib.decompress(region[off + 5 : off + 4 + n])
            chunk = nbtlib.File.parse(io.BytesIO(raw))
            if (cx, cz) != (int(chunk["xPos"]), int(chunk["zPos"])):
                raise ValueError("unexpected chunk coordinate")
            yield cx, cz, chunk


def unpack(st):
    ids = np.array(
        [palette(str(e["Name"]).removeprefix("minecraft:")) for e in st["palette"]],
        dtype=np.int32,
    )
    if ids.size == 1:
        return None if ids[0] == 0 else np.full(4096, ids[0], dtype=np.int32)
    if not ids.any():
        return None
    bits = max(4, (len(ids) - 1).bit_length())
    k = 64 // bits
    a = np.asarray(st["data"], dtype=np.int64).view(np.uint64)
    # Java 1.21.4 packs each long separately, padding unused high bits.
    if a.size != (4096 + k - 1) // k:
        raise ValueError(f"unexpected packed palette length {a.size}")
    shifts = np.arange(k, dtype=np.uint64) * bits
    idx = ((a[:, None] >> shifts) & ((1 << bits) - 1)).ravel()[:4096]
    return ids[idx]


def world(z, bounds=None):
    arrays = []
    for cx, cz, chunk in chunks(z, bounds):
        for sec in chunk["sections"]:
            if "block_states" not in sec:
                continue
            ids = unpack(sec["block_states"])
            if ids is None:
                continue
            addr = np.flatnonzero(ids)
            a = np.empty((len(addr), 4), dtype=np.int32)
            a[:, 0] = cx * 16 + addr % 16
            a[:, 1] = int(sec["Y"]) * 16 + addr // 256
            a[:, 2] = cz * 16 + (addr // 16) % 16
            a[:, 3] = ids[addr]
            arrays.append(a)
    if not arrays:
        raise ValueError("no nonterrain blocks")
    data = np.concatenate(arrays)
    return crop(data, bounds) if bounds else data


def crop(data, bounds):
    low, high = bounds
    keep = np.ones(data.shape[0], dtype=bool)
    for i in range(3):
        keep &= (data[:, i] >= low[i]) & (data[:, i] <= high[i])
    return data[keep]


def counts(a):
    return dict(
        sorted(
            ((NAMES[i], int(n)) for i, n in enumerate(np.bincount(a[:, 3])) if n),
            key=lambda kv: (-kv[1], kv[0]),
        )
    )


def bounds_of(a):
    return [a[:, :3].min(axis=0).tolist(), a[:, :3].max(axis=0).tolist()]


def summary(a):
    bbox = bounds_of(a)
    size = [hi - lo + 1 for lo, hi in zip(*bbox)]
    m = counts(a)
    return {
        "non_terrain": len(a),
        "tight_bounds": bbox,
        "size_xyz": size,
        "footprint": size[0] * size[2],
        "volume": size[0] * size[1] * size[2],
        "materials": m,
        "dust_count": m.get("redstone_wire", 0),
        "command_blocks": sum(v for k, v in m.items() if k.endswith("command_block")),
    }


def stack_trace(proof: ZipFile):
    names = ("t0", "t1", "n0", "n1", "carry", "phase", "valid_top", "valid_next")
    receipt = json.loads(proof.read("night-cpu-proof-receipt.json"))
    rows = []
    labels = ("RESET", "PUSH", "ADD", "NAND")
    for edge in receipt["edges"]:
        if not (
            edge["pass_2d"]
            and edge["pass_3d"]
            and edge["observed_2d"] == edge["expected"] == edge["observed_3d"]
        ):
            raise ValueError("vendor proof receipt is not internally consistent")
        if edge["opcode"] not in labels:
            raise ValueError("unknown op")
        data = "".join(str(int(tag == edge["opcode"])) for tag in labels) + str(
            edge["literal"]
        )
        word = "".join(str(edge["expected"][key]) for key in names)
        rows.append(
            (str(edge["edge"]), edge["opcode"], str(edge["literal"]), data, word)
        )
    if [int(r[0]) for r in rows] != list(range(1, 21)):
        raise ValueError("incomplete receipt")
    return rows


def verify_proof(proof):
    checks = {}
    for line in proof.read("SHA256SUMS.txt").decode("ascii").splitlines():
        digest, name = line.split(None, 1)
        if hashlib.sha256(proof.read(name)).hexdigest() != digest:
            raise ValueError(f"bad proof member {name}")
        checks[name] = digest
    if set(checks) != set(proof.namelist()) - {"SHA256SUMS.txt"}:
        raise ValueError("unchecked proof member")
    rows = stack_trace(proof)
    with (HERE / "stack20.csv").open(encoding="ascii", newline="") as f:
        reader = csv.reader(f)
        if (
            next(reader) != ["edge", "op", "literal", "inputs", "expected"]
            or [tuple(r) for r in reader] != rows
        ):
            raise ValueError("stack20.csv does not match the pinned measurements")
    return {
        "checked_proof_members": len(checks),
        "stack_trace": {
            "source": "night-cpu-proof-receipt.json",
            "sha256": checks["night-cpu-proof-receipt.json"],
            "steps": len(rows),
            "output_bits": 8,
            "matches_both_vendor_receipts": True,
        },
    }


def slab_summary(points):
    """Remove only the *whole* lowest plane as a sensitivity check."""
    row = summary(points)
    ground = points[:, 1].min()
    floor = points[points[:, 1] == ground]
    if len(floor) != row["footprint"] or counts(floor) != {"stone": row["footprint"]}:
        raise ValueError("expected a full, plain stone slab")
    row["stone_floor"] = len(floor)
    row["excluding_floor"] = len(points) - len(floor)
    row["nonstone"] = len(points) - row["materials"]["stone"]
    return row


def unpadded_area(pts):
    """A comparison of signal envelopes independent of solid support choices."""
    electrical = pts[np.isin(pts[:, 3], [INDEX[m] for m in DIGITAL if m in INDEX])]
    return summary(electrical)


def parse_showcase(folder, fetch):
    layout_files = {
        "serial_2d": "serial-stack-2d-layout.json",
        "serial_3d": "serial-stack-3d-layout.json",
        "serv_3d": "serv-rv32i-3d-layout.json",
        "baseline_676w": "baseline-676w-layout.json",
    }
    rows = {}
    with (
        archive(folder, "proof", fetch) as proof,
        archive(folder, "showcase", fetch) as z,
    ):
        audit = verify_proof(proof)
        manifest = json.loads(proof.read("showcase-manifest.json"))
        for label, filename in layout_files.items():
            meta = json.loads(proof.read("layouts/" + filename))
            start = manifest[label]["origin"]
            extent = manifest[label]["size"]
            high = [v + d - 1 for v, d in zip(start, extent, strict=True)]
            pts = world(z, (start, high))
            row = slab_summary(pts)
            if row["non_terrain"] != meta["blocks"] or row["size_xyz"] != extent:
                raise ValueError(f"manifest mismatch in {label}")
            signals = unpadded_area(pts)
            if signals["non_terrain"] != meta["signal_blocks"]:
                raise ValueError(f"signal mismatch in {label}")
            reported = {
                k: v
                for k, v in meta.items()
                if k
                in {
                    "compiler",
                    "top_module",
                    "source_sha256",
                    "cells",
                    "nets",
                    "tiers",
                    "latches_count",
                    "vias",
                    "total_route_repeaters",
                    "critical_path_ticks",
                    "min_safe_half_clock_ticks",
                    "drc_errors",
                    "min_sink_strength",
                    "routing_layers",
                    "pathfinder_iters",
                    "max_repeaters",
                    "blocks",
                    "signal_blocks",
                }
            }
            rows[label] = {
                "measured": row,
                "signals_only": signals,
                "declared": reported,
            }
    return rows, audit


def contiguous_floor(a, seed):
    """Expand from the horizontal glass projection through a full stone footprint.

    Use only Y=-60 for the footprint, not a ratio fitted to published dimensions.
    A partial row of fanout cables is not counted as part of the core slab.
    """
    floor = a[(a[:, 1] == -60) & (a[:, 3] == INDEX["stone"])]
    coords = set(zip(floor[:, 0].tolist(), floor[:, 2].tolist()))
    (x0, _, z0), (x1, _, z1) = seed

    def full_x(x):
        return all((x, z) in coords for z in range(z0, z1 + 1))

    def full_z(z):
        return all((x, z) in coords for x in range(x0, x1 + 1))

    if not all(full_x(x) for x in range(x0, x1 + 1)):
        raise ValueError("glass extends beyond the presumed slab")
    while full_x(x0 - 1):
        x0 -= 1
    while full_x(x1 + 1):
        x1 += 1
    while full_z(z0 - 1):
        z0 -= 1
    while full_z(z1 + 1):
        z1 += 1
    return [[x0, -60, z0], [x1, 319, z1]]


def gen3_measurements(a):
    glass = a[a[:, 3] == INDEX["glass"]]
    floor = contiguous_floor(a, bounds_of(glass))
    core = crop(a, floor)
    # The original tower occupies the rightmost isolated X band of the map.
    xs = np.unique(a[:, 0])
    left, right = xs[:-1], xs[1:]
    gaps = [(int(x), int(y)) for x, y in zip(left, right) if y - x >= 16]
    if not gaps:
        raise ValueError("expected an air gap between campus and old core")
    xlast, xfirst = gaps[-1]
    old = a[a[:, 0] >= xfirst]
    if xlast <= floor[1][0]:
        raise ValueError("unexpected overlap with comparison tower")
    core_stats = slab_summary(core)
    old_stats = slab_summary(old)
    return {
        "scope": "Overworld only. Air, bedrock, dirt and grass blocks omitted. Includes floor and in-box wiring.",
        "world": summary(a),
        "functional_campus": summary(a[a[:, 0] <= xlast]),
        "glass_seed": bounds_of(glass),
        "x_gap_endpoints": [xlast, xfirst],
        "inferred_core": core_stats,
        "core_signals": unpadded_area(core),
        "parked_tower": old_stats,
        "tower_volume_over_core": round(old_stats["volume"] / core_stats["volume"], 6),
    }


def measure(folder: Path, fetch: bool):
    showcase, proof = parse_showcase(folder, fetch)
    with archive(folder, "campus", fetch) as z:
        campus = summary(world(z))
    with archive(folder, "gen3", fetch) as z:
        gen3 = gen3_measurements(world(z))
    return {
        "source": PAGE,
        "archives": {k: {"url": BASE + v[0], "sha256": v[1]} for k, v in FILES.items()},
        "verification": proof,
        "showcase": showcase,
        "standalone": campus,
        "gen3": gen3,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, default=ROOT / "build/peer_tmp")
    p.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch the four pinned public archives if absent",
    )
    p.add_argument(
        "--out",
        type=Path,
        help="Optional new results file. By default verify against measurements.json",
    )
    args = p.parse_args()
    obj = measure(args.cache, args.fetch)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf8"
        )
    elif obj != json.loads((HERE / "measurements.json").read_text(encoding="utf8")):
        raise ValueError("measurements differ from the release record")
    for key, row in obj["showcase"].items():
        m = row["measured"]
        print(
            f"{key:16} {m['size_xyz']}   blocks={m['non_terrain']}   dust={m['dust_count']}"
        )
    g = obj["gen3"]
    for key in ("inferred_core", "parked_tower", "functional_campus"):
        m = g[key]
        print(
            f"{key:16} {m['size_xyz']}   blocks={m['non_terrain']}   dust={m['dust_count']}"
        )
    print(f"Gen3 parked tower / compact core volume = {g['tower_volume_over_core']}")
    print(
        "PASS: all archives and proof members verified; reference traces match the pinned receipt."
    )


if __name__ == "__main__":
    main()
