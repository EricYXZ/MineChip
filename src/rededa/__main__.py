"""Backward-compatible entry point for earlier RedstoneEDA command lines."""

from minechip.cli import main

from .legacy import compile_design as compile_design

if __name__ == "__main__":
    raise SystemExit(main())
