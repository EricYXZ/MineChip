"""Bind a two-world construction archive to a single reviewed release pair.

Only members of the supplied ZIP and the independently reviewed evidence
are used. Physical import of each construction format happens at collection.
Here the embedded manifests, sealed coordinates and exact artifact copies
are checked again after transport, with no access to the original project.
"""

from __future__ import annotations

from hashlib import file_digest, sha256
import json
from math import prod

from rededa.export import construction, profiles
from tools.weave3_micro.meter import require
from . import evidence_kit as kit, lab_io as io

SIDES = (("bare", "bare"), ("packaged", "package"))
FIRMWARE = ("firmware/program.hex", "firmware/boot.S", "firmware/boot.lst")


def observation(header, rows):
    """Both releases must be from the same observation, including for aliases."""
    receipts = tuple(header["files"].get(side + "/receipts/release.json", {}).get("sha256")
                     for side, _ in SIDES)
    for row in rows:
        if all(receipts) and receipts == tuple(row["devices"][role].get("release_sha256")
                                               for _, role in SIDES):
            return row
    raise ValueError("no reviewed observation contains both product release receipts")


def _ports(pins, signed, ports, board):
    low, high = signed["die"]["low"], signed["die"]["high"]
    require(pins["status"] == "PASS"
            and pins["contacts"] == len(pins["pins"]) == board["io_contacts"]
            and signed["pads"] == {k: v for k, v in pins.items() if k != "pins"},
            "different signed pad population")
    expected = {"inputs": {}, "outputs": {}}
    seen = set()
    for pin in pins["pins"]:
        point = tuple(pin["contact"])
        require(len(point) == 3 and point not in seen
                and all(a <= b <= c for a, b, c in zip(low, point, high, strict=True)),
                "duplicate or exterior product terminal")
        seen.add(point)
        local = [v - origin for v, origin in zip(point, low, strict=True)]
        kind = pin["kind"]
        if kind == "run":
            require("run" not in expected, "duplicate RUN terminal")
            expected["run"] = local
        else:
            require(kind in ("input", "clock", "output"), "unknown terminal function")
            table = expected["outputs" if kind == "output" else "inputs"]
            require(pin["name"] not in table, "duplicate terminal name")
            table[pin["name"]] = local
    require(sorted({p[1] for p in seen}) == board["pin_y"]
            and {k: ports[k] for k in ("inputs", "outputs", "run") if k in ports} == expected,
            "export terminals differ from the signed pin map")


def _exports(record, signed, board, package, pins, member):
    top, dims = board["top"], board["size"]
    profile = profiles.target("26.4")
    require(record["format"] == "minechip/implementation-1" and record["status"] == "PASS"
            and record["top"] == top and record["source_layout_sha256"] == board["layout_sha256"]
            and record["target"] == profile.describe() and record["data_version"] == profile.data_version
            and record["rotation"] == 0 and record["replacements"] == {}
            and record["state"] in {"construction", "parked-world", "parked-layout"}
            and record["origin"] == "minimum-xyz"
            and record["blocks"] == board["blocks"] and record["size"] == dims
            and record["low"] == signed["die"]["low"] and record["high"] == signed["die"]["high"]
            and [b - a + 1 for a, b in zip(record["low"], record["high"], strict=True)] == dims
            and len(dims) == 3 and min(dims) > 0 and prod(dims) == board["volume"],
            "different export geometry, layout or target")
    _ports(pins, signed, record["ports"], board)
    cost, placement = record["materials"]["blocks"], record["construction"]
    require(sum(cost.values()) == board["blocks"]
            and all(type(v) is int and v > 0 for v in cost.values())
            and ("census" not in board or cost == board["census"]["materials"])
            and placement == construction.loading(placement["origin"], dims)
            and placement["chunks"] == package["placement"], "wrong placement or materials")
    names = {"litematic": top + ".litematic", "nbt": top.lower() + ".nbt"}
    artifacts = record["files"]
    if max(dims) > 48:
        names.update(parts=top.lower() + "-structures.zip", datapack=top.lower() + "-datapack.zip")
        require(set(artifacts) == set(names) and artifacts["parts"]["max_axis"] == 48
                and artifacts["parts"]["count"] == artifacts["datapack"]["count"] > 0
                and artifacts["datapack"]["command"] == "/function " + construction.function_name(top),
                "wrong or missing split structure bundle")
    require(set(artifacts) == set(names), "incorrect implementation format set")
    for key, name in {**names, "guide": "construction.txt"}.items():
        item = record["guide"] if key == "guide" else artifacts[key]
        require(item["name"] == name and item["bytes"] > 0, "renamed or empty construction asset")
        member("exports/" + name, item["sha256"], size=item["bytes"])
    require(sha256(construction.guide(record)).hexdigest() == record["guide"]["sha256"],
            "wrong construction instructions")


