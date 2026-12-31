"""Local, small fixtures for the ZIP64 handoff, without a live game."""

import json
from zipfile import ZipFile

import pytest

from tools.hybrid4 import delivery_set as package, lab_io as io
from tools.weave3_micro.meter import digest


def test_streamed_and_embedded_members_are_independently_checked(tmp_path):
    archive = tmp_path / "trial.zip"
    entries = {}
    src = tmp_path / "program.bin"
    src.write_bytes(bytes(range(256))*128)
    with ZipFile(archive, "x") as z:
        package._copy(z, entries, "proof/sw.bin", src, digest(src))
        package._copy(z, entries, "README.txt", b"ready")
        for bad in ("../escape", "readme.TXT", "proof/Sw.bin", "inventory.json", "con.txt"):
            with pytest.raises(ValueError):
                package._copy(z, entries, bad, b"missing")
        meta = dict(format=package.FORMAT, baseline=io.BASE, files=entries)
        z.writestr(package._item(package.INDEX), json.dumps(meta))
    original = digest(archive)
    assert package.verify(archive, original) == meta
    with ZipFile(archive, "a") as z:
        z.writestr("one-more", "different")
    with pytest.raises(ValueError, match="different delivery"):
        package.verify(archive, original)
    with pytest.raises(ValueError, match="wrong release"):
        package.verify(archive, digest(archive))


def test_inventory_cannot_substitute_another_product(tmp_path):
    file = tmp_path / "transfer.zip"
    inputs = {}
    with ZipFile(file, "x") as z:
        package._copy(z, inputs, "products/model.zip", b"actual world data")
        item = inputs["products/model.zip"]
        item["sha256"] = "0"*64
        z.writestr(package.INDEX, json.dumps(dict(format=package.FORMAT, baseline=io.BASE, files=inputs)))
    with pytest.raises(ValueError, match="altered release"):
        package.verify(file, digest(file))


def test_linked_checks_require_one_checkout_not_a_mixture(tmp_path):
    home = tmp_path / "player"
    home.mkdir()
    data = {"commit": "1"*40, "base": io.BASE, "status": "PASS", "pytest": {"passed": 25}}
    io.freeze(tmp_path / "result.json", data, False)
    trial = dict(protocol="repository-gates", status="PASS", path="proof",
                 sha256=digest(tmp_path / "result.json"))
    with ZipFile(tmp_path / "report.zip", "x") as z:
        z.write(tmp_path / "result.json", "proof/result.json")
        z.writestr("trials.json", json.dumps(dict(trials={"ci": trial})))
    volume = dict(file="report.zip", commit=data["commit"])
    assert package._gates(home, dict(archives={"ci": volume}))["pytest"] == data["pytest"]
    with pytest.raises(ValueError, match="snapshot"):
        package._gates(home, dict(archives={"ci": dict(volume, commit="2"*40)}))
    with pytest.raises(ValueError, match="single final"):
        package._gates(home, dict(archives={"ci": volume, "extra": volume}))

def test_product_hashes_belong_to_the_actual_paired_worlds_and_pin_guide(tmp_path):
    from hashlib import sha256

    def info(data):
        return dict(bytes=len(data), sha256=sha256(data).hexdigest())

    pins = [{"name": "clk"}]
    baseline = dict(format="minechip/two-worlds-1", base=io.BASE, status="CLOSED",
                    top="fixture", y=64, pins=1)
    files = {}
    devices = {}
    bindings = {}
    for role, key in (("bare", "bare"), ("packaged", "package")):
        proof = files[role + "/receipts/signoff.json"] = json.dumps({"role": role}).encode()
        world = files[role + "/world/fixture.zip"] = b"fixture of " + role.encode()
        bindings[role] = dict(signoff=info(proof)["sha256"], archive=info(world)["sha256"])
        devices[key] = dict(signoff_sha256=bindings[role]["signoff"],
                            archive_sha256=bindings[role]["archive"])
    files["pads/index.html"] = b"guide"
    files["pads/contacts.json"] = json.dumps(
        dict(contacts=pins, signoff=bindings["packaged"]["signoff"])).encode()

    def build(name, raw):
        file = tmp_path / (name + ".zip")
        header = dict(**baseline, boards=bindings, files={k: info(v) for k, v in raw.items()})
        with ZipFile(file, "x") as z:
            z.writestr("README.txt", "kit")
            z.writestr("manifest.json", json.dumps(header))
            for k, v in raw.items():
                z.writestr(k, v)
        record = dict(boards=bindings, bytes=file.stat().st_size, sha256=digest(file))
        io.freeze(file.with_suffix(".sha256.json"), record, False)
        return file, dict(devices=devices, product=record, top="fixture", contacts=1, y=64,
                          pins=pins, views={})

    assert set(package._product(*build("good", files))) == {"pads/index.html", "pads/contacts.json"}
    for j, member in enumerate(("bare/world/fixture.zip", "packaged/receipts/signoff.json")):
        damaged = {**files, member: b"substituted"}
        with pytest.raises(ValueError, match="worlds differ"):
            package._product(*build(f"bad-{j}", damaged))
    del files["pads/index.html"]
    with pytest.raises(ValueError, match="incomplete product guide"):
        package._product(*build("missing", files))
