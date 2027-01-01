"""A correct result on a different physical board must not close a campaign."""

from copy import deepcopy

import pytest

from tools.hybrid4 import joint_receipt as joint


def example(packaged=False):
    before = dict(
        top="unit", signoff="signed", layout="placement", blocks=100,
        size=[12, 13, 14], volume=2184, checked=18, rtl="gold",
        delay_rt=9, period_gt=120, pins=3, heights=[77], physical="graph",
    )
    if packaged:
        before["package"] = dict(
            functional_blocks=94, frame_blocks=6,
            audit=dict(status="PASS", contacts=3, pad_y=77, packaged_blocks=100, frame_blocks=6),
        )
    observed = {b: deepcopy(before[a]) for a, b in joint.SHARED.items()}
    observed.update(status="CLOSED", base=joint.io.BASE, loads=2, socket_bits=21,
                    archive_sha256="master")
    return before, dict(status="CLOSED", clean=True, board=observed)


@pytest.mark.parametrize("name", list(joint.SHARED.values()) + ["loads", "base", "status"])
def test_every_closure_key_matters(name):
    before, trial = example()
    assert joint.bind_board(before, trial) == trial["board"]
    trial["board"][name] = "replaced"
    with pytest.raises(ValueError, match="accepted cold"):
        joint.bind_board(before, trial)


def test_inert_frame_is_separate_from_functional_silicon():
    before, trial = example(True)
    assert joint.bind_board(before, trial, packaged=True) == trial["board"]
    with pytest.raises(ValueError, match="interchanged"):
        joint.bind_board(before, trial)
    before["package"]["functional_blocks"] += 6
    with pytest.raises(ValueError, match="census"):
        joint.bind_board(before, trial, packaged=True)


def test_an_external_clock_has_no_invented_period():
    before, trial = example()
    before["period_gt"] = None
    trial["board"].pop("period_gt")
    joint.bind_board(before, trial)
    trial["board"]["period_gt"] = 100
    with pytest.raises(ValueError):
        joint.bind_board(before, trial)


@pytest.mark.parametrize("stage", ["bare", "wired", "finished"])
def test_frame_cannot_buy_a_balance_pass(stage):
    data = {k: dict(section_balance=.85, protrusion_ratio=0., protruding_blocks=0)
            for k in ("bare", "wired", "finished")}
    assert joint.shape_gate(data)
    data[stage]["section_balance"] = .849999
    assert not joint.shape_gate(data)
    data[stage]["section_balance"] = .90
    data[stage]["protruding_blocks"] = 1
    assert not joint.shape_gate(data)


def test_cannot_replace_reflashed_or_renamed_boards():
    _, release = example(True)
    physical = release["board"]
    record = dict(status="PASS", edges=40, input_sha256="replacement", master_sha256="master",
                  **{k: physical[k] for k in ("signoff_sha256", "layout_sha256", "socket_bits",
                                              "checked_bits")})
    joint.bind_flash(record, physical, record)
    for k in ("input_sha256", "layout_sha256", "signoff_sha256", "socket_bits", "checked_bits",
              "edges", "status", "master_sha256"):
        with pytest.raises(ValueError, match="blind trial"):
            joint.bind_flash(record, physical, {**record, k: "not this run"})
    identity = dict(status="PASS", original_signoff="signed", mapping_size=247,
                    candidate={"blocks": 100}, geometric={"blocks": 100}, differences=[],
                    packaged=dict(original="signed", pads=3, y=77))
    joint.bind_identity(identity, physical, physical, count=247)
    with pytest.raises(ValueError):
        joint.bind_identity(identity, physical, physical, count=248)
    identity["packaged"]["original"] = "another package"
    with pytest.raises(ValueError):
        joint.bind_identity(identity, physical, physical, count=247)


