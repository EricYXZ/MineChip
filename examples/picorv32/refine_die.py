"""Export the default compiler result for the bundled RTL inputs."""

from __future__ import annotations

import argparse
from pathlib import Path

from rededa.synth.near_flow import export_route
from . import firmware


def run(out, *, report=None):
    return export_route(firmware.sources(), out, report=report)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    result = run(**vars(args))
    print(f"{result['blocks']} blocks | {args.out}")


if __name__ == "__main__":
    main()
