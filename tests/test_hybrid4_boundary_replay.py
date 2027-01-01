"""Exposed faults and timing observations are prerequisites, not admission."""

from copy import deepcopy

import pytest

from tools.hybrid4 import diagnostic_replay as dr


def _cut():
    kinds = ("original", "physical", "shell", "direct", "inverted-splice", "retained-branch",
             "masked-raw", "omitted-input", "masked-complement")
    proofs = {key: dict(status="PROVED" if key in
                        ("original", "physical", "shell", "direct", "omitted-input")
                        else "COUNTEREXAMPLE") for key in kinds}
    for k, n in (("physical", 40), ("omitted-input", 39), ("direct", 80)):
        proofs[k]["checked"] = n
    return dict(format="minechip/physical-addsub-cut-1", status="CUT_PROVED", scored=False,
                production=False, java=False, routed=False, verdict="DEFER", proofs=proofs,
                joint_goals=80, original_goals=26, original_m1_goals=31, physical_mask_input_bits=32,
                scope_counts={"result_bits": 8}, method="compositional-and-direct")


@pytest.mark.parametrize("change", ["scored", "direct", "missing", "mask", "hidden", "routed"])
def test_substitution_cannot_claim_a_timing_or_drop_a_hidden_obligation(change):
    row = _cut()
    assert dr.grade("arithmetic-boundary", row) == "DEFER"
    if change in ("scored", "routed"):
        row[change] = True
    if change == "missing":
        del row["proofs"]["direct"]
    if change == "direct":
        row["proofs"]["direct"]["checked"] -= 1
    if change == "hidden":
        row["proofs"]["masked-raw"]["status"] = "PROVED"
    if change == "mask":
        row["physical_mask_input_bits"] -= 1
    with pytest.raises(ValueError):
        dr.grade("arithmetic-boundary", row)


def test_each_side_needs_a_real_masked_counterexample_and_all_free_state():
    side = dict(lvs="PASS", status="PROVED", checked_bits=120, free_state_bits=16,
                negative=dict(status="COUNTEREXAMPLE", public=dict(status="PROVED")))
    row = dict(format="minechip/array-obligations-1", status="PROVED", lvs="PASS",
               depth=4, width=4, checked_bits=240, free_state_bits=16, scored=False,
               sides=dict(A=side, B=deepcopy(side)))
    assert dr.grade("array-obligations", row) == "PROVED"
    for side in "AB":
        for key, value in (("negative", None), ("lvs", "SKIPPED"), ("free_state_bits", 15)):
            wrong = deepcopy(row)
            wrong["sides"][side][key] = value
            with pytest.raises(ValueError):
                dr.grade("array-obligations", wrong)


@pytest.mark.parametrize("veto,status", [(False, "DEFER"), (True, "REDESIGN")])
def test_latency_and_commissioning_screens_cannot_be_counted_as_jvms(veto, status):
    margin = dict(format="minechip/array-qualification-screen-1", scored=False,
                  status=status, admission="DEFER", measured_wall_time_comparison=False,
                  cold_loads=0, abba_groups=0, verdict=dict(status=status, electrical_veto=veto,
                                                          allow_later_qualification=not veto))
    assert dr.grade("array-margin", margin) == status
    with pytest.raises(ValueError):
        dr.grade("array-margin", dict(margin, abba_groups=2))
    physical = dict(frames=35, extra={}, missing={}, wrong={}, sub_gt={})
    sample = dict(format="minechip/central-collector-observation-1", status="PASS",
                  admission="DEFER", scored=False, take=dict(status="PASS", ticks=34,
                                                            physical=physical))
    assert dr.grade("center-observation", sample) == "SCREENED"
    physical["extra"] = {"mask": 1}
    with pytest.raises(ValueError):
        dr.grade("center-observation", sample)


@pytest.mark.parametrize("change", ["second", "reload", "closed", "prefix", "admission", "score"])
def test_an_array_meter_does_not_replace_the_board_admission_or_any_cold_stage(change):
    row = dict(format="minechip/array-gate-portable-1", admission="DEFER", files=67,
               scored=True, verdict="REDESIGN", failed_prefixes=[],
               cold=[dict(id=f"cold-{k}-001", status="CLOSED", failure=False, complete=4) for k in "AB"],
               crossover=[dict(order=k, status="VALID", attempted=4) for k in ("ABBA", "BAAB")])
    assert dr.grade("array-gate", row) == "REDESIGN"
    if change == "second":
        row["crossover"][1]["order"] = "ABBA"
    if change == "reload":
        row["cold"][1]["complete"] = 3
    if change == "closed":
        row["cold"].insert(0, dict(row["cold"][0]))
    if change == "prefix":
        row["failed_prefixes"].append(dict(terminal="FAILED"))
    if change == "admission":
        row["admission"] = "PASS"
    if change == "score":
        row["scored"] = False
    with pytest.raises(ValueError):
        dr.grade("array-gate", row)


def test_whole_array_replacement_cannot_omit_internal_electrodes():
    certificate = dict(checked=64, status="PROVED")
    row = dict(format="minechip/open-storage-boundary-1", verdict="DEFER", status="CUT_PROVED",
               routed=False, production=False, java=False, scored=False,
               method="compositional-and-direct", state_bits=12, replaced_state_bits=8,
               unchanged_state_bits=4, four_bit_sites=2, architectural_goals=16,
               faults={k: dict(status="REJECT") for k in ("masked", "hole", "byte")},
               checks=dict(checked=64, original=16, additional=48, source=dict(status="PROVED"),
                           sides={k: dict(composed=certificate, direct=certificate) for k in "AB"}))
    assert dr.grade("storage-boundary", row) == "DEFER"
    row["checks"]["additional"] = 31
    with pytest.raises(ValueError):
        dr.grade("storage-boundary", row)


def test_timed_out_join_needs_its_original_query_and_both_cross_cycle_controls():
    row = dict(format="minechip/combined-physical-boundary-1", status="FAILED", verdict="DEFER",
               scored=False, reason="direct: UNKNOWN TimeoutError: RedProof time budget exhausted",
               files={k: "a"*64 for k in ("direct/redproof.json", "cross/redproof.trace",
                                           "inverted-receiver/counterexample.json")})
    assert dr.grade("combined-timeout", row) == "FAILED"
    for k in row["files"]:
        other = deepcopy(row)
        del other["files"][k]
        with pytest.raises(ValueError):
            dr.grade("combined-timeout", other)


def test_wall_improvement_requires_an_active_saving_and_every_terminal_comparison():
    row = dict(format="minechip/paired-wall-review-1", status="SCREENED", verdict="DEFER",
               scored=False, java=False, terminal_failures=["lever-open"], closed=12, socket=14,
               strength=16, revised=dict(contacts=7, earlier=3, unchanged=4,
               metrics=dict(frame_only_sections=0), delta=dict(active=-2, crossings=0, blocks=-7, frame=-4)))
    assert dr.grade("switch-turn", row) == "SCREENED"
    for key, value in (("active", 0), ("blocks", -4), ("crossings", 1)):
        wrong = deepcopy(row)
        wrong["revised"]["delta"][key] = value
        with pytest.raises(ValueError):
            dr.grade("switch-turn", wrong)
