"""Check every frozen source independently of the mappers, PDK and formal decoder."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _priority(req):
    if not req:
        return 0
    return 1 | (next(i for i in range(6) if (req >> i) & 1) << 1)


def _syndrome(bits):
    word = 0
    for i in range(7):
        if (bits >> i) & 1:
            word ^= i + 1
    return word | ((bits.bit_count() % 2) << 3)


def _minmax(a, b):
    lo, hi = sorted(v if v < 4 else v - 8 for v in (a, b))
    return (lo & 7) | ((hi & 7) << 3)


def _grant(req, first):
    for pos in range(first, first + 4):
        candidate = 1 << (pos % 4)
        if req & candidate:
            return candidate
    return 0


# Input and output fields are listed in order from least significant to most.
MODEL = {
    "uadd_sat3": ({"a": 3, "b": 3}, {"value": 3}, lambda a, b: min(a + b, 7)),
    "endian16": (
        {"word_in": 16, "swap": 1},
        {"word_out": 16},
        lambda word, swap: ((word & 255) << 8 | word >> 8) if swap else word,
    ),
    "priority6": ({"req": 6}, {"valid": 1, "index": 3}, _priority),
    "syndrome7": ({"bits": 7}, {"syndrome": 3, "odd": 1}, _syndrome),
    "minmax3": ({"a": 3, "b": 3}, {"lo": 3, "hi": 3}, _minmax),
    "mul3": ({"a": 3, "b": 3}, {"product": 6}, lambda a, b: a * b),
    "rr4": ({"req": 4, "first": 2}, {"grant": 4}, _grant),
    "align4": (
        {"nibble": 4, "offset": 2},
        {"packed_bits": 7},
        lambda nibble, offset: nibble << offset,
    ),
    "popcount8": ({"mask": 8}, {"count": 4}, int.bit_count),
}


def _ports(bus, fields):
    start = 0
    for name, width in fields.items():
        yield f".{name}({bus}[{start} +: {width}])"
        start += width


def _bench(top, inputs, outputs):
    width = sum(inputs.values())
    ports = ", ".join([*_ports("stim", inputs), *_ports("q", outputs)])
    return f"""module bench;
reg [{width - 1}:0] stim;
wire [{sum(outputs.values()) - 1}:0] q;
{top} dut({ports});
integer i;
initial for (i = 0; i < {1 << width}; i = i + 1) begin
    stim = i;
    #1;
    $display("%h", q);
end
endmodule
"""


def _words(vector, inputs):
    for width in inputs.values():
        yield vector & ((1 << width) - 1)
        vector >>= width


def measure():
    plan = json.loads((HERE / "frozen.json").read_bytes())
    if list(MODEL) != plan["ordered_cases"]:
        raise ValueError("case list mismatch")
    compiler, runtime = shutil.which("iverilog"), shutil.which("vvp")
    if not compiler or not runtime:
        raise ValueError("requires Icarus Verilog and vvp")
    result = {}
    with tempfile.TemporaryDirectory(prefix="holdout-model-") as temp:
        work = Path(temp)
        for top, (inputs, outputs, reference) in MODEL.items():
            source = (HERE / "rtl" / (top + ".sv")).read_bytes()
            if hashlib.sha256(source).hexdigest() != plan["source_sha256"][top]:
                raise ValueError(f"changed source {top}")
            (work / "rtl.sv").write_bytes(source)
            (work / "tb.sv").write_text(_bench(top, inputs, outputs), encoding="ascii")
            subprocess.run(
                [compiler, "-g2012", "-s", "bench", "-o", "sim", "rtl.sv", "tb.sv"],
                cwd=work,
                check=True,
                timeout=30,
            )
            rows = subprocess.run(
                [runtime, "sim"], cwd=work, check=True, timeout=30, capture_output=True
            ).stdout.splitlines()
            if len(rows) != 1 << sum(inputs.values()):
                raise ValueError(f"incomplete simulation {top}")
            digest = hashlib.sha256()
            for i, line in enumerate(rows):
                expected = reference(*_words(i, inputs))
                actual = int(line, 16)
                if actual != expected:
                    raise ValueError(
                        f"{top} input {i} expected {expected} got {actual}"
                    )
                digest.update(
                    actual.to_bytes((sum(outputs.values()) + 7) // 8, "little")
                )
            result[top] = {"vectors": len(rows), "output_sha256": digest.hexdigest()}
    return {"cases": result, "vectors": sum(v["vectors"] for v in result.values())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", type=Path, help="create a new reference file")
    opt = parser.parse_args(argv)
    data = measure()
    if opt.save:
        with opt.save.open("x", encoding="utf8", newline="\n") as fp:
            fp.write(json.dumps(data, indent=2) + "\n")
    elif data != json.loads((HERE / "oracle.json").read_bytes()):
        raise ValueError("reference outputs changed")
    print(
        "Icarus vs integer specification PASS",
        len(data["cases"]),
        "cases,",
        data["vectors"],
        "vectors",
    )


if __name__ == "__main__":
    main()
