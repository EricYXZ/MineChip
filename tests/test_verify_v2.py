"""Offline replay and negative tests. Never start Java or write to a released project."""

from __future__ import annotations

import csv
import gzip
import io
import json
import shutil
import zipfile

import nbtlib as nbt
import pytest

from minechip import verify


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


def bundle(tmp_path, *, packs=("vanilla",), commands=0, extra=None):
    """Small synthetic metadata archive, independent of the game or built projects."""

    def raw(tree):
        output = io.BytesIO()
        nbt.File(tree).write(output)
        return gzip.compress(output.getvalue())

    game = {"lab": "0001", "save": "saves/RedstoneEDA-II-toy"}
    layout = {"world_name": "sample"}
    compound = nbt.Compound
    archive = {
        "level.dat": raw(
            {
                "Data": compound(
                    DataPacks=compound(
                        Enabled=nbt.List[nbt.String](map(nbt.String, packs))
                    ),
                    LevelName=nbt.String("sample"),
                    ServerBrands=nbt.List[nbt.String]([nbt.String("fabric")]),
                    Version=compound(Name=nbt.String("26.4")),
                )
            }
        ),
        "data/minecraft/game_rules.dat": raw(
            {"data": compound({"minecraft:command_blocks_work": nbt.Byte(commands)})}
        ),
        "icon.png": b"raw-marker-for-crc",
    }
    if extra:
        archive[extra] = b"unexpected"
    with zipfile.ZipFile(tmp_path / "toy.zip", "w") as z:
        for name, blob in archive.items():
            z.writestr("RedstoneEDA-II-toy/" + name, blob)
    return game, layout, archive


@pytest.mark.parametrize(
    "options",
    [
        {"packs": ("vanilla", "custom")},
        {"packs": ()},
        {"commands": 1},
        {"extra": "datapacks/foo/data/example/function/tick.mcfunction"},
        {"extra": "world.jar"},
        {"extra": "../other/level.dat"},
        {"extra": "level.dat_old"},
        {"extra": "session.lock"},
        {"extra": "players/123.dat"},
        {"extra": "LEVEL.DAT"},
        {"extra": "danger.cmd"},
        {"extra": "dimensions/custom/nether/region/r.0.0.mca"},
    ],
)
def test_only_one_clean_vanilla_world_is_accepted(tmp_path, options):
    game, layout, _ = bundle(tmp_path, **options)
    with pytest.raises(ValueError):
        verify._archive(tmp_path, "toy", game, layout, False)


def test_world_crc_and_installed_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "SAVES", tmp_path / "saves")
    game, layout, files = bundle(tmp_path)
    package = verify._archive(tmp_path, "toy", game, layout, False)
    assert package["server_brands"] == ["fabric"] and package["enabled_packs"] == [
        "vanilla"
    ]
    base = tmp_path / game["save"]
    for rel, data in files.items():
        file = base / rel
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(data)
    assert verify._archive(tmp_path, "toy", game, layout, True)["installed"]
    (base / "level.dat").write_bytes(b"changed")
    with pytest.raises(ValueError, match="installed file"):
        verify._archive(tmp_path, "toy", game, layout, True)
    (base / "session.lock").write_text("dirty")
    with pytest.raises(ValueError, match="extra files"):
        verify._archive(tmp_path, "toy", game, layout, True)
    path = tmp_path / "toy.zip"
    path.write_bytes(
        path.read_bytes().replace(b"raw-marker-for-crc", b"bad-marker-for-crc")
    )
    with pytest.raises(ValueError, match="CRC"):
        verify._archive(tmp_path, "toy", game, layout, False)


def test_selection_never_skips_a_claimed_release_or_a_zip(tmp_path):
    for name, status in (("good", "PASS"), ("partial", "RUNNING"), ("old", "FAILED")):
        folder = tmp_path / name
        folder.mkdir()
        save(folder / "report.json", {"game": {"status": status}})
    (tmp_path / "old" / "old.zip").write_bytes(b"")
    found, skipped = verify._select([tmp_path])
    assert found == [tmp_path / "good", tmp_path / "old"]
    assert skipped == [str(tmp_path / "partial")]
    with pytest.raises(ValueError):
        verify.verify(tmp_path / "partial")


