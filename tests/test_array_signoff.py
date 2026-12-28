"""Exercise the public signoff path, including word arrays outside P&R search."""

import json
from pathlib import Path
import shutil

import pytest
from rededa import closure, lvs, padcheck, qualify, rom, sram, studio, weave
from rededa.export import dump

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")


def audit(out):
    layout = qualify.read(out / "layout.json")
    report = qualify.read(out / "report.json")
    frozen = qualify.read(out / "signoff.json")
    pins = qualify.read(out / "pin-map.json")
    assert frozen["bindings"]["pin-map.json"] == closure.digest(out / "pin-map.json")
    actual = padcheck.verify(layout, lvs.extract(layout))
    assert pins == json.loads(json.dumps(actual))
    assert (
        report["pads"]
        == frozen["pads"]
        == {k: v for k, v in pins.items() if k != "pins"}
    )
    assert len(pins["pins"]) == len(layout["pads"]) == pins["contacts"]
    assert all(p["drivers"] for p in pins["pins"] if p["kind"] == "output")
    assert all(
        p["loads"] for p in pins["pins"] if p["connection"] in ("connected", "control")
    )
    assert frozen["formal"]["status"] == "PROVED"
    assert frozen["drc"] == frozen["lvs"] == frozen["pads"]["status"] == "PASS"
    return pins


@pytest.mark.parametrize(
    "name,contacts,bits",
    [("sram_16x8", 22, 136), ("sram_32x8", 23, 264), ("display64", 38, 32)],
)
def test_studio_standalone_arrays_can_be_released(
    tmp_path, monkeypatch, name, contacts, bits
):
    """Compile the actual stock template with the GUI's exact default flags."""
    w = studio.Workspace(tmp_path)
    try:
        for relative in studio.TEMPLATES:
            if Path(relative).name == name:
                src = Path("examples") / (relative + ".sv")
                (tmp_path / src).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / src, tmp_path / src)
        (template,) = w.templates()
        top, source, opt = studio.validate(
            {k: v for k, v in template.items() if k != "id"}
        )
        assert top == name
        work = tmp_path / "build/array"
        work.mkdir()
        (work / "source.sv").write_text(source, encoding="utf-8")
        monkeypatch.chdir(work)
        weave.main(studio.project_args(name, opt))
        result = closure.certify(work)
        assert result["status"] == "LAYOUT_PROVED" and result["game"] == "NOT_RUN"
        assert result["formal"]["checked_bits"] == bits
        pins = audit(work)
        assert pins["contacts"] == contacts and not pins["nc"]
        # Missing export or summary must still fail. Neither error can launch Java.
        original = work / "pin-map.json"
        original.unlink()
        with pytest.raises(ValueError, match="pad report"):
            closure.gate(work)
        dump(original, pins)
        assert closure.gate(work)["top"] == name
        report = qualify.read(work / "report.json")
        del report["pads"]
        dump(work / "report.json", report)
        with pytest.raises(ValueError, match="pad summary"):
            closure.gate(work)
    finally:
        w.close()


@pytest.mark.parametrize("kind", ["rom", "sram"])
def test_generated_array_export_and_socket_corruption(tmp_path, kind):
    """Also protect arrays made from literal words, including bare builds."""
    if kind == "rom":
        rom.build([2, 1, 5, 6, 3], 3, tmp_path, display=False)
    else:
        sram.build(4, 4, tmp_path, display=False)
    result = closure.certify(tmp_path)
    assert result["status"] == "LAYOUT_PROVED"
    pins = audit(tmp_path)
    pins["pins"][0]["socket"][2] += 1
    dump(tmp_path / "pin-map.json", pins)
    with pytest.raises(ValueError, match="pad report"):
        closure.gate(tmp_path)
