"""Physical state ordering and simulation inputs for the two Micro8 tops."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Board:
    top: str
    banks: tuple[str, ...]
    bench: Path
    models: tuple[Path, ...]

    @property
    def source(self):
        return HERE / f"{self.top}.sv"

    @property
    def state(self):
        return [
            *(
                f"{bank}.mem[{r}][{b}]"
                for bank in (*self.banks, "dmem")
                for r in range(8)
                for b in range(8)
            ),
            *(f"pc[{b}]" for b in range(4)),
            *(f"led[{b}]" for b in range(8)),
        ]

    def model_bytes(self):
        return b"\n".join(f.read_bytes() for f in self.models)


BOARDS = {
    "micro8": Board(
        "micro8", ("rf_a", "rf_b"), HERE / "bench.sv", (HERE / "models.sv",)
    ),
    "micro8s": Board(
        "micro8s",
        ("rf",),
        HERE / "bench_s.sv",
        (HERE / "models.sv", HERE / "models_2r1w.sv"),
    ),
}


def board(top):
    if top not in BOARDS:
        raise ValueError(f"unknown Micro8 target {top!r}")
    return BOARDS[top]
