"""Default deployments, diagnostic histories and hard results stay distinct."""

import csv
from copy import deepcopy
from io import StringIO

import pytest

from tools.hybrid4 import acceptance_matrix as ledger, lab_io as io


def _timing(key, *, negative=False):
    groups = []
    for tag, good in (("ABBA-001", False), ("ABBA-002", True), ("BAAB-001", True)):
        rows = [dict(board=k, clean=good, take=f"{key}-{tag}-{i}") for i, k in enumerate(tag[:4])]
        groups.append(dict(rows=rows, valid=good, id=tag, jitter=dict(A=0.01, B=0.02)))
    return dict(header=io.sha(["header", key]), receipt_sha256=io.sha(["receipt", key, negative]),
                attempts=groups, gates={"gain": not negative},
                status="REDESIGN" if negative else "PASS")


def _board(name, *, negative=False):
    role = ledger.PROCESSORS.get(name, "family")
    modes = ["meter"] if role == "family" else ["finished", "reference", "packaging"]
    blocks = dict(bare=30, package=44)
    devices = {key: dict(blocks=n, status="CLOSED", archive_sha256=io.sha(["archive", name, key]),
                         signoff_sha256=io.sha(["signoff", name, key]), checked_bits=1803,
                         socket_bits=1809, loads=2, skew_gt=0, output_bits=24, state_bits=1779,
                         io_contacts=1, pin_y=[88], chunks=4) for key, n in blocks.items()}
    shapes = {k: dict(loaded_chunks=4, blocks=n)
              for k, n in [("bare", 30), ("wired", 34), ("finished", 44)]}
    return dict(family=name, role=role, top=name, devices=devices, geometry=dict(shapes, frame=10),
                contacts=1, y=88, pins=[1], identifiers=247, grade="REDESIGN" if negative else "PASS",
                name=name, kit="lab", default=True, product=dict(sha256=io.sha(name)), repeat=87211,
                scale=3.125, views=dict.fromkeys(("plan", "elevation", "side")),
                blind={"status": "PASS", "edges": 40}, shapes=True,
                trials={k: _timing(name+k, negative=negative and k == modes[0]) for k in modes})


def _library():
    records = [_board(k) for k in ledger.FAMILIES]
    return dict(baseline=io.BASE, boards=records, catalog=io.sha("source"),
                parts={k: {"status": "PASS"} for k in ledger.COMPONENTS},
                entries=[{"status": "INVALID"}, {"status": "PASS"}])


def test_complete_evidence_does_not_turn_a_measured_loss_into_a_win():
    db = _library()
    db["boards"][-1] = _board("rv32", negative=True)
    db["boards"].append(dict(default=False, family="rv32", grade="PASS"))
    row = ledger.summarize(db)
    assert row["disposition"] == "REDESIGN" and row["complete_evidence"]
    assert row["distinct_families"] == 8 and row["default_comparisons"] == 12
    assert (row["default_launches"], row["scored_launches"], row["invalid_launches"]) == (144, 96, 48)
    assert row["trial_statuses"]["INVALID"] == 1
    data = list(csv.DictReader(StringIO(ledger.sheet(row).decode("utf-8-sig"))))
    assert len(data) == 12
    failed, = [r for r in data if r["family"] == "rv32" and r["comparison"] == "finished"]
    assert failed["failed_gates"] == "gain"
    assert failed["bare_world_sha256"] != failed["package_world_sha256"]
    assert failed["status"] == failed["verdict"] == "REDESIGN"


def test_missing_results_and_unmatched_worlds_are_named():
    db = _library()
    db["boards"].pop()
    del db["boards"][2]["product"]
    del db["parts"]["bridge"]
    row = ledger.summarize(db)
    assert row["missing_families"] == ["rv32"] and row["missing_products"] == ["array"]
    assert row["components"]["bridge"] == "MISSING" and not row["complete_evidence"]
    assert row["disposition"] == "DEFER"


def test_no_launch_or_host_pass_can_be_credited_twice():
    db = _library()
    chosen = db["boards"][-1]["trials"]
    x, y = (chosen[k]["attempts"][0]["rows"][1] for k in ("reference", "packaging"))
    y["take"] = x["take"]
    with pytest.raises(ValueError, match="two comparisons"):
        ledger.summarize(db)


