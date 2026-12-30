"""The physical boundary of a paired bench, independent of the Java runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import prod

Point = tuple[int, int, int]


@dataclass
class Fixture:
    blocks: dict[Point, str]
    inputs: list[Point]
    outputs: list[Point]
    vectors: list[tuple[str, str]]
    period_gt: int
    details: dict
    group: int = 1
    watches: list[Point] = field(default_factory=list)
    late: list[Point] = field(default_factory=list)

    @property
    def bounds(self):
        axes = list(zip(*self.blocks, strict=True))
        return tuple(map(min, axes)), tuple(map(max, axes))

    @property
    def geometry(self):
        low, high = self.bounds
        size = [b - a + 1 for a, b in zip(low, high, strict=True)]
        return dict(blocks=len(self.blocks), size=size, volume=prod(size),
                    chunks=len({(x // 16, z // 16) for x, _, z in self.blocks}))

    def check(self, cycles):
        if not self.blocks or self.group < 1 or len(self.vectors) != self.group * cycles:
            raise ValueError("empty board or truncated cycle group")
        if self.period_gt < 16 or "delay_rt" not in self.details:
            raise ValueError("missing settling or propagation bound")
        if self.bounds[0][1] < -64 or self.bounds[1][1] > 319:
            raise ValueError("fixture outside the build height")
        if any(not raw or raw.startswith("minecraft:") or any(c.isspace() for c in raw)
               or "{" in raw for raw in self.blocks.values()):
            raise ValueError("expected simple Minecraft block states")
        for pins, block in ((self.inputs, "lever"), (self.outputs, "redstone_lamp")):
            if not pins or len(set(pins)) != len(pins) or any(
                self.blocks.get(q, "").split("[")[0] != block for q in pins
            ):
                raise ValueError(f"missing or aliased {block} contact")
        if not set(self.late) <= self.blocks.keys() or not set(self.watches) <= self.blocks.keys():
            raise ValueError("unbound startup or observation point")
        for drive, expected in self.vectors:
            if (len(drive) != len(self.inputs) or len(expected) != len(self.outputs)
                    or set(drive + expected) - set("01")):
                raise ValueError("invalid digital test vector")
        return self


def check_pair(pair, cycles):
    a, b = pair
    for board in pair:
        board.check(cycles)
    if a.vectors != b.vectors or a.group != b.group:
        raise ValueError("the two physical boards must receive identical logical workloads")
    return pair
