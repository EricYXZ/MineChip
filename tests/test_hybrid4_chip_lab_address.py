"""Large geometry controls and immutable package-to-die qualification bindings."""

from collections import Counter
from itertools import product
from random import Random

import pytest

from minechip import flash
from tools.hybrid4 import (
    chip_address as trials,
    chip_lab as lab,
    chip_transitions as wave,
    lab_io as io,
)
from tools.weave3_micro.meter import digest


def _ports():
    return dict(
        address_z=[3 + 6 * i for i in range(6)],
        data_z=[37 + 2 * i for i in range(32)],
        address_probes=[[3, 70, 3 + 6 * i] for i in range(6)],
    )


def test_large_matrix_euler_edges_are_independent_of_signal_spellings():
    points = wave._walk(64)
    assert len(points) == 4097 and points[0] == points[-1] == 0
    assert Counter(zip(points, points[1:])) == Counter(product(range(64), repeat=2))
    assert wave._phases(_ports(), [2] * 6) == [2, 5, 8, 11, 14, 17]


@pytest.mark.parametrize("image", trials.IMAGES)
@pytest.mark.parametrize("profile", [None, "balanced22"])
def test_real_six_address_input_32bit_voltage_cone_in_both_event_orders(image, profile):
    from examples.picorv32 import firmware

    rng = Random(trials.SEED)
    words = {
        "boot": firmware.boot().words,
        "random": tuple(rng.getrandbits(32) for _ in range(64)),
        "replacement": flash.load_image(firmware.HERE / "ram.S", target="raw")[0].words,
    }[image]
    tile = wave._tile(_ports(), words, balanced=True, profile=profile)
    assert tile["program_rom"]["hex"]["receiver"] == (profile or "balanced")
    section = wave._extract(tile)
    delay = wave._phases(tile["program_rom"], section[3])
    assert len(section[0]) == 6 and len(section[1]) == 32
    assert delay == [0, 3, 6, 9, 12, 15]
    walk = [0, 63, 0, 3, 60, 42, 21, 5, 0, 34, 32, 15, 16, 31, 32, 55, 8, 8, 39, 63, 1, 0]
    a, b = (
        trials._batch(section, walk, words, delay, 1, len(walk) - 1, reverse)
        for reverse in (False, True)
    )
    assert a == b and a["extra_edges"] == a["bad_pairs"] == 0
    assert a["source_address"] == walk[1] and a["final_address"] == walk[-1]
    assert a["clean_output_edges"] == sum(
        (words[x] ^ words[y]).bit_count() for x, y in zip(walk[1:], walk[2:])
    )


def test_immutable_profile_discrimination():
    assert trials._profile({"format": trials.FORMAT}, None) is None
    modern = {"format": trials.PROFILE_FORMAT, "profile": "balanced22"}
    assert trials._profile(modern, None) == "balanced22"
    for forged in (
        {"format": trials.PROFILE_FORMAT},
        dict(modern, profile="compact"),
        dict(modern, format=trials.FORMAT),
    ):
        with pytest.raises(ValueError, match="profile"):
            trials._profile(forged, None)
    with pytest.raises(ValueError, match="profile"):
        trials._profile({"format": trials.FORMAT}, "balanced22")


def _package(folder):
    board = folder / "A"
    package = folder / "B"
    for root in (board, package / "bare"):
        root.mkdir(parents=True)
        for key in ("layout.json", "route.json", "physical.json", "program-rom.json"):
            io.freeze(root / key, dict(kind=key), False)
        sign = dict(
            physical_graph_sha256="a" * 64,
            bindings={p.name: digest(p) for p in sorted(root.iterdir())},
        )
        io.freeze(root / "signoff.json", sign, False)
    parent = dict(
        parent_signoff_sha256=digest(board / "signoff.json"),
        parent_layout_sha256=digest(board / "layout.json"),
        parent_route_sha256=digest(board / "route.json"),
        parent_graph_sha256="a" * 64,
    )
    io.freeze(package / "signoff.json", dict(io_package=parent), False)
    return board, package


@pytest.mark.parametrize(
    "name", ["route.json", "physical.json", "layout.json", "program-rom.json", "signoff.json"]
)
def test_crossover_cannot_use_another_package_parent(tmp_path, name):
    a, b = _package(tmp_path)
    assert lab._parent_receipt(a, b)["parent_layout_sha256"] == digest(a / "layout.json")
    (b / "bare" / name).write_text("{}")
    with pytest.raises(ValueError, match="package and measured bare"):
        lab._parent_receipt(a, b)


def test_paired_workload_compares_full_free_instruction_width():
    certificate = dict(
        top="unit",
        rtl_sha256="a" * 64,
        checked_bits=1803,
        state_bits=1779,
        output_bits=24,
        free_instruction_bits=32,
        socket_bits=1809,
        image_sha256="b" * 64,
    )
    spec = dict(
        inputs="0" * 9,
        expected=[{"q": "0" * 1779, "out": "0" * 24}],
        registers=[{"name": str(i)} for i in range(1779)],
    )
    lab._pair(certificate, certificate, spec, spec)
    with pytest.raises(ValueError, match="physical workload"):
        lab._pair(certificate, dict(certificate, free_instruction_bits=31), spec, spec)
