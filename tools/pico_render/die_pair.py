"""Orthographic die comparisons from two sealed game archives.

Render every placed block as geometry, including tucked-under buses, local pads
and clock risers. The software depth buffer reuses the exact projected geometry
of each block state at all four subpixel phases. No surface is filled across
missing voxels. Camera, scale and exposure are shared by both boards.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import struct
import zlib

import numpy as np

from .geometry import check, digest, load_world, read
from .shapes import Part, SWATCHES, shape

# Right, down and toward camera, in (X, -Z, Y). Each vector has norm 25.
# Half a high-resolution pixel per unit of projection, four samples per
# output dimension. The archived pair therefore has 3.125 px / block.
VIEWS = {
    "oblique": ((20, 15, 0), (9, -12, -20), (12, -16, 15)),
    "elevation": ((25, 0, 0), (0, 0, -25), (0, -25, 0)),
    "plan": ((25, 0, 0), (0, -25, 0), (0, 0, 25)),
}
BACKGROUND = (15, 22, 30)
SSAA = 4
PITCH = 25
COLORS = {k: v[0] for k, v in SWATCHES.items()}
COLORS["light_blue"] = "52acc8"
COLORS.update(azure_glass="5696b9", azure_edge="a0dfee", compost="756341", humus="52432e")
MATERIALS = list(COLORS)
SHADE_BITS = 6
TAG_BITS = 12
ZERO = 1 << 18


def model(state):
    """Use the study meshes plus the active rail, lever and byte-marker cells."""
    name = state.split("[", 1)[0]
    p = Part()
    if name == "light_blue_concrete":
        p.box((0, 0, 0), (0.997,) * 3, "light_blue", 0.023)
    elif name == "light_blue_stained_glass":
        p.box((0, 0, 0), (0.994,) * 3, "azure_glass", 0.034, "azure_edge")
    elif name == "redstone_block":
        p.box((0, 0, 0), (0.996,) * 3, "ruby", 0.024, "lineOn")
    elif name == "redstone_lamp":
        lit = "lit=true" in state
        p.box((0, 0, 0), (0.987,) * 3, "hot" if lit else "lamp", 0.032, "inset")
        for axis in range(3):
            for side in (-1, 1):
                pos, size = [0, 0, 0], [0.70, 0.70, 0.70]
                pos[axis], size[axis] = side * 0.494, 0.009
                p.box(tuple(pos), tuple(size), "hot" if lit else "inset")
    elif name == "composter":
        # The height of the inset is the observed stored level, never a
        # firmware annotation. Keep the rim and open top even at level 0.
        level = int(state.partition("level=")[2].partition("]")[0].partition(",")[0] or "0")
        p.box((0, 0, -0.432), (0.99, 0.99, 0.126), "shaft")
        for side in (-1, 1):
            p.box((0.435 * side, 0, 0), (0.125, 0.99, 0.99), "shaft", 0.014, "shaftLight")
            p.box((0, 0.435 * side, 0), (0.74, 0.125, 0.99), "shaft", 0.014, "shaftLight")
        if level:
            height = 0.79 * level / 8
            p.box((0, 0, -0.374 + height / 2), (0.736, 0.736, height),
                  "humus" if level < 8 else "compost")
    elif name == "powered_rail":
        for i in (-1, 1):
            p.box((0, i * 0.3, -0.478), (0.92, 0.13, 0.043), "shaft")
            p.box((i * 0.32, 0, -0.436), (0.125, 0.999, 0.066), "yellow")
        lit = "powered=true" in state
        p.box((0, 0, -0.43), (0.125, 0.999, 0.063), "ember" if lit else "garnet")
        if "shape=east_west" in state:
            p.rotate_z(np.pi / 2)
    elif name == "lever":
        p.box((0, 0, -0.41), (0.53, 0.65, 0.18), "steel")
        p.box((0, 0, -0.12), (0.12, 0.12, 0.47), "shaft")
        if "face=wall" in state:
            p.v = [(x, z, -y) for x, y, z in p.v]
            for i, side in enumerate(("north", "west", "south", "east")):
                if "facing=" + side in state:
                    p.rotate_z(i * np.pi / 2)
    else:
        p = shape(state)
    return p


def _colors():
    result = np.zeros((1 << TAG_BITS, 3), dtype=np.uint8)
    for i, key in enumerate(MATERIALS):
        rgb = np.array(list(bytes.fromhex(COLORS[key])))
        result[i * 64 : (i + 1) * 64] = np.minimum(255, np.arange(64)[:, None] / 42 * rgb).round()
    return result


@lru_cache(maxsize=2048)
def _surfaces(state, view):
    """Rasterize individual polygon faces with per-sample hidden-surface removal."""
    p = model(state)
    mat = np.asarray(VIEWS[view], dtype=np.float64)
    transformed = np.asarray(p.v) @ mat.T
    faces, ids = [], []
    for face, key in zip(p.f, p.m, strict=True):
        for i in range(1, len(face) - 1):
            faces.append((face[0], face[i], face[i + 1]))
            ids.append(MATERIALS.index(key))
    triangles = transformed[np.asarray(faces)]
    a = triangles[:, 0]
    b, c = triangles[:, 1] - a, triangles[:, 2] - a
    normal = np.cross(b, c)
    good = np.abs(normal[:, 2]) > 1e-8
    a, b, c, normal = (v[good] for v in (a, b, c, normal))
    ids = np.asarray(ids)[good]
    norm = normal / np.linalg.norm(normal, axis=1)[:, None]
    norm *= np.sign(norm[:, 2, None])
    exposure = np.clip(0.61 + 0.58 * (norm @ [-0.42, -0.68, 0.6]), 0.48, 1.4)
    shade = np.rint(42 * exposure).astype(np.int32)
    tag = (ids << SHADE_BITS) + shade
    r = int(np.ceil(np.max(np.abs(transformed[:, :2])))) + 1
    v, u = np.mgrid[-r : r + 1, -r : r + 1].reshape(2, -1)
    depth = np.full(u.size, -np.inf)
    index = np.zeros(u.size, dtype=np.int32)
    # Barycentric interpolation preserves local depth even where a wall torch
    # or an elevated repeater post visibly overlaps a neighbouring voxel.
    for i in range(len(a)):
        tx, ty = u - a[i, 0], v - a[i, 1]
        beta = (c[i, 1] * tx - c[i, 0] * ty) / normal[i, 2]
        gamma = (b[i, 0] * ty - b[i, 1] * tx) / normal[i, 2]
        z = a[i, 2] + beta * b[i, 2] + gamma * c[i, 2]
        hit = (beta >= -1e-9) & (gamma >= -1e-9) & (beta + gamma <= 1 + 1e-9) & (z > depth)
        index[hit] = tag[i]
        depth[hit] = z[hit]
    result = {}
    for phase in range(4):
        # Pixel centres are (2i+1,2j+1) in the higher resolution coordinates.
        mask = np.isfinite(depth) & ((u & 1) == 1 - (phase & 1)) & ((v & 1) == 1 - (phase >> 1))
        dx = (u[mask] + (phase & 1) - 1) // 2
        dy = (v[mask] + (phase >> 1) - 1) // 2
        key = (np.rint(depth[mask] * 16).astype(np.int32) << TAG_BITS) + index[mask]
        result[phase] = dx.astype(np.int32), dy.astype(np.int32), key
    return result


def frame(board_sizes, view):
    mat = np.abs(np.asarray(VIEWS[view][:2]))
    extent = np.max([mat @ np.asarray([x, z, y]) for x, y, z in board_sizes], axis=0)
    return tuple(int((length + 255) // (SSAA * 2 * 16) + 3) * 16 for length in extent)


def project(blocks, box, view, dimensions):
    """One complete 3D view. The only transformation per board is recentering."""
    width, height = (k * SSAA for k in dimensions)
    check(width * height < 2**31 and width * height <= 100_000_000, "render extent too large")
    mid = [(a + b) // 2 for a, b in zip(box["low"], box["high"], strict=True)]
    by_state = defaultdict(list)
    for (x, y, z), state in blocks.items():
        by_state[state].append((x - mid[0], mid[2] - z, y - mid[1]))
    camera = np.array(VIEWS[view], dtype=np.int32)
    canvas = np.zeros(width * height, dtype=np.int32)
    for state, coords in by_state.items():
        poses = np.asarray(coords, dtype=np.int32) @ camera.T
        phase = (poses[:, 0] & 1) + 2 * (poses[:, 1] & 1)
        x, y = poses[:, 0] // 2 + width // 2, poses[:, 1] // 2 + height // 2
        z = poses[:, 2] * 16 + ZERO
        check(min(x.min(), y.min(), width - x.max(), height - y.max()) >= 16, "cropped geometry")
        check(z.min() > 512 and z.max() < (2**19 - 512), "depth out of range")
        for f, (dx, dy, key) in _surfaces(state, view).items():
            select = phase == f
            if not np.any(select):
                continue
            check(len(key) > 0, "empty projected component " + state)
            target = x[select] + width * y[select]
            front = z[select] << TAG_BITS
            offset = dx + width * dy
            for i in range(0, len(target), 2048):
                addr = target[i : i + 2048, None] + offset
                value = front[i : i + 2048, None] + key
                np.maximum.at(canvas, addr, value)
    canvas = canvas.reshape(height, width)
    hsv = _colors()
    image = np.empty((height // SSAA, width // SSAA, 3), dtype=np.uint8)
    # A fixed, monotone depth cue. Empty samples always show the same background.
    for j in range(0, height, 128):
        raw = canvas[j : j + 128]
        colors = hsv[raw & ((1 << TAG_BITS) - 1)]
        gain = np.clip(0.91 + ((raw >> TAG_BITS) - ZERO).astype(np.float32) / 560000, 0.72, 1.10)
        lit = np.minimum(255, colors * gain[:, :, None])
        lit[raw == 0] = BACKGROUND
        image[j // SSAA : (j + len(raw)) // SSAA] = (
            lit.reshape(-1, SSAA, width // SSAA, SSAA, 3).mean(axis=(1, 3)).round()
        )
    return image


def png(image):
    """Encode lossless RGB scanlines with no external image processor."""

    def chunk(name, payload):
        return (
            struct.pack(">I", len(payload))
            + name
            + payload
            + struct.pack(">I", zlib.crc32(name + payload))
        )

    h, w, channels = image.shape
    check(channels == 3 and image.dtype == np.uint8, "RGB8 required")
    header = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    lines = b"".join(b"\x00" + line.tobytes() for line in image)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(lines, 7))
        + chunk(b"IEND", b"")
    )


def render(before, after, out, views):
    sources = [before, after]
    seals = [read(p / "closure.json") for p in sources]
    sizes = [
        [b - a + 1 for a, b in zip(s["die"]["low"], s["die"]["high"], strict=True)] for s in seals
    ]
    sizes_by_view = {v: frame(sizes, v) for v in views}
    images = defaultdict(list)
    report = dict(
        format="minechip/die-pair-1", scale=PITCH / (SSAA * 2), samples=SSAA**2, boards=[], views={}
    )
    for path, seal, size in zip(sources, seals, sizes, strict=True):
        blocks = load_world(path, seal)
        check(len(blocks) == seal["blocks"], "render differs from archived block count")
        report["boards"].append(
            dict(snapshot_sha256=seal["snapshot_sha256"], size=size, blocks=len(blocks))
        )
        for view in views:
            result = project(blocks, seal["die"], view, sizes_by_view[view])
            print(path, view, len(blocks), result.shape, flush=True)
            images[view].append(result)
        del blocks
    out.mkdir(exist_ok=True, parents=True)
    for view, parts in images.items():
        spacer = np.full((len(parts[0]), 16, 3), BACKGROUND, dtype=np.uint8)
        spacer[:, 7:9] = (43, 57, 69)
        pair = np.concatenate((parts[0], spacer, parts[1]), axis=1)
        data = png(pair)
        dest = out / ("die-" + view + ".png")
        dest.write_bytes(data)
        check(digest(dest) == hashlib.sha256(data).hexdigest(), "failed to save complete render")
        report["views"][view] = dict(
            camera=VIEWS[view], resolution=list(pair.shape[:2][::-1]), sha256=digest(dest)
        )
    (out / "die-pair.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("before", type=Path)
    p.add_argument("after", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--views", nargs="+", choices=VIEWS, default=list(VIEWS))
    args = p.parse_args(argv)
    if len(set(args.views)) != len(args.views):
        p.error("repeat view")
    render(args.before, args.after, args.out, args.views)


if __name__ == "__main__":
    main()