def _image(pair, role, signed, seal, board, ports, member):
    bindings = signed["bindings"]
    for key in FIRMWARE:
        if key in bindings:
            member(key, bindings[key])
    image = bindings.get("firmware/program.hex")
    if image is None:
        require("program_rom" not in signed and "program_rom" not in ports
                and "image_sha256" not in board, "missing signed firmware image")
        return
    rom = signed["program_rom"]
    decoded = seal["program_readback"]
    require(rom["status"] == "PASS" and rom["program_sha256"] == image
            == decoded["hex_sha256"] == ports["program_rom"]["program_sha256"]
            and decoded["firmware_hex_sha256"] == image
            and decoded["assembly_sha256"] == bindings.get("firmware/boot.S")
            and ("firmware/program.bin" not in bindings
                 or decoded["binary_sha256"] == bindings["firmware/program.bin"])
            and board.get("image_sha256", image) == image
            and decoded["word_count"] == rom["depth"] and decoded["width"] == rom["width"],
            "program in export differs from the signed readback")
    if "rom" in pair:
        original = pair["rom"][role]
        geometry = ports["program_rom"]
        require(original["master"] == board["archive_sha256"]
                and original["depth"] == rom["depth"] and original["width"] == rom["width"],
                "wrong program master")
        contacts = [[v["row"], v["bit"], v["role"],
                     *(n + a for n, a in zip(v["position"], signed["die"]["low"], strict=True))]
                    for v in geometry["contacts"]]
        require(contacts == [s[:6] for s in original["sites"]],
                "exported programming coordinates differ from observed contacts")


def _side(z, header, pair, label, role):
    prefix = label + "/"
    wanted = set()
    files = header["files"]

    def member(name, expected=None, *, size=None):
        key = prefix + name
        require(key in files, f"missing product member {key}")
        wanted.add(key)
        item = files[key]
        require((expected is None or item["sha256"] == expected)
                and (size is None or item["bytes"] == size), f"unbound product member {key}")
        if name.endswith(".json"):
            return json.loads(z.read(key))

    reviewed = pair["devices"][role]
    release = member("receipts/release.json", reviewed["release_sha256"])
    board = release["board"]
    signed = member("receipts/signoff.json", reviewed["signoff_sha256"])
    seal = member("receipts/closure.json", reviewed["closure_sha256"])
    pins = member("receipts/pin-map.json", signed["bindings"]["pin-map.json"])
    member("world/" + header["top"] + ".zip", reviewed["archive_sha256"])
    stamp = header["boards"][label]
    require(release["clean"] is True and release["status"] == board["status"] == seal["status"] == "CLOSED"
            and board["base"] == io.BASE and board["top"] == header["top"] == signed["top"]
            and board["loads"] == seal["loads"] == 2 and seal["game"] == "PASS"
            and seal["format"] == "rededa/closure-1"
            and all(seal.get(k) == v for k, v in signed.items() if k != "bindings")
            and all(board[k] == v for k, v in reviewed.items() if k not in ("release_sha256", "physical"))
            and all(stamp[k] == board[k] == signed[k] for k in ("blocks", "size", "volume"))
            and stamp["loaded"] == board["chunks"] and stamp["period_gt"] == board.get("period_gt")
            and stamp["signoff"] == seal["signoff_sha256"] == board["signoff_sha256"]
            and stamp["archive"] == seal["archive_sha256"] == board["archive_sha256"]
            and seal["snapshot_sha256"] == board["snapshot_sha256"]
            and board["layout_sha256"] == signed["bindings"]["layout.json"]
            and signed["physical_graph_sha256"] == board["physical_graph_sha256"]
            and signed["formal"]["status"] == "PROVED"
            and signed["formal"]["rtl_sha256"] == board["rtl_sha256"]
            and signed["formal"]["checked_bits"] == board["checked_bits"]
            and signed["drc"] == signed["lvs"] == signed["timing"]["status"] == "PASS"
            and ("io_package" in signed) == (role == "package"),
            "incorrect project, closure or signed physical release")
    record = member("exports/implementation.json")
    _exports(record, signed, board, stamp, pins, member)
    _image(pair, role, signed, seal, board, record["ports"], member)
    require(wanted == {k for k in files if k.startswith(prefix)}, "unlisted project attachment")
    return board, signed


