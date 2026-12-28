"""Pin the exact LiteX payload and check a minimal, explicit two-state variant."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE / "upstream"
ORIGINAL = UPSTREAM / "VexRiscv_Min.v"
VARIANT = HERE / "VexRiscv_redstone.v"
BOARD = HERE / "vex_well8.sv"
TOP = "vex_well8"
DEFINES = ("SYNTHESIS",)
REVISION = "642ecfed1c84460555d6d803d660cc60cfc1ecb6"
SOURCE_SHA256 = "758874a989724fe2b92a5413b43265c9a5129638fee9d7358fcd6724992b598f"
VARIANT_SHA256 = "76dbe0569aa3b1745a2eb25356714a33bab9351f0aac7779b4e1a868d3c5ece0"
BOARD_SHA256 = "4768eb6d065365c41f08489309bb753a2d5e706bc1ef8a99dae432966caa0795"
LICENSES = {
    "LICENSE.VexRiscv": "230178ba3f6cb6cf94ec301a9208fa6870e62c1ed83f20543f059622c3619760",
    "LICENSE.LiteX": "8f25018489d6fe0dec34a352314c38dc146247b7de65735790f4398a92afa84b",
}
X_LINES = {2080: 32, 2306: 4, 2896: 2, 2907: 30, 2990: 4, 3240: 32}


def checked(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"unexpected bytes in {path.name}")
    return raw


def prepare():
    """Return the only approved variant as bytes. Never patch a file in place."""
    for name, digest in LICENSES.items():
        checked(UPSTREAM / name, digest)
    lines = checked(ORIGINAL, SOURCE_SHA256).decode("ascii").splitlines(keepends=True)

    def change(index, old, new):
        if lines[index - 1].count(old) != 1:
            raise ValueError(f"unexpected input to VexRiscv adaptation at line {index}")
        lines[index - 1] = lines[index - 1].replace(old, new)

    # The upstream min build has no RVC extension. This wire has no driver.
    tag = "IBusSimplePlugin_rspJoin_fetchRsp_isRvc"
    change(541, tag + ";", tag + " = 1'b0;")
    # Remove an FPGA RAM hint. The 32x32 2R1W memory and ports remain.
    change(977, '(* no_rw_check , ram_style = "block" *)', "")
    # Choose zero for six explicit don't-care assignments, only at these sites.
    for index, width in X_LINES.items():
        change(index, f"{width}'b" + "x" * width, f"{width}'b" + "0" * width)
    result = "".join(lines).encode("ascii")
    if hashlib.sha256(result).hexdigest() != VARIANT_SHA256:
        raise ValueError("unexpected VexRiscv variant hash")
    return result


def sources() -> list[Path]:
    """Read-only synthesis inputs, in order. The caller defines SYNTHESIS."""
    if prepare() != VARIANT.read_bytes():
        raise ValueError("checked-in VexRiscv variant differs from the reproducible preparation")
    checked(BOARD, BOARD_SHA256)
    return [VARIANT, BOARD]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="reproduce the core in a new file")
    args = parser.parse_args()
    if args.out:
        payload = prepare()
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("xb") as stream:
            stream.write(payload)
    else:
        sources()
    print(TOP, "verified |", VARIANT_SHA256)
