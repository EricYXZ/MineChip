"""Pinned four-state Icarus observations from the unchanged upstream source."""

from __future__ import annotations

from .prepare import HERE, checked

BENCH = HERE / "bench_original.sv"
BENCH_SHA256 = "e2ca40bedb5a5039420dd701076c62c1d1f70e9012654da246cef77f2c40848e"
RECORDING = HERE / "evidence" / "icarus.txt"
RECORDING_SHA256 = "f05be54855e29ab9694ab39d66037836abadd840ff52cbf16deee356b076928b"
CASES = (
    (None, 0),
    ((0xFC, 0xF3), 0),
    ((0xE1, 0xF8), 1),
    ((0xFF, 0xFF), 3),
    ((0, 0), 0),
)


def recordings():
    checked(BENCH, BENCH_SHA256)
    text = checked(RECORDING, RECORDING_SHA256).decode("ascii")
    runs = text.split("BEGIN ")
    if runs[0] or len(runs) != len(CASES) + 1:
        raise ValueError("invalid upstream recording")
    result = []
    for index, trial in enumerate(runs[1:]):
        number, log = trial.split("\n", 1)
        if number != str(index) or log.count("DONE ") != 1:
            raise ValueError("malformed upstream trial")
        result.append(log)
    return result


def compare(observed, expected):
    if observed == expected:
        return
    for index, (a, b) in enumerate(zip(observed.splitlines(), expected.splitlines())):
        if a != b:
            raise ValueError(f"upstream mismatch at record {index}: {a!r} != {b!r}")
    raise ValueError("upstream mismatch in trace length or delimiters")


def compare_recorded(log, patches, steer):
    """Check any known stimulus up to the requested final write, including partial runs."""
    key = (None if patches is None else tuple(patches), steer)
    if key not in CASES:
        return None
    index = CASES.index(key)
    expected = recordings()[index]
    completed = int(log.rsplit("DONE ", 1)[1])
    available = int(expected.rsplit("DONE ", 1)[1])
    if completed > available:
        return None
    if completed < available:
        lines = expected.splitlines(keepends=True)
        end = next(i for i, line in enumerate(lines) if line.startswith(f"EDGE {completed - 1} "))
        expected = "".join(lines[: end + 1]) + f"DONE {completed}\n"
    compare(log, expected)
    return dict(case=index, edges=completed, sha256=RECORDING_SHA256, status="PASS")