def test_full_contract_binds_both_trials_to_the_published_assembly():
    from minechip.paths import ROOT

    board = dict(status="CLOSED", base=joint.io.BASE, top="unit", loads=2,
                 state_bits=1779, output_bits=24, checked_bits=1803,
                 socket_bits=1809, free_instruction_bits=32, skew_gt=0,
                 rtl_sha256="cpu", image_sha256="boot")
    selection = dict(design=dict(family="rv32", top="unit"), hash_seed=1729)
    rename = dict(mapping_size=247, seed=7)
    hash_test = dict(mapping_size=0, seed=None, hash_seed=3)
    flash = dict(status="PASS", edges=40, input_sha256=joint.digest(ROOT / "examples/picorv32/ram.S"))
    args = [board, board, board, selection, rename, hash_test, [flash, flash]]
    joint.full_contract(*args)
    for i, field, value in ((0, "state_bits", 1778), (1, "socket_bits", 1808),
                            (2, "free_instruction_bits", 31), (4, "mapping_size", 246),
                            (5, "hash_seed", 1729)):
        mutant = [*args]
        mutant[i] = {**args[i], field: value}
        with pytest.raises(ValueError):
            joint.full_contract(*mutant)
    with pytest.raises(ValueError, match="blind program"):
        joint.full_contract(*args[:-1], [flash, dict(flash, input_sha256="other")])


@pytest.mark.parametrize("family,role", [
    ("combinational", "family"), ("array", "family"), ("bit-serial", "family"),
    ("controller", "family"), ("generated-banks", "family"), ("pipelined", "family"),
    ("microcontroller", "medium"), ("rv32", "full"),
])
def test_a_different_campaign_role_cannot_drop_a_required_measurement(family, role):
    joint._role({"family": family}, role)
    for other in {"family", "medium", "full"} - {role}:
        with pytest.raises(ValueError, match="campaign role"):
            joint._role({"family": family}, other)


def _blind(legacy=False, *, medium=False):
    from tools.hybrid4 import chip_blind

    board = example(True)[1]["board"]
    board.update(closure_sha256="sealed", snapshot_sha256="readback", state_bits=15,
                 output_bits=3, clock_sha256="clock", forwarding_fraction=.75,
                 census={"physical": {"fraction": .75}}, formal_fraction=.9)
    receipt = dict(board=board, board_files_sha256="inputs")
    version = chip_blind.LEGACY_FORMAT if legacy else chip_blind.FORMAT
    sweep = legacy or medium
    image = joint.sha256(chip_blind._sweep()).hexdigest() if sweep else "asm"
    h = dict(format=version, edges=40, input_sha256=image, board=deepcopy(board), sweep=sweep,
             board_files_sha256="inputs")
    a = dict(attempt="trial", status="PASS", register_bits=15, lamp_bits=3, period_gt=120,
             edges=40, run_transitions=2, take="new", program_sha256=image,
             addresses=list(range(16)) if sweep else [0, 1, 2, 5])
    record = dict(format=version, input_sha256=image, edges=40, master_sha256="master",
                  selected="trial", attempts=[dict(a, status="INVALID", attempt="old", take="noise"), a])
    if legacy:
        del h["board"]["census"]
        h["board"]["forwarding_fraction"] = h["board"].pop("formal_fraction")
    return receipt, h, record


@pytest.mark.parametrize("legacy", [True, False])
def test_selected_blind_master_and_explicit_legacy_census_projection(tmp_path, legacy):
    release, header, record = _blind(legacy)
    path = tmp_path / "header.json"
    joint.io.freeze(path, header, False)
    record["header_sha256"] = joint.digest(path)
    assert joint._blind_parent(tmp_path, record, release, full=not legacy) == ["noise", "new"]
    if legacy:
        with pytest.raises(ValueError, match="CLOSED master"):
            joint._blind_parent(tmp_path, record, release, full=True)
    # Identical static geometry on a different CLOSED world must still fail.
    release["board"]["archive_sha256"] = "other"
    with pytest.raises(ValueError, match="CLOSED master"):
        joint._blind_parent(tmp_path, record, release, full=False)


@pytest.mark.parametrize("fault", [
    "clock", "header", "old-label", "archive", "closure", "snapshot", "inventory", "master",
    "registers", "output", "total", "period", "start", "discard", "selection", "census",
])
def test_blind_association_rejects_rehashed_master_or_clock_substitution(tmp_path, fault):
    release, header, record = _blind()
    last = record["attempts"][-1]
    if fault == "old-label":
        from tools.hybrid4.chip_blind import LEGACY_FORMAT
        record["format"] = LEGACY_FORMAT
    elif fault == "inventory":
        header["board_files_sha256"] = "replaced"
    elif fault == "master":
        record["master_sha256"] = "wrong ZIP"
    elif fault in ("clock", "closure", "snapshot", "archive"):
        header["board"][fault + "_sha256"] = "wrong"
    elif fault == "census":
        header["board"]["census"]["physical"]["fraction"] = .37
    elif fault == "discard":
        record["attempts"][0]["status"] = "PASS"
    elif fault == "selection":
        record["selected"] = "old"
    elif fault != "header":
        key = dict(registers="register_bits", output="lamp_bits", total="edges",
                   period="period_gt", start="run_transitions")[fault]
        last[key] += 1
    path = tmp_path / "header.json"
    joint.io.freeze(path, header, False)
    record["header_sha256"] = joint.digest(path) if fault != "header" else "not the right header"
    with pytest.raises(ValueError, match="blind"):
        joint._blind_parent(tmp_path, record, release, full=True)