@pytest.mark.parametrize("copy", ["board", "worlds", "measurement"])
def test_no_relabeling_one_physical_observation_to_fill_a_missing_family(copy):
    db = _library()
    original, missing = db["boards"][:2]
    if copy == "board":
        db["boards"][1] = dict(original, family=missing["family"], name=missing["name"])
    elif copy == "worlds":
        missing["devices"] = deepcopy(original["devices"])
    else:
        missing["trials"] = deepcopy(original["trials"])
    with pytest.raises(ValueError, match="another family|conflicting observations"):
        ledger.summarize(db)


def test_same_family_alias_and_package_revision_keep_the_original_bare_reference_once():
    db = _library()
    medium, = [b for b in db["boards"] if b["role"] == "medium"]
    db["boards"].append(dict(deepcopy(medium), kit="other", name="same-release"))
    frozen = ledger.summarize(db)
    assert frozen["default_comparisons"] == 12 and frozen["default_launches"] == 144
    revision = dict(deepcopy(medium), name="revision", product={"sha256": io.sha("new-product")})
    revision["devices"]["package"].update(signoff_sha256=io.sha("new-signoff"),
                                           archive_sha256=io.sha("new-world"))
    for label in ("packaging", "finished"):
        revision["trials"][label] = _timing("revised-" + label)
    db["boards"].append(revision)
    result = ledger.summarize(db)
    assert result["disposition"] == "PASS" and result["distinct_families"] == 8
    assert result["default_comparisons"] == 14 and result["default_launches"] == 168
    assert len(result["hardware"]) == 10


@pytest.mark.parametrize("fault", ["receipt", "order", "world", "mode", "header"])
def test_an_alias_cannot_rebind_a_measurement(fault):
    db = _library()
    cpu = db["boards"][-1]
    changed = deepcopy(cpu)
    db["boards"].append(changed)
    trials = changed["trials"]
    if fault == "receipt":
        trials["reference"]["receipt_sha256"] = io.sha("substitute")
    if fault == "order":
        trials["reference"]["attempts"][1]["jitter"]["A"] = .023
    if fault == "world":
        changed["devices"]["bare"]["archive_sha256"] = io.sha("another world")
    if fault == "mode":
        trials["packaging"] = deepcopy(trials["reference"])
    if fault == "header":
        trials["reference"]["header"] = io.sha("relabelled header")
    with pytest.raises(ValueError, match="conflicting observations|two measurement headers"):
        ledger.summarize(db)


@pytest.mark.parametrize("field", ["signoff_sha256", "archive_sha256", "header", "receipt_sha256"])
def test_fingerprints_are_required_even_for_non_cpu_families(field):
    db = _library()
    row = db["boards"][0]
    if field in ("signoff_sha256", "archive_sha256"):
        row["devices"]["package"][field] = "bad"
    else:
        del row["trials"]["meter"][field]
    with pytest.raises(ValueError, match="fingerprint"):
        ledger.summarize(db)


def test_csv_text_is_not_a_formula():
    db = _library()
    db["boards"][0]["top"] = "  =A5"
    row = ledger.summarize(db)
    assert row["disposition"] == "PASS"
    assert "'  =A5" in ledger.sheet(row).decode("utf-8-sig")


@pytest.mark.parametrize("fault", ["jitter", "status", "controls", "repeat", "dose", "plane",
                                   "volume", "blind", "shape", "identifier"])
def test_an_inconsistent_release_cannot_become_a_scorecard(fault):
    db = _library()
    sample = db["boards"][-1]
    timing = sample["trials"]["finished"]
    if fault == "jitter":
        timing["attempts"][-1]["jitter"]["B"] = .100001
    if fault == "status":
        timing["status"] = "REDESIGN"
    if fault == "controls":
        del sample["trials"]["reference"]
    if fault == "repeat":
        sample["repeat"] = None
    if fault == "dose":
        sample["devices"]["package"]["loads"] = 1
    if fault == "plane":
        sample["devices"]["package"]["pin_y"].append(92)
    if fault == "volume":
        sample["geometry"]["wired"]["blocks"] += 1
    if fault == "blind":
        sample["blind"]["edges"] -= 1
    if fault == "shape":
        sample["shapes"] = False
    if fault == "identifier":
        sample["identifiers"] -= 1
    with pytest.raises(ValueError):
        ledger.summarize(db)
