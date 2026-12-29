"""Derive the two interconnect controls from one exact pair of channel grids."""

from __future__ import annotations

import argparse
from pathlib import Path

from rededa import checkpoint
from rededa.export import dump

from .compare_compact import placement_digest, require


def pair(route, out):
    raw = checkpoint.settings(route)
    require(raw["schedule"] == "clustered" and raw.get("distributed_io")
            and raw.get("ticket_objective"), "expected a routed bare die")
    frozen = placement_digest(raw)
    out.mkdir(parents=True, exist_ok=False)
    for name, fast in (("dc", False), ("fast", True)):
        variant = dict(raw, fast_trunk=fast, return_path="critical" if fast else "column")
        variant.pop("wall_budget", None)
        path = out / (name + ".json")
        dump(path, variant)
        require(placement_digest(checkpoint.settings(path)) == frozen, "die placements differ")
    return frozen


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    print("Same placement SHA-256", pair(**vars(parser.parse_args())))