def project(name):
    path = verify.BUILDS / name
    if not (path / (name + ".zip")).is_file():
        pytest.skip("optional published V2 test project is absent")
    return path


@pytest.fixture()
def release(tmp_path):
    return shutil.copytree(project("full_adder"), tmp_path / "published")


def edit_csv(path, n, **changes):
    with path.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    rows[n].update(changes)
    with path.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_read_only_replay_needs_no_yosys(release, monkeypatch, capsys):
    def no_source_tools(*args, **kw):
        raise AssertionError("unexpected HDL subprocess")

    def snapshot():
        return {
            p.relative_to(release): (verify._hash(p), p.stat().st_mtime_ns)
            for p in release.rglob("*")
            if p.is_file()
        }

    monkeypatch.setattr(verify.formal, "prove", no_source_tools)
    original = snapshot()
    assert verify.main([str(release), "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["status"] == "PASS"
    r = got["projects"][0]
    assert r["formal"] == "SMT_UNSAT" and r["pins"] == 5
    assert r["runs"] == ["placed", "reloaded"] and r["samples"] == 9
    assert snapshot() == original


def test_one_independent_reload_is_sufficient(release):
    data = verify._read(release / "report.json")
    data["game"]["runs"] = ["reloaded"]
    save(release / "report.json", data)
    with pytest.raises(ValueError, match="unreported"):
        verify.verify(release)
    for path in release.glob("placed*"):
        path.unlink()
    # A two-run receipt no longer describes the reduced single-run fixture.
    # Verify that stale receipts themselves are detected, then record the
    # actual cardinality of this independent, valid one-run case.
    if (release / "closure.json").exists():
        with pytest.raises(ValueError, match="signoff receipt"):
            verify.verify(release)
        receipt = verify._read(release / "closure.json")
        receipt.update(loads=1, sampled_vectors=receipt["samples_per_load"])
        save(release / "closure.json", receipt)
    result = verify.verify(release)
    assert list(result["activity"]) == ["reloaded"]


@pytest.mark.parametrize(
    "name,row,fields",
    [
        ("placed.csv", 1, {"cell_power_hex": "?"}),
        ("placed.csv", 1, {"status": "FAIL"}),
        ("reloaded_states.csv", 2, {"q_checked": "true"}),
        ("reloaded_states.csv", 2, {"tick": "500"}),
        ("reloaded_timing.csv", 3, {"pending_ticks": "1"}),
        ("reloaded_timing.csv", 4, {"quiet_gt": "0"}),
        ("placed_activity.csv", 4, {"dust_changes": "1"}),
        ("placed_activity.csv", 4, {"until_last_change_gt": "-1"}),
        ("reloaded_activity.csv", 1, {"neighbor_calls": "10000000"}),
        ("placed_events.csv", 3, {"detail": "unrecorded"}),
        ("initial.csv", 0, {"observed": "11"}),
        ("reloaded_initial.csv", 0, {"pending_ticks": "7"}),
    ],
)
def test_forged_sample_is_rejected_even_with_a_pass_report(release, name, row, fields):
    edit_csv(release / name, row, **fields)
    with pytest.raises(ValueError):
        verify.verify(release)


@pytest.mark.parametrize(
    "relative",
    [
        "report.json",
        "formal/equivalence.json",
        "formal/proof.smt2",
        "formal/gold.json",
        "formal/gold.sv",
        "input.sv",
        "physical.json",
        "audit.json",
        "frame-audit.json",
        "test.txt",
        "readback.txt",
        "reloaded_status.json",
        "reloaded_activity.csv",
        "layout.json",
        "vectors.json",
        "full_adder.zip",
    ],
)
def test_missing_release_evidence_is_an_error(release, relative):
    (release / relative).unlink()
    with pytest.raises(ValueError):
        verify.verify(release)


def test_corrupt_smt_is_solved_even_if_hash_was_updated(release):
    smt = release / "formal/proof.smt2"
    smt.write_bytes(b"(assert true)\n(check-sat)\n")
    proof = verify._read(release / "formal/equivalence.json")
    proof["miter_sha256"] = verify._hash(smt)
    save(release / "formal/equivalence.json", proof)
    report = verify._read(release / "report.json")
    report["formal"] = proof
    save(release / "report.json", report)
    with pytest.raises(ValueError, match="SMT miter"):
        verify.verify(release)


def test_wrong_probe_map_and_extra_construction_commands(release):
    file = release / "test.txt"
    text = file.read_text()
    lines = text.splitlines()
    lines[1], lines[2] = lines[2], lines[1]
    file.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match="test.txt"):
        verify.verify(release)
    file.write_text(text)
    with (release / "place.mcfunction").open("a") as fp:
        fp.write("setblock 999 71 999 minecraft:stone\n")
    with pytest.raises(ValueError, match="construction"):
        verify.verify(release)


@pytest.mark.parametrize(
    "fault", ["pins", "physical", "readback", "archive", "snapshot", "activity"]
)
def test_world_logic_and_signed_package_are_independently_reconstructed(release, fault):
    if fault == "pins":
        layout = verify._read(release / "layout.json")
        layout["pads"][0]["socket"] = layout["pads"][1]["socket"]
        save(release / "layout.json", layout)
    elif fault == "physical":
        data = verify._read(release / "physical.json")
        data["nodes"]["1"] = ["FALSE", []]
        save(release / "physical.json", data)
    elif fault == "readback":
        path = release / "readback.txt"
        lines = path.read_text().splitlines()
        i = next(i for i, ln in enumerate(lines) if "minecraft:lever" in ln)
        lines[i] = lines[i].replace("powered=false", "powered=true")
        path.write_text("\n".join(lines) + "\n")
    elif fault == "archive":
        path = release / "full_adder.zip"
        with zipfile.ZipFile(path) as archive:
            kept = {
                name: archive.read(name)
                for name in archive.namelist()
                if not name.endswith(".mca")
            }
        with zipfile.ZipFile(path, "w") as archive:
            for name, blob in kept.items():
                archive.writestr(name, blob)
    elif fault == "snapshot":
        obj = verify._read(release / "audit.json")
        obj["snapshot_sha256"] = "0" * 64
        save(release / "audit.json", obj)
    else:
        obj = verify._read(release / "report.json")
        obj["activity"]["changes"] += 1
        save(release / "report.json", obj)
    with pytest.raises(ValueError):
        verify.verify(release)


def test_multifile_reproof_explains_combined_input_conflicts(monkeypatch):
    def unavailable(*args, **kw):
        return {"status": "UNKNOWN", "reason": "duplicate module"}

    monkeypatch.setattr(verify.formal, "prove", unavailable)
    with pytest.raises(ValueError, match="multiple compilation units"):
        verify.verify(project("comet_board"), reprove=True)


@pytest.mark.skipif(
    not shutil.which("yosys"), reason="optional fresh RTL proof requires Yosys"
)
def test_real_derived_proof_from_input_sv():
    status = verify.verify(project("comet_board"), reprove=True)
    assert status["formal"] == "PROVED"
    assert status["clock"]["physical_replay"] and status["clock"]["skew_gt"] == 0


def test_memory_recovery_signature_and_tampered_preload(tmp_path):
    out = shutil.copytree(project("sram_16x8"), tmp_path / "memory")
    result = verify.verify(out)
    assert result["retention"]["readback"] == 16 and result["retention"]["set_bits"] > 0
    stage = out / verify._read(out / "retention/summary.json")["evidence"]
    edit_csv(stage / "retained_initial.csv", 0, observed_q="0" * 128)
    with pytest.raises(ValueError, match="initial|intact"):
        verify.verify(out)


def test_saved_rom_image_matches_every_output_address(tmp_path):
    out = shutil.copytree(project("hex_font16"), tmp_path / "rom")
    image = out / "image.hex"
    lines = image.read_text().splitlines()
    lines[7] = "00"
    image.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match="address 7"):
        verify.verify(out)


