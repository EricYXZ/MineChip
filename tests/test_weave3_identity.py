"""Recreate the complete identifier permutation without needing a local chip."""

from hashlib import sha256

from examples.picorv32.compare_compact import digest, read
from rededa.frontend import reference_rtl_parse as sv
from rededa.frontend.source_set import resolve
from tools.quiet_host import clean_record
from tools.weave3_identity import ENTRY, declared, permutation, rename
from tools.weave3_replay import DEFAULT


def test_permutation_keeps_literals_system_calls_and_comments():
    text = b'''// signed example h123
    /* example */ assign example = $signed(4'h123); "example"
    '''
    changes = {"signed": "n1", "example": "n2", "h123": "n3"}
    assert rename(text, changes) == text.replace(b"assign example", b"assign n2")


def test_full_identifier_trial_binds_input_order_and_both_proof_coverage_counts(tmp_path):
    trial = read(DEFAULT / "identity.json")
    original = read(DEFAULT / "comparison.json")["boards"]["B"]
    assert clean_record(trial["host"])
    sources, mapping, top = permutation(ENTRY, trial["seed"])
    assert list(sources) == trial["files"] and top == trial["renamed"]["top"]
    assert digest(mapping) == trial["mapping_sha256"] and len(mapping) == trial["identifiers"]
    assert set(mapping.values()).isdisjoint(mapping)
    for name, blob in sources.items():
        (tmp_path / name).write_bytes(blob)
    files, found = resolve([tmp_path / next(iter(sources))])
    assert found == top and [f.name for f in files] == list(sources)
    assert set(declared(tuple(sv.parse_modules(files).values()))) == set(mapping.values())
    stream = sha256()
    for data in sources.values():
        stream.update(len(data).to_bytes(8, "big"))
        stream.update(data)
    assert stream.hexdigest() == trial["renamed"]["rtl_sha256"] != trial["original"]["rtl_sha256"]
    assert trial["original"]["signoff_sha256"] == original["signoff_sha256"]
    for key in ("size", "volume", "blocks", "checked_bits"):
        assert trial["original"][key] == trial["renamed"][key] == original[key]
    for key in ("period_gt", "ops", "balance", "protrusion", "checked_bits", "socket_bits"):
        assert trial["physical"][key] == original[key]
    assert trial["physical"]["program"] == original["reference"]["image"]
