"""Signoff is a property of one bound layout and its observed world."""

import shutil
import zipfile
from pathlib import Path

import pytest

from rededa import closure, qualify, weave
from rededa.export import dump

HERE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def proof(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys is needed for an independent golden model")
    dst = tmp_path_factory.mktemp("signoff")
    weave.main(
        [
            str(HERE / "examples/full_adder.sv"),
            "--out",
            str(dst),
            "--frontend",
            "slang",
            "--offline",
            "--effort",
            "fast",
        ]
    )
    return dst


def test_offline_does_not_qualify_game(proof):
    result = closure.certify(proof)
    assert result["game"] == "NOT_RUN" and result["status"] == "LAYOUT_PROVED"
    assert result["formal"]["checked_bits"] == 2
    assert result["drc"] == result["lvs"] == result["timing"]["status"] == "PASS"
    assert result["pads"]["contacts"] == 5
    assert result["timing"]["sample_slack_gt"] >= 12
    floor = qualify.read(proof / "floorplan.json")
    assert floor["die"] == result["die"] and floor["core"] == result["core"]
    assert len(floor["pins"]) == 5
    assert (proof / "macro.html").stat().st_size > 10000
    assert not list(proof.glob("*.zip"))
    labels = qualify.read(proof / "showcase.json")["annotations"]
    assert {"DIE", "CORE"} <= {item["lines"][0] for item in labels}


@pytest.mark.parametrize(
    "mutation",
    [
        "pins",
        "proof",
        "layout",
        "floorplan",
        "test",
        "rtl",
        "miter",
        "order",
        "recipe",
        "source",
        "timing",
        "materials",
        "closure",
        "schedule",
    ],
)
def test_wrong_implementation_cannot_launch_java(
    proof, tmp_path, monkeypatch, mutation
):
    out = tmp_path / "copy"
    shutil.copytree(proof, out)

    def change(file, func):
        path = out / file
        d = qualify.read(path)
        func(d)
        dump(path, d)

    if mutation == "pins":
        change("pin-map.json", lambda d: d["pins"][0]["contact"].__setitem__(2, 100))
    elif mutation == "proof":
        change("formal/equivalence.json", lambda d: d.update(status="UNKNOWN"))
    elif mutation == "layout":
        change("layout.json", lambda d: d["blocks"].pop())
    elif mutation == "floorplan":
        change("floorplan.json", lambda d: d["core"]["low"].__setitem__(0, -9999))
    elif mutation == "test":
        (out / "test.txt").write_text("wait 1\n")
    elif mutation == "rtl":
        (out / "input.sv").write_text("module full_adder; endmodule")
    elif mutation == "miter":
        (out / "formal/proof.smt2").write_text("(assert true)")
    elif mutation == "order":
        p = out / "place.mcfunction"
        lines = p.read_text(encoding="utf8").splitlines()
        lines[-2:] = lines[-2:][::-1]
        p.write_text("\n".join(lines) + "\n", encoding="utf8")
    elif mutation == "recipe":
        change("recipe.json", lambda d: d.update(parameters={"UNDECLARED": 3}))
    elif mutation == "source":
        change("lab.json", lambda d: d.update(failFast=False))
    elif mutation == "timing":
        change("report.json", lambda d: d.update(period_gt=1))
    elif mutation == "materials":
        change("report.json", lambda d: d["materials"].update(redstone_wire=123))
    elif mutation == "closure":
        change("signoff.json", lambda d: d.update(samples_per_load=10**6))
    elif mutation == "schedule":
        change("process.json", lambda d: d.update(clock_guard_gt=400000))

    def blocked(*args, **kw):
        raise AssertionError("invalid plan reached the client")

    monkeypatch.setattr(qualify, "run_lab", blocked)
    with pytest.raises(ValueError):
        weave.release(out)
    assert not list(out.glob("*.zip"))


def test_local_install_is_verified_and_non_overwriting(tmp_path, monkeypatch):
    saves = tmp_path / "saves"
    saves.mkdir()
    monkeypatch.setattr(qualify.runtime, "saves", lambda: saves)
    report = {"top": "test", "game": {"lab": "abc"}}
    path = tmp_path / "test.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("RedstoneEDA-II-test/level.dat", b"fresh")
    sha = closure.digest(path)
    with pytest.raises(ValueError, match="changed"):
        qualify.install_archive(tmp_path, report, "0" * 64)
    assert not list(saves.iterdir())
    p = Path(qualify.install_archive(tmp_path, report, sha))
    level = p / "level.dat"
    assert level.read_bytes() == b"fresh"
    level.write_bytes(b"owned")
    with pytest.raises(ValueError, match="already exists"):
        qualify.install_archive(tmp_path, report, sha)
    assert level.read_bytes() == b"owned"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("RedstoneEDA-II-test/../other", b"no")
    with pytest.raises(ValueError, match="unrecognized"):
        qualify.install_archive(tmp_path, report, closure.digest(path))
    assert not (saves / "other").exists()


@pytest.mark.parametrize(
    "name", ["sweep", "pixel_count", "micro8", "scratchpad", "bank_array"]
)
def test_integrated_result_when_present(name):
    folder = HERE / "build/v2" / name
    file = folder / "closure.json"
    if not file.exists() or qualify.read(file).get("status") != "CLOSED":
        pytest.skip("released world not present")
    item = qualify.read(file)
    r = qualify.read(folder / "report.json")
    assert item["formal"]["checked_bits"] == r["registers"] + r["pads"]["outputs"]
    assert item["pads"]["contacts"] == r["pads"]["contacts"]
    assert not item["pads"]["nc"]
    assert item["archive_sha256"] == closure.digest(folder / (r["top"] + ".zip"))
    assert item["memory_coverage"]["mode"] == "game"
    assert item["cold_reload"]["writes"] == 0
    if item["timing"]["clock_model"] == "sample_commit":
        assert item["timing"]["min_commit_setup_rt"] >= 6
        if item["clock"]:
            assert item["clock"]["commit_skew_gt"] == 0
            assert item["clock"]["phase_gap_gt"] > 0


def test_rail_sensor_description_binds_to_the_actual_comparator(tmp_path):
    if not shutil.which("yosys"):
        pytest.skip("Yosys required for a physical rail fixture")
    src = tmp_path / "rail.sv"
    src.write_text("module rail(input a,output y); assign y=a; endmodule\n")
    out = tmp_path / "project"
    weave.main(
        [
            str(src),
            "--out",
            str(out),
            "--bare",
            "--offline",
            "--io",
            "rail",
            "--topology",
            "matrix",
            "--mapper",
            "factor",
            "--effort",
            "fast",
        ]
    )
    assert closure.preflight(out)["lvs"] == "PASS"
    data = qualify.read(out / "layout.json")
    data["events"][0]["receiver"][2] += 1
    dump(out / "layout.json", data)
    with pytest.raises(ValueError, match="rail receiver"):
        closure.preflight(out)


def test_preflight_structurally_binds_smt_to_extracted_equations(proof, tmp_path):
    out = shutil.copytree(proof, tmp_path / "wrong-query")
    query = out / "formal/proof.smt2"
    query.write_bytes(b"(assert false)\n(check-sat)\n")
    summary = qualify.read(out / "report.json")
    summary["formal"]["miter_sha256"] = closure.digest(query)
    dump(out / "report.json", summary)
    dump(out / "formal/equivalence.json", summary["formal"])
    with pytest.raises(ValueError, match="SMT miter differs"):
        closure.preflight(out)
