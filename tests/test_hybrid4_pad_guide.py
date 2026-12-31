"""A connector guide must follow the signed package, including its real scan origin."""

import json

import pytest

from tools.hybrid4 import pad_guide as guide


def fixture(root, *, alias=False, mixed=False):
    contacts = [[10, 77, -5], [14, 77, 6]]
    if alias:
        contacts[1] = contacts[0]
    if mixed:
        contacts[1][1] -= 1
    rows = [dict(name=name, kind=kind, contact=p) for name, kind, p in
            zip(("<input>", "q"), ("input", "output"), contacts, strict=True)]
    pins = dict(status="PASS", contacts=2, pins=rows)
    paths = [dict(kind=r["kind"], name=r["name"], delay_rt=3, delta_rt=-2) for r in rows]
    case = dict(audit=dict(status="PASS", paths=paths, pad_y=77, contacts=2, rom_contacts=12),
                bare=dict(blocks=16), finished=dict(blocks=22), frame_blocks=3,
                service_window=dict(axis=0, plane=14, start=-5, end=6))
    hashes = {}
    for name, data in (("io-package.json", case), ("pin-map.json", pins)):
        p = root / name
        p.write_text(json.dumps(data), encoding="utf8")
        hashes[name] = guide.digest(p)
    payload = dict(top="example", io_package=case, size=[5, 18, 12],
                   die=dict(low=[10,60,-5], high=[14,77,6]),
                   core=dict(low=[10,60,-5], high=[14,76,6]))
    signed = root / "signoff.json"
    signed.write_text(json.dumps(dict(payload, bindings=hashes)), encoding="utf8")
    closure = dict(payload, status="CLOSED", loads=2, game="PASS",
                   signoff_sha256=guide.digest(signed))
    (root / "closure.json").write_text(json.dumps(closure), encoding="utf8")


def test_header_binds_negative_origin_and_labels(tmp_path):
    fixture(tmp_path)
    out = tmp_path / "guide"
    data = guide.make(out, tmp_path)
    assert data["contacts"][1]["local"] == [4, 17, 11]
    assert data == guide.make(out)
    page = (out / "index.html").read_text(encoding="utf8")
    assert "<input>" not in page and "&lt;input&gt;" in page
    assert "M4.5,0.5V11.5" in page
    (out / "index.html").write_text(page.replace("77", "78"), encoding="utf8")
    with pytest.raises(ValueError, match="pin guide"):
        guide.make(out)


@pytest.mark.parametrize("fault", ["mixed", "alias"])
def test_wrong_face_refused(tmp_path, fault):
    fixture(tmp_path, **{fault: True})
    with pytest.raises(ValueError, match="pad"):
        guide.make(tmp_path / "guide", tmp_path)
