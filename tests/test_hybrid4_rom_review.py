"""Exercise the program service guide with multi-level and binary tail cells."""

from copy import deepcopy
import csv
from hashlib import sha256
from io import StringIO
import json

import pytest

from tools.hybrid4 import rom_review as guide


def _case(*, dx=0):
    pins = dict(address_z=[0], address_q=["counter"], data_z=[1, 2, 3, 4, 5], x=10+dx, y=60,
                hex=dict(format="minechip/hex-program-1", channels=[
                    dict(bits=[0, 1, 2, 3], rows=[dict(hi=[5+dx, 60, i], lo=[6+dx, 60, i])
                                                 for i in range(2)])]))
    before, after = b"00\n05\n", b"08\n15\n"
    edits = [
        dict(row=0, bit=0, role="hi", position=[5+dx, 60, 0],
             before="redstone_block", after="composter[level=8]"),
        dict(row=0, bit=0, role="lo", position=[6+dx, 60, 0],
             before="composter[level=0]", after="composter[level=1]"),
        dict(row=1, bit=4, role="binary", position=[6+dx, 65, 5], before="air", after="redstone_torch"),
    ]
    bank = {
        "board/program-rom.json": json.dumps(pins).encode(),
        "board/osc.json": b'{"registers":[{"name":"counter"},{"name":"data"}]}',
        "board/firmware/program.hex": before,
    }
    def checksum(b):
        return sha256(b).hexdigest()

    signature = {k.removeprefix("board/"): checksum(v) for k, v in bank.items()}
    seal = bank["board/signoff.json"] = json.dumps(dict(bindings=signature)).encode()
    world = "master-" + str(dx)
    patch = dict(source_sha256=world, archive_sha256="patched", before_hex_sha256=checksum(before),
                 hex_sha256=checksum(after), changed_words=[0, 1], changed_bits=2, changes=edits)
    root = "attempt-01/"
    bank[root+"changes.json"] = json.dumps(patch).encode()
    bank[root+"firmware/program.hex"] = after
    stream = ["edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed"]
    addresses = ["edge,sample_gt,address,word"]
    for i in range(40):
        start = 14*i + dx + 1
        stream.append(f"{i},{start},{start+7},{start+10},00,{i%2}1,{i%2}")
        addresses.append(f"{i},{start+10},{i%2}," + ("15" if i%2 else "08"))
    samples = bank[root+"raw-trace.csv"] = ("\n".join(stream)+"\n").encode()
    words = bank[root+"rom-reads.csv"] = ("\n".join(addresses)+"\n").encode()
    chosen = dict(attempt="attempt-01", status="PASS", archive_sha256="patched",
                  program_sha256=checksum(after), changed_bits=2, changed_contacts=3, changed_words=2,
                  register_bits=2, lamp_bits=1, period_gt=14, edges=40, distinct_displays=2,
                  addresses=[0, 1], take="fresh-" + str(dx), raw_samples_sha256=checksum(samples),
                  rom_reads_sha256=checksum(words))
    result = dict(master_sha256=world, status="PASS", layout_sha256="layout", socket_bits=4,
                  signoff_sha256=checksum(seal), attempts=[chosen], selected="attempt-01", input_sha256="asm")
    release = dict(archive_sha256=world, layout_sha256="layout", signoff_sha256=checksum(seal),
                   socket_bits=4, state_bits=2, output_bits=1, period_gt=14)
    return bank, result, release


def _read(case):
    bank, result, release = case
    return guide.inspect(bank.__getitem__, result, release)


def test_match_by_observed_word_not_by_world_coordinate_or_local_utc():
    a, b = _read(_case()), _read(_case(dx=4))
    pair = guide.pair(a, b)
    assert a["trace"][0] == [0, 11, 0, "08", "0", None]
    assert b["trace"][1] == [1, 29, 1, "15", "1", 1]
    hosted = list(csv.DictReader(StringIO(guide.coordinates(pair).decode("utf-8-sig"))))
    assert len(hosted) == 12 and sum(int(row["changed"]) for row in hosted) == 6
    assert hosted[0]["x"] == "5" and hosted[6]["x"] == "9"
    assert set(r["role"] for r in hosted) == {"hi", "lo", "binary"}
    for field in ("master", "take"):
        bad = dict(b)
        bad[field] = a[field]
        with pytest.raises(ValueError, match="independent"):
            guide.pair(a, bad)
    wrong = deepcopy(b)
    wrong["trace"][12][2] ^= 1
    with pytest.raises(ValueError, match="independent"):
        guide.pair(a, wrong)


@pytest.mark.parametrize("key", ["board/signoff.json", "board/osc.json", "board/program-rom.json",
                                 "board/firmware/program.hex", "attempt-01/raw-trace.csv",
                                 "attempt-01/firmware/program.hex", "attempt-01/rom-reads.csv"])
def test_different_raw_observation_or_image_cannot_drive_the_guide(key):
    case = _case()
    case[0][key] += b" "
    with pytest.raises(ValueError, match="different flash"):
        _read(case)


def test_even_a_rehashed_instruction_must_equal_the_actual_program_and_state():
    case = _case()
    path = "attempt-01/rom-reads.csv"
    case[0][path] = case[0][path].replace(b",0,08", b",0,00", 1)
    case[1]["attempts"][0]["rom_reads_sha256"] = sha256(case[0][path]).hexdigest()
    with pytest.raises(ValueError, match="read word"):
        _read(case)


def test_missing_changes_and_hidden_retries_are_rejected():
    case = _case()
    path = "attempt-01/changes.json"
    patch = json.loads(case[0][path])
    patch["changes"][1]["position"][0] += 1
    case[0][path] = json.dumps(patch).encode()
    with pytest.raises(ValueError, match="electrode"):
        _read(case)
    case = _case()
    case[1]["attempts"].insert(0, {"status": "PASS"})
    with pytest.raises(ValueError, match="master"):
        _read(case)