def verify(z, header, pair):
    """Check one archived product against both exact release receipts."""
    files = header["files"]
    require(header["format"] == "minechip/two-worlds-1" and header["status"] == "CLOSED"
            and header["base"] == io.BASE and header["java"] == "26.4"
            and header.get("performance") in (None, "see independent ABBA and BAAB receipts")
            and header["top"] == pair["top"] and header["pins"] == pair["contacts"]
            and header["y"] == pair["y"] and header == json.loads(z.read("manifest.json"))
            and len(z.infolist()) == len(files) + 2
            and set(z.namelist()) == {"manifest.json", "README.txt", *files},
            "unrecognized product archive")
    for name, item in files.items():
        with z.open(kit._safe(name)) as stream:
            require(z.getinfo(name).file_size == item["bytes"]
                    and file_digest(stream, "sha256").hexdigest() == item["sha256"],
                    "bad archived product bytes")
    (a, _), (b, signed) = (_side(z, header, pair, side, role) for side, role in SIDES)
    shell = signed["io_package"]
    require(shell["audit"]["status"] == "PASS" and header["frame"] == shell["frame_blocks"] > 0
            and a["rtl_sha256"] == b["rtl_sha256"] and b["chunks"] <= a["chunks"]
            and b["pin_y"] == [header["y"]] and b["io_contacts"] == header["pins"]
            and shell["parent_signoff_sha256"] == a["signoff_sha256"]
            and shell["parent_layout_sha256"] == a["layout_sha256"]
            and shell["parent_graph_sha256"] == a["physical_graph_sha256"],
            "package is not the measured bare board's physical child")
    require({"pads/index.html", "pads/contacts.json"} <= files.keys(), "incomplete product guide")
    guide = json.loads(z.read("pads/contacts.json"))
    require(guide["signoff"] == b["signoff_sha256"]
            and guide["html_sha256"] == files["pads/index.html"]["sha256"],
            "wrong guide or HTML digest")
    public = {"pads/index.html", "pads/contacts.json"}
    if "views/views.json" in files:
        index = json.loads(z.read("views/views.json"))
        public.update(("views/views.json", "views/index.html"))
        public.update("views/" + tag + ".png" for tag in index["views"])
        require([v["signoff_sha256"] for v in index["boards"][1:]]
                == [a["signoff_sha256"], b["signoff_sha256"]]
                and index["viewer_sha256"] == files["views/index.html"]["sha256"]
                and all(files["views/" + tag + ".png"]["sha256"] == view["sha256"]
                        for tag, view in index["views"].items()), "different construction views")
    require(public == {name for name in files if not name.startswith(("bare/", "packaged/"))},
            "unexpected public construction asset")
