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


def _observation(name, verdict, *, file="device.zip", before="b", after="d", receipt="7"):
    devices = dict(bare=dict(signoff_sha256="a"*64, archive_sha256=before*64),
                   package=dict(signoff_sha256="c"*64, archive_sha256=after*64))
    trial = dict(status=verdict, header="f"*64, receipt_sha256=receipt*64)
    return dict(trials={"packaging": trial}, kit="campaign", name=name, devices=devices,
                default=True, product=dict(file=file, sha256="1"*64), top="demo", role="medium",
                family="microcontroller", grade=verdict, aliases=[])


def test_one_product_retains_all_grades_aliases_and_signed_receipts():
    old = _observation("early", "REDESIGN")
    old["aliases"].append(dict(kit="archives", name="repeat"))
    fresh = _observation("later", "PASS", receipt="8")
    extra = _observation("new-release", "REDESIGN", file="other.zip", after="e")
    only_evidence = dict(old, default=False, name="unsupported")
    del only_evidence["product"]
    (first, rows), (second, others) = package._bundles([old, fresh, extra, only_evidence])
    assert rows == [old, fresh] and others == [extra]
    assert first["grade"] is None and first["grades"] == ["PASS", "REDESIGN"]
    assert second["grade"] == "REDESIGN"
    assert first["boards"]["packaged"]["archive"] != second["boards"]["packaged"]["archive"]
    decisions = first["observations"]
    assert [(r["name"], r["grade"]) for r in decisions] == [("early", "REDESIGN"), ("later", "PASS")]
    assert decisions[0]["aliases"] == old["aliases"]
    assert [r["trials"]["packaging"]["receipt_sha256"] for r in decisions] == ["7"*64, "8"*64]
    assert json.loads(json.dumps(first)) == first


@pytest.mark.parametrize("change", [dict(before="e"), dict(after="f"), dict(file="duplicate.zip")])
def test_inventory_forbids_combining_unrelated_archives_or_doubling_a_world_pair(change):
    a = _observation("first", "REDESIGN")
    b = _observation("second", "PASS", **change)
    with pytest.raises(ValueError, match="product"):
        list(package._bundles([a, b]))


