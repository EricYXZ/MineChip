"""MineChip public CLI, with lightweight startup for setup and diagnostics."""

from __future__ import annotations

import subprocess
import sys

from . import __version__


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args in (["--version"], ["-V"]):
            print(f"MineChip {__version__}")
            return 0
        mode = args[0] if args else ""
        if mode in ("doctor", "prepare"):
            from rededa.runtime import main as runtime

            return runtime(args)
        if mode == "verify":
            from .verify import main as verify

            return verify(args[1:])
        if mode == "pdk":
            from .technology import main as technology

            return technology(args[1:])
        if mode == "studio":
            from rededa.studio import main as studio

            return studio(args[1:])
        if mode == "photo":
            from rededa.photo import main as photo

            return photo(args[1:])
        if (
            "--legacy" in args
            or "--panel" in args
            or any(a.startswith("--panel=") for a in args)
            or "--engine=yosys" in args
            or any(a == "--engine" and b == "yosys" for a, b in zip(args, args[1:]))
        ):
            from rededa.legacy import main as legacy

            return legacy([a for a in args if a != "--legacy"])
        from rededa.weave import main as compile_rtl

        return compile_rtl(args)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"MineChip: {exc}", file=sys.stderr)
        return 1
