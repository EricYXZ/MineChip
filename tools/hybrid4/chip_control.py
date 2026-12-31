"""Build an unfused diagnostic control at the mixed board's actual grid exits.

The implementation below is confined to this comparison process. The normal
public compiler chooses its own allocation. No inserted load, extra wire or
retiming constraint is permitted on the digital board.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from rededa.pnr import program_bus, program_rom
from rededa.synth import hybrid_domains, weave
from tools.weave3_micro.meter import require
from . import lab_io as io


def build(entry, out):
    """Apply the same shaft clearance rule but emit the shorter binary matrix."""
    genuine = hybrid_domains.partition
    column = program_bus._direct_column

    def binary(g):
        plan = genuine(g)
        require(plan["mode"] == "mixed", "no complete voltage domain to ablate")
        plan["mode"] = "binary"
        plan["comparison"] = "unfused, matched receiver column"
        return plan

    def shared(pack, nx):
        p = pack.plan.c.program
        require(not p.get("hex") and p.get("direct"), "control already contains strength logic")
        # Only the allocator sees the shared reservation. The emitter, LVS,
        # formal, STA, and real clock forest use the actual shorter socket.
        with patch.dict(p, {"hex": True}):
            return column(pack, nx)

    with ExitStack() as stack:
        stack.enter_context(patch.object(hybrid_domains, "partition", binary))
        stack.enter_context(patch.object(program_bus, "_direct_column", shared))
        weave.build(Path(entry), out=Path(out), offline=True, install=False)
    pins = io.read(Path(out) / "program-rom.json")
    require("hex" not in pins and pins["size"][0] == program_rom.Shape.pins(pins).span + 1,
            "control retained the analog conversion shelf")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    build(args.entry, args.out)


if __name__ == "__main__":
    main()