@pytest.mark.parametrize("large", [False, True])
def test_product_hashes_belong_to_the_actual_paired_worlds_and_pin_guide(tmp_path, large):
    from hashlib import sha256
    from math import prod

    from rededa.export import construction, profiles
    from tools.hybrid4 import product

    def info(data):
        return dict(bytes=len(data), sha256=sha256(data).hexdigest())

    def payload(data):
        return json.dumps(data, ensure_ascii=False).encode()

    low, dims = [0, 64, 0], [49 if large else 2, 1, 2]
    high = [p + n - 1 for p, n in zip(low, dims, strict=True)]
    loading = construction.loading(low, dims)
    target = profiles.target("26.4")
    pins = [{"name": "clk", "kind": "clock", "contact": low}]
    baseline = dict(format="minechip/two-worlds-1", base=io.BASE, status="CLOSED", java="26.4", frame=1,
                    top="fixture", y=64, pins=1)
    files = {}
    devices = {}
    bindings = {}
    for role, key in (("bare", "bare"), ("packaged", "package")):
        def store(name, data):
            files[role + "/" + name] = data
            return info(data)["sha256"]

        physical = dict(blocks=2 + int(key == "package"), size=dims, volume=prod(dims))
        pads = dict(status="PASS", contacts=1)
        layout = io.sha([role, "layout"])
        bound = {"pin-map.json": store("receipts/pin-map.json", payload(dict(**pads, pins=pins))),
                 "layout.json": layout}
        for filename in ("program.hex", "boot.S", "boot.lst"):
            name = "firmware/" + filename
            bound[name] = store(name, b"01\n02\n" if filename == "program.hex" else filename.encode())
        image = bound["firmware/program.hex"]
        graph = io.sha([role, "graph"])
        rtl = io.sha("rtl")
        signed = dict(**physical, top="fixture", die=dict(low=low, high=high), bindings=bound,
                      pads=pads, physical_graph_sha256=graph, drc="PASS", lvs="PASS",
                      timing={"status": "PASS"}, formal=dict(status="PROVED", checked_bits=1, rtl_sha256=rtl),
                      program_rom=dict(status="PASS", depth=2, width=8, program_sha256=image))
        if key == "package":
            parent = devices["bare"]
            signed["io_package"] = dict(
                audit=dict(status="PASS"), frame_blocks=1,
                parent_layout_sha256=parent["layout_sha256"],
                parent_signoff_sha256=parent["signoff_sha256"],
                parent_graph_sha256=parent["physical_graph_sha256"])
        proof = store("receipts/signoff.json", payload(signed))
        world = store("world/fixture.zip", b"fixture of " + role.encode())
        snapshot = io.sha([role, "snapshot"])
        sealed = {k: v for k, v in signed.items() if k != "bindings"}
        sealed.update(format="rededa/closure-1", status="CLOSED", loads=2, game="PASS",
                      archive_sha256=world, signoff_sha256=proof, snapshot_sha256=snapshot,
                      program_readback=dict(width=8, word_count=2, hex_sha256=image,
                                            firmware_hex_sha256=image,
                                            assembly_sha256=bound["firmware/boot.S"]))
        closure = store("receipts/closure.json", payload(sealed))
        bindings[role] = dict(**physical, signoff=proof, archive=world, loaded=1, period_gt=None,
                              placement=loading["chunks"])
        board = dict(**physical, base=io.BASE, top="fixture", status="CLOSED", loads=2, pin_y=[64],
                     io_contacts=1, chunks=1, signoff_sha256=proof, closure_sha256=closure,
                     archive_sha256=world, snapshot_sha256=snapshot, image_sha256=image,
                     layout_sha256=layout, physical_graph_sha256=graph, checked_bits=1, rtl_sha256=rtl)
        release = store("receipts/release.json", payload(dict(status="CLOSED", clean=True, board=board)))
        devices[key] = dict(**board, release_sha256=release)

        def asset(name, contents):
            store("exports/" + name, contents)
            return dict(name=name, **info(contents))

        assets = {"litematic": asset("fixture.litematic", b"lit:" + role.encode()),
                  "nbt": asset("fixture.nbt", b"nbt:" + role.encode())}
        if large:
            assets["parts"] = dict(**asset("fixture-structures.zip", b"parts"), max_axis=48, count=2)
            assets["datapack"] = dict(**asset("fixture-datapack.zip", b"pack"), count=2,
                                      command="/function minechip:fixture/assemble")
        record = dict(format="minechip/implementation-1", status="PASS", top="fixture",
                      data_version=target.data_version, target=target.describe(), origin="minimum-xyz",
                      source_layout_sha256=layout, size=dims, blocks=physical["blocks"], low=low, high=high,
                      state="parked-layout", rotation=0, replacements={}, construction=loading, files=assets,
                      materials=dict(blocks={"glass": physical["blocks"]}, ingredients={"glass": 1}),
                      ports=dict(inputs={"clk": [0, 0, 0]}, outputs={}, program_rom=dict(program_sha256=image)))
        record["guide"] = asset("construction.txt", construction.guide(record))
        store("exports/implementation.json", payload(record))
    files["pads/index.html"] = b"guide"
    files["pads/contacts.json"] = json.dumps(
        dict(contacts=pins, signoff=bindings["packaged"]["signoff"],
             html_sha256=info(files["pads/index.html"])["sha256"])).encode()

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

    path, pair = build("good", files)
    assert set(package._product(path, pair)) == {"pads/index.html", "pads/contacts.json"}
    historical = dict(pair)
    del historical["pins"]
    assert set(package._product(path, historical, pair)) == {"pads/index.html", "pads/contacts.json"}
    # Both release receipts have to match one observation. Looking each side
    # up independently would accept a pair that was never qualified together.
    alternatives = []
    for key in ("bare", "package"):
        other = {**devices, key: dict(devices[key], release_sha256="0"*64)}
        alternatives.append(dict(pair, devices=other))
    with pytest.raises(ValueError, match="both product release receipts"):
        package._product(path, *alternatives)
    assert package._product(path, *alternatives, pair)["pads/index.html"] == b"guide"
    with pytest.raises(ValueError, match="unbound product pin guide"):
        package._product(path, pair, dict(pair, pins=[{"name": "different"}]))
    with pytest.raises(ValueError, match="incomplete product guide"):
        package._product(path, pair, dict(pair, views={"xz": "unpublished"}))
    with pytest.raises(ValueError, match="construction pairing"):
        package._product(path, pair, dict(pair, y=63))
    for role in ("bare", "package"):
        substituted = {**devices, role: dict(devices[role], archive_sha256="e"*64)}
        with pytest.raises(ValueError, match="worlds differ"):
            package._product(path, pair, dict(pair, devices=substituted))
    for j, member in enumerate(("bare/world/fixture.zip", "packaged/receipts/signoff.json")):
        damaged = {**files, member: b"substituted"}
        with pytest.raises(ValueError, match="worlds differ"):
            package._product(*build(f"bad-{j}", damaged))
    for j, member in enumerate(("bare/receipts/pin-map.json", "packaged/receipts/closure.json",
                                "bare/receipts/release.json", "packaged/exports/fixture.litematic",
                                "bare/exports/fixture.nbt", "packaged/exports/construction.txt",
                                "bare/firmware/program.hex", "packaged/firmware/boot.S",
                                "bare/firmware/boot.lst", "pads/index.html")):
        # The outer manifest, ZIP CRCs, byte sizes and external digest are all
        # updated. Only the independent, embedded receipts expose the change.
        damaged = {**files, member: b"substituted"}
        with pytest.raises(ValueError, match="unbound|release receipts|HTML digest"):
            package._product(*build(f"replace-{j}", damaged))
    required = ["bare/receipts/closure.json", "packaged/exports/implementation.json",
                "bare/firmware/program.hex", "bare/exports/fixture.nbt"]
    if large:
        required.extend(["packaged/exports/fixture-datapack.zip", "bare/exports/fixture-structures.zip"])
    for j, member in enumerate(required):
        with pytest.raises(ValueError, match="missing product member"):
            package._product(*build(f"omit-{j}", {k: v for k, v in files.items() if k != member}))
    key = "packaged/exports/implementation.json"
    implementation = json.loads(files[key])
    for j, altered in enumerate([dict(implementation, source_layout_sha256="0"*64),
                                 dict(implementation, rotation=90),
                                 dict(implementation, ports=dict(implementation["ports"], inputs={}))]):
        with pytest.raises(ValueError, match="export geometry|export terminals"):
            package._product(*build(f"changed-{j}", {**files, key: payload(altered)}))
    original = tmp_path / "original"
    original.mkdir()
    for name in ("closure.json", "signoff.json"):
        (original / name).write_bytes(files["bare/receipts/" + name])
    (original / "pin-map.json").write_bytes(b"different pin table")
    (original / "result.json").write_bytes(files["bare/receipts/release.json"])
    (original / "layout.json").write_bytes(b'["bare","layout"]')
    with pytest.raises(ValueError, match="pin map differs"):
        product._product(original, original, False)
    del files["pads/index.html"]
    with pytest.raises(ValueError, match="incomplete product guide"):
        package._product(*build("missing", files))
