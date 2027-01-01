"""Target encodings are separate from the Java runtime used to qualify a world."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    java: str
    data_version: int
    pack_format: int
    copper_bulbs: bool
    strict: bool = False
    plural: bool = False

    @property
    def palette(self):
        return ("id", "properties") if self.data_version >= 5136 else ("Name", "Properties")

    @property
    def structures(self):
        return "structures" if self.plural else "structure"

    @property
    def functions(self):
        return "functions" if self.plural else "function"

    @property
    def schematic_version(self):
        # Single-region, no pending ticks or free entities. Older builds read v6.
        return 7 if self.strict else 6

    def metadata(self, top):
        pack = {"description": f"MineChip · {top} · Java {self.java}"}
        if self.pack_format >= 82:
            pack.update(min_format=[self.pack_format, 0], max_format=[self.pack_format, 0])
        else:
            pack.update(pack_format=self.pack_format)
        return {"pack": pack}

    def check(self, state):
        name = state.partition("[")[0].removeprefix("minecraft:")
        if not self.copper_bulbs and name.endswith("copper_bulb"):
            raise ValueError(
                f"Java {self.java} has no {name}. Use --target-version 1.21.1 or later "
                "or recompile a bulb-free circuit with --io pads."
            )
        if self.data_version < 4189 and name.startswith(("pale_oak_", "resin_")):
            raise ValueError(f"Java {self.java} has no {name}. Choose a newer --target-version.")

    def describe(self):
        return dict(
            java=self.java,
            data_version=self.data_version,
            pack_format=self.pack_format,
            copper_bulbs=self.copper_bulbs,
            strict_placement=self.strict,
            palette=list(self.palette),
            litematic_version=self.schematic_version,
        )


PROFILES = {
    p.java: p
    for p in (
        Target("26.4.1", 5141, 129, True, strict=True),
        Target("26.4", 5136, 129, True, strict=True),
        Target("1.21.4", 4189, 61, True),
        Target("1.21.1", 3955, 48, True),
        Target("1.20.4", 3700, 26, False, plural=True),
    )
}
BY_VERSION = {p.data_version: p for p in PROFILES.values()}
DEFAULT = PROFILES["26.4"]


def target(java):
    if not isinstance(java, str) or java not in PROFILES:
        raise ValueError(f"Unsupported Java target {java!r}. Choose {', '.join(PROFILES)}.")
    return PROFILES[java]


def add_target_option(parser, *, default=DEFAULT.java):
    parser.add_argument(
        "--target-version",
        "--target",
        choices=tuple(PROFILES),
        default=default,
        help="Java interchange target. World qualification always uses 26.4.",
    )