def test_legacy_projection_never_drops_proof_or_non_census_fields():
    release, header, _ = _blind(True)
    before, old = release["board"], header["board"]
    assert not joint._same_board(before, old, False)
    for key in ("archive_sha256", "clock_sha256", "forwarding_fraction", "physical_graph_sha256"):
        assert not joint._same_board(before, {**old, key: "changed"}, True)
    assert not joint._same_board(before, {**old, "formal_fraction": .9}, True)


def _comparisons():
    from tools.hybrid4.chip_lab import CROSSOVER

    heads, data = {}, {}
    mapping = [("reference", ("old", "die")), ("packaging", ("die", "shell")),
               ("finished", ("old", "shell"))]
    for index, (tag, sides) in enumerate(mapping):
        def at(second, minute=index):
            return f"2026-12-31T22:{minute:02}:{second:02}+00:00"

        pair = dict(zip("AB", sides, strict=True))
        mode = "packaging" if tag == "packaging" else "baseline"
        board = {k: dict(closure_sha256=v + "-seal", archive_sha256=v + "-zip")
                 for k, v in pair.items()}
        head = heads[tag] = dict(
            mode=mode, format=CROSSOVER, orders=["ABBA", "BAAB"], max_jitter="1/10",
            selected_utc=at(0), edges=240, boards=board,
            world_sha256={k: v + "-world" for k, v in pair.items()},
            plans_sha256={k: v + "-plan" for k, v in pair.items()},
            files_sha256={k: v + "-files" for k, v in pair.items()},
        )
        groups = []
        for j, order in enumerate(("ABBA", "ABBA", "BAAB")):
            group = dict(order=order, valid=j > 0, runs=[])
            groups.append(group)
            for k, key in enumerate(order):
                ordinal = 4 * j + k
                name = f"{tag}-{ordinal}"
                group["runs"].append(dict(
                    board=key, pid=1, take=name, source_sha256=head["world_sha256"][key],
                    files={"raw.json": "raw-" + name}, sha256="wallclock-" + name,
                    start_utc=at(2 * ordinal + 1), end_utc=at(2 * ordinal + 2),
                ))
        data[tag] = dict(mode=mode, groups=groups, first_utc=at(1), last_utc=at(24))
    return heads, data


def test_three_campaign_sides_allow_pid_reuse_and_older_partial_medium_runs():
    heads, data = _comparisons()
    joint._independent_runs(heads, data, full=True)
    del heads["finished"], data["finished"]
    joint._independent_runs(heads, data, full=False)
    with pytest.raises(ValueError, match="incomplete"):
        joint._independent_runs(heads, data, full=True)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("fault", ["none", "image", "coverage", "flag", "inventory"])
def test_only_the_medium_campaign_requires_its_committed_sweep(tmp_path, legacy, fault):
    release, header, record = _blind(legacy, medium=True)
    if fault == "image":
        header["input_sha256"] = record["input_sha256"] = "replaced"
        for attempt in record["attempts"]:
            attempt["program_sha256"] = "replaced"
    elif fault == "coverage":
        record["attempts"][0]["addresses"] = [0, 1, 2]
    elif fault == "flag":
        header["sweep"] = False
    elif fault == "inventory":
        header["board_files_sha256"] = "different release copy"
    path = tmp_path / "header.json"
    joint.io.freeze(path, header, False)
    record["header_sha256"] = joint.digest(path)
    if fault == "none":
        assert len(joint._blind_parent(tmp_path, record, release, full=False)) == 2
    else:
        with pytest.raises(ValueError, match="blind"):
            joint._blind_parent(tmp_path, record, release, full=False)


