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
        if mode in ("studio", "desktop"):
            from .desktop import launch

            return launch(args[1:])
        if mode == "link":
            from .link import main as link

            return link(args[1:])
        if mode == "events" or "--clock-domains" in args:
            from .eventboard import main as events

            return events(args[1:] if mode == "events" else [a for a in args if a != "--clock-domains"])
        mapper_hex = next(
            (i for i, arg in enumerate(args) if arg == "--mapper=hex" or args[i:i+2] == ["--mapper", "hex"]),
            None,
        )
        if mode == "hex" or mapper_hex is not None:
            from .hexboard import main as hexboard

            if mapper_hex is not None:
                del args[mapper_hex:mapper_hex + (2 if args[mapper_hex] == "--mapper" else 1)]
            return hexboard(args[1:] if mode == "hex" else args)
        if mode == "export":
            from rededa.delivery import main as export

            return export(args[1:])
        if mode == "compare":
            from .compare import main as compare

            return compare(args[1:])
        if mode in ("simulate","sim"):
            from .circuit_sim import main as simulate

            return simulate(args[1:])
        if mode == "flash":
            from .flash import main as flash

            return flash(args[1:])
        if mode == "snake":
            from .snake_play import main as snake

            return snake(args[1:])
        if mode == "play":
            from .play import main as play

            return play(args[1:])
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
        from .diagnostics import explain

        print(explain(exc, args), file=sys.stderr)
        return 1