@pytest.mark.parametrize(
    "corruption", ["skip_clock", "wrong_bit", "wrong_receiver", "same_tick_glitch"]
)
def test_manual_events_reconstruct_each_sampled_state(tmp_path, corruption):
    out = shutil.copytree(project("bcd_counter"), tmp_path / "counter")
    path = out / "reloaded_events.csv"
    lines = path.read_text(encoding="utf8").splitlines()
    clock = next(i for i, x in enumerate(lines) if ",clock," in x)
    q = next(i for i, x in enumerate(lines) if ",Q0," in x)
    if corruption == "skip_clock":
        del lines[clock]
    elif corruption == "wrong_bit":
        lines[q] = lines[q].replace(",Q0,", ",Q1,")
    elif corruption == "wrong_receiver":
        lines[q] = lines[q].replace(',"', ',"10', 1)
    else:
        lines.insert(clock + 1, lines[clock].replace("powered=true", "powered=false"))
    path.write_text("\n".join(lines) + "\n", encoding="utf8")
    with pytest.raises(ValueError, match="CLK|Q probe"):
        verify.verify(out)


def test_top_alias_with_build_variant_requires_unambiguous_directory(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(verify, "BUILDS", tmp_path)
    meta = {"top": "unique_rtl_top", "game": {"status": "PASS"}}
    variant = tmp_path / "clocked_variant"
    variant.mkdir()
    save(variant / "report.json", meta)
    assert verify._select(["unique_rtl_top"]) == ([variant], [])
    newer = tmp_path / "another_variant"
    newer.mkdir()
    save(newer / "report.json", meta)
    with pytest.raises(ValueError, match="multiple builds"):
        verify._select(["unique_rtl_top"])
    assert verify._select([newer]) == ([newer], [])


@pytest.fixture(scope="module")
def archived_rtl(tmp_path_factory):
    """Fresh, relocatable two-unit proof with nested headers and a readmem image."""
    if not shutil.which("yosys"):
        pytest.skip("Yosys needed to produce and check a fresh source archive")
    base = tmp_path_factory.mktemp("originals")
    src = base / "src"
    incl = base / "headers"
    out = base / "published-proof"
    (src / "data").mkdir(parents=True)
    incl.mkdir()
    out.mkdir()
    (incl / "defs.svh").write_bytes(b'\x60include "leaf.svh"\r\n')
    (incl / "leaf.svh").write_bytes(b"\x60define BIAS 1'b1\r\n")
    (src / "data" / "words.memb").write_bytes(b"0\r\n1\r\n")
    (src / "unused.mem").write_text("This must not be bundled.")
    top = src / "dut.sv"
    sub = src / "sub.v"
    top.write_bytes(
        b'\xef\xbb\xbf\x60include "defs.svh"\r\n'
        b"module dut #(parameter M=0) (input a,output y);\r\n"
        b"wire b; sub u(a,b); assign y=b ^ M[0] ^ \x60BIAS;\r\nendmodule\r\n"
    )
    sub.write_bytes(
        b"module sub(input a, output b); reg words[0:1];\n"
        b'initial $readmemb("data/words.memb",words);\n'
        b"assign b=words[a]; endmodule\n"
    )
    packed = b"\n".join(p.read_bytes() for p in (top, sub))
    (out / "input.sv").write_bytes(packed)
    recipe = {
        "top": "dut",
        "files": [top.name, sub.name],
        "parameters": {"M": 1},
        "defines": ["REPLAY"],
    }
    graph = {
        "inputs": {"a": 1},
        "outputs": {"y": 1},
        "clock": None,
        "state": {},
        "next": {},
        "nodes": {1: ["IN", []]},
    }
    save(out / "physical.json", graph)
    save(out / "recipe.json", recipe)
    proof = verify.formal.prove(
        [top, sub],
        "dut",
        graph,
        out / "formal",
        parameters=recipe["parameters"],
        defines=recipe["defines"],
        include_dirs=[incl],
        proof_engine="yosys-z3",  # Archive exercises semantic comparison of Yosys JSON.
    )
    assert proof["status"] == "PROVED", proof
    # Separate these paths from the proof so a replay could not silently use them.
    src.rename(base / "detached-src")
    incl.rename(base / "detached-headers")
    return out


def offline_proof(out, temp, *, rtl=True):
    temp.mkdir()
    report = {"top": "dut", "formal": verify._read(out / "formal/equivalence.json")}
    layout = {"clock": None, "registers": {}, "inputs": {"a": []}, "outputs": {"y": []}}
    replay = {}
    got = verify._proof(
        out,
        report,
        layout,
        verify._read(out / "recipe.json"),
        temp,
        False,
        rtl=rtl,
        replay=replay,
    )
    assert got == report["formal"]["physical_graph_sha256"]
    return replay


def test_rebuild_nested_headers_bom_crlf_and_dependency_in_isolation(
    archived_rtl, tmp_path
):
    out = archived_rtl
    archived = out / "formal/rtl"
    manifest = verify._read(archived / "manifest.json")
    assert [u["name"] for u in manifest["units"]] == [
        "dut.sv",
        "defs.svh",
        "leaf.svh",
        "sub.v",
    ]
    assert len(manifest["images"]) == 1
    assert manifest["images"][0]["literal"] == "data/words.memb"
    assert (archived / "gold.sv").read_bytes().startswith(b"\xef\xbb\xbf")
    assert not any(
        b"This must not be bundled." in f.read_bytes() for f in archived.iterdir()
    )
    assert offline_proof(out, tmp_path / "light", rtl=False) == {}
    result = offline_proof(out, tmp_path / "full")
    assert result["roots"] == 2 and result["source"] == "rededa/rtl-1"
    assert result["reference_match"] == "byte-identical"
    assert result["checked_bits"] == 1 and result["status"] == "PROVED"


@pytest.mark.parametrize(
    "fault",
    [
        "swapped_input",
        "replaced_input",
        "changed_header",
        "changed_staged_header",
        "missing_image",
        "missing_archive",
        "changed_image",
        "swapped_filename",
        "extra_script_command",
        "archive_path",
        "swapped_links",
        "foreign_image_name",
        "missing_image_link",
        "duplicate_header",
        "unused_link",
    ],
)
def test_untrusted_original_source_archive_fails_before_yosys(
    archived_rtl, tmp_path, fault, monkeypatch
):
    out = shutil.copytree(archived_rtl, tmp_path / "copy")
    form = out / "formal"
    archive = form / "rtl"
    spec = verify._read(archive / "manifest.json")
    proof = verify._read(form / "equivalence.json")
    if fault == "swapped_input":
        (out / "input.sv").write_bytes(
            b"\n".join((archive / n).read_bytes() for n in reversed(spec["roots"]))
        )
    if fault == "replaced_input":
        (out / "input.sv").write_bytes(
            (out / "input.sv").read_bytes().replace(b"assign y=b", b"assign y=~b")
        )
    if fault == "changed_header":
        (archive / "gold_2.svh").write_bytes(b"\x60define BIAS 0")
    if fault == "changed_staged_header":
        (form / "gold_2.svh").write_bytes(b"\x60define BIAS 0")
    if fault == "missing_image":
        (form / spec["images"][0]["file"]).unlink()
    if fault == "changed_image":
        (form / spec["images"][0]["file"]).write_bytes(b"1\r\n0\r\n")
    if fault == "swapped_filename":
        recipe = verify._read(out / "recipe.json")
        recipe["files"].reverse()
        save(out / "recipe.json", recipe)
    if fault == "extra_script_command":
        with (form / "gold.ys").open("a") as f:
            f.write("opt\n")
    if fault == "archive_path":
        spec["units"][2]["id"] = "../outside.svh"
    if fault == "swapped_links":
        spec["units"][0]["includes"] = ["gold_2.svh"]
    if fault == "foreign_image_name":
        spec["images"][0]["literal"] = "wrong.memb"
        save(form / "gold.assets.json", spec["images"])
    if fault == "missing_image_link":
        spec["units"][-1]["images"] = []
    if fault == "duplicate_header":
        spec["units"].append(spec["units"][2])
    if fault == "unused_link":
        spec["units"][2]["includes"] = [False]
    # A manifest hash alone must not be sufficient to justify malformed links.
    save(archive / "manifest.json", spec)
    proof["source_manifest_sha256"] = verify._hash(archive / "manifest.json")
    save(form / "equivalence.json", proof)
    if fault == "missing_archive":
        (archive / "manifest.json").unlink()

    def unexpected(*a, **k):
        raise AssertionError("changed source was sent to the compiler")

    monkeypatch.setattr(verify.formal, "prove", unexpected)
    with pytest.raises((ValueError, OSError)):
        offline_proof(out, tmp_path / "replay")


@pytest.mark.parametrize("alter_logic", [False, True])
def test_gold_variation_needs_a_second_semantic_proof(
    archived_rtl, tmp_path, alter_logic
):
    out = shutil.copytree(archived_rtl, tmp_path / "copy")
    f = out / "formal"
    data = verify._read(f / "gold.json")
    if alter_logic:
        data["modules"]["dut"]["ports"]["y"]["bits"] = ["0"]
    else:
        data["creator"] = "Another Yosys version"
    save(f / "gold.json", data)
    p = verify._read(f / "equivalence.json")
    p["reference_json_sha256"] = verify._hash(f / "gold.json")
    save(f / "equivalence.json", p)
    if alter_logic:
        with pytest.raises(ValueError, match="archived gold equivalence"):
            offline_proof(out, tmp_path / "replay")
    else:
        assert (
            offline_proof(out, tmp_path / "replay")["reference_match"] == "equivalent"
        )


def test_rtl_flag_rebuilds_legacy_ordered_units_from_existing_evidence(capsys):
    if not shutil.which("yosys"):
        pytest.skip("optional fresh RTL proof requires Yosys")
    path = project("comet_board")
    assert verify.main([str(path), "--rtl", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)["projects"][0]
    assert summary["rtl"]["roots"] == 2
    assert summary["rtl"]["status"] == summary["formal"] == "PROVED"


def test_an_unsat_file_for_an_unrelated_circuit_is_not_a_proof(release):
    folder = release / "formal"
    (folder / "proof.smt2").write_bytes(b"(assert false)\n(check-sat)\n")
    proof = verify._read(folder / "equivalence.json")
    proof["miter_sha256"] = verify._hash(folder / "proof.smt2")
    save(folder / "equivalence.json", proof)
    r = verify._read(release / "report.json")
    r["formal"] = proof
    save(release / "report.json", r)
    with pytest.raises(ValueError, match="saved SMT miter differs"):
        verify.verify(release)


@pytest.mark.parametrize(
    "fault",
    [
        "timing",
        "paths",
        "wrong_skew",
        "pad_summary",
        "missing_seal",
        "running_seal",
        "missing_receipt",
    ],
)
def test_published_receipt_requires_fresh_recomputation_of_every_bound_check(
    release, fault
):
    if not (release / "closure.json").is_file():
        pytest.skip("optional frozen receipt")
    r = verify._read(release / "report.json")
    if fault == "timing":
        r["core"]["delay_rt"] = r["delay_rt"] = 1
        r["settle_gt"] = 6
    if fault == "paths":
        r["critical_path"] = []
    if fault == "wrong_skew":
        r["clock_skew_rt"] = 37
    if fault == "pad_summary":
        r["pads"] = {"status": "FAIL", "contacts": 0}
    if fault == "missing_seal":
        (release / "signoff.json").unlink()
    if fault == "missing_receipt":
        (release / "closure.json").unlink()
    if fault == "running_seal":
        receipt = verify._read(release / "closure.json")
        receipt.update(status="LAYOUT_PROVED", game="RUNNING")
        save(release / "closure.json", receipt)
    save(release / "report.json", r)
    with pytest.raises(ValueError):
        verify.verify(release)


def test_during_publication_only_internal_certification_can_consume_the_pending_receipt(
    release,
):
    from rededa import closure

    if not (release / "signoff.json").exists():
        pytest.skip("optional frozen receipt")
    contract = verify._read(release / "signoff.json")
    report = verify._read(release / "report.json")
    save(release / "report.json", {**report, "game": {"status": "RUNNING"}})
    pending = closure.publish(release, contract)
    assert pending["game"] == "RUNNING" and pending["status"] == "LAYOUT_PROVED"
    save(release / "report.json", report)
    with pytest.raises(ValueError, match="unverified closure receipt"):
        verify.verify(release)
    result = closure.certify(release)
    assert result["status"] == "CLOSED"
    assert verify.verify(release)["closure"] == "CLOSED"


def test_legacy_release_recomputes_physical_timing_without_an_aggregate_receipt(
    release,
):
    if "source_manifest_sha256" in verify._read(release / "report.json")["formal"]:
        pytest.skip("this release has the new mandatory source manifest")
    for name in ("closure.json", "signoff.json", "floorplan.json"):
        (release / name).unlink(missing_ok=True)
    result = verify.verify(release)
    assert result["closure"] == "LEGACY_UNSEALED"
    assert not (release / "floorplan.json").exists()
    r = verify._read(release / "report.json")
    r["delay_rt"] = r["core"]["delay_rt"] = 1
    save(release / "report.json", r)
    with pytest.raises(ValueError, match="timing"):
        verify.verify(release)