@pytest.mark.parametrize("fault", [
    "none", "overlap", "take", "program_sha256", "addresses", "lamp_updates",
    "distinct_displays", "nonaddress_state_changes",
])
def test_blind_trials_compare_logical_responses_not_raw_sample_times(fault):
    first = dict(take="flash_A", start_utc="2026-12-31T22:00:00Z", end_utc="2026-12-31T22:02:00Z",
                 program_sha256="same", addresses=[0, 1, 4], lamp_updates=2, distinct_displays=2,
                 nonaddress_state_changes=3, raw_samples_sha256="earlier sample time")
    second = dict(first, take="flash_B", start_utc="2026-12-31T22:03:00Z",
                  end_utc="2026-12-31T22:04:00Z", raw_samples_sha256="later sample time")
    args = [dict(attempts=[first]), dict(attempts=[second])]
    if fault == "none":
        joint._blind_pair(*args)
        return
    if fault == "overlap":
        second["start_utc"] = "2026-12-31T22:01:30Z"
    elif fault == "take":
        second["take"] = first["take"]
    elif fault == "addresses":
        second["addresses"] = [0, 1, 5]
    else:
        second[fault] = "changed"
    with pytest.raises(ValueError, match="blind"):
        joint._blind_pair(*args)


def test_distinct_assemblies_cannot_all_claim_the_same_extracted_world():
    heads, data = _comparisons()
    for tag, h in heads.items():
        h["world_sha256"] = {"A": "only", "B": "only"}
        for group in data[tag]["groups"]:
            for row in group["runs"]:
                row["source_sha256"] = "only"
    with pytest.raises(ValueError, match="different CLOSED worlds"):
        joint._independent_runs(heads, data, full=True)


@pytest.mark.parametrize("field", ["take", "raw", "wallclock"])
@pytest.mark.parametrize("dirty", [False, True])
def test_relabelled_or_dirty_take_is_not_an_independent_comparison(field, dirty):
    heads, data = _comparisons()
    # The package is B in both comparisons. Even noisy groups must be retained.
    index = 0 if dirty else 1
    runs = [data[tag]["groups"][index]["runs"][1] for tag in ("packaging", "finished")]
    if field == "take":
        runs[1]["take"] = runs[0]["take"]
    elif field == "wallclock":
        runs[1]["sha256"] = runs[0]["sha256"]
    else:
        runs[1]["files"]["raw.json"] = runs[0]["files"]["raw.json"]
    with pytest.raises(ValueError, match="reused crossover"):
        joint._independent_runs(heads, data, full=True)


@pytest.mark.parametrize("fault", [
    "plans_sha256", "world_sha256", "files_sha256", "closure_sha256", "archive_sha256",
    "short", "skew", "protocol", "order", "wrong_start", "skipped", "clock", "chronology",
])
def test_three_assembly_comparisons_cannot_exchange_world_plan_order_or_clock(fault):
    heads, data = _comparisons()
    end = heads["finished"]
    final = data["finished"]
    if fault in ("plans_sha256", "world_sha256", "files_sha256"):
        end[fault]["B"] = "changed"
    elif fault in ("closure_sha256", "archive_sha256"):
        end["boards"]["A"][fault] = "changed"
    elif fault == "short":
        end["edges"] -= 1
    elif fault == "skew":
        end["max_jitter"] = "1/9"
    elif fault == "protocol":
        end["mode"] = final["mode"] = "packaging"
    elif fault == "order":
        final["groups"][-1]["order"] = "ABBA"
    elif fault == "wrong_start":
        final["groups"][0]["runs"][1]["source_sha256"] = "other world"
    elif fault == "skipped":
        final["first_utc"] = final["groups"][1]["runs"][0]["start_utc"]
    elif fault == "clock":
        final["groups"][1]["runs"][1]["end_utc"] = final["groups"][1]["runs"][0]["end_utc"]
    elif fault == "chronology":
        # Valid, nonoverlapping intervals inside the crossover, identical to
        # intervals in a different measured group of the first comparison.
        prior = data["reference"]
        end["selected_utc"] = heads["reference"]["selected_utc"]
        for key in ("first_utc", "last_utc"):
            final[key] = prior[key]
        for group, old in zip(final["groups"], prior["groups"], strict=True):
            for row, previous in zip(group["runs"], old["runs"], strict=True):
                for key in ("start_utc", "end_utc"):
                    row[key] = previous[key]
    with pytest.raises(ValueError):
        joint._independent_runs(heads, data, full=True)
