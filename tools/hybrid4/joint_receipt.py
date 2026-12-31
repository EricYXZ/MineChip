"""Link independently replayed receipts without substituting a faster geometry.

A replay of one experiment proves its contents. This separate comparison
requires the released, renamed, flashed and timed physical assemblies to
be exactly the ones selected by the uncontaminated public cold compile.
"""

from __future__ import annotations

from tools.weave3_micro.meter import digest, require
from . import lab_io as io
from .chip_lab_board import safe

SHARED = {
    "top": "top", "signoff": "signoff_sha256", "layout": "layout_sha256",
    "blocks": "blocks", "size": "size", "volume": "volume", "checked": "checked_bits",
    "rtl": "rtl_sha256", "delay_rt": "delay_rt", "period_gt": "period_gt",
    "pins": "io_contacts", "heights": "pin_y", "physical": "physical_graph_sha256",
}


def bind_board(cold, release, *, packaged=False):
    """A clean host and an observed double reload of this exact static result."""
    board = release["board"]
    require(release["status"] == board["status"] == "CLOSED" and release["clean"] is True
            and board["loads"] == 2 and board["base"] == io.BASE
            and all(cold[a] == (board.get(b) if a == "period_gt" else board[b])
                    for a, b in SHARED.items()),
            "release does not belong to the accepted cold implementation")
    require(("package" in cold) == packaged, "bare and packaged projects interchanged")
    if packaged:
        shell = cold["package"]
        checked = shell["audit"]
        require(checked["status"] == "PASS" and checked["contacts"] == cold["pins"]
                and [checked["pad_y"]] == board["pin_y"]
                and checked["packaged_blocks"] == cold["blocks"]
                == shell["functional_blocks"] + shell["frame_blocks"]
                and shell["frame_blocks"] == checked["frame_blocks"] > 0,
                "wrong physical pad plane or material census")
    return board


def bind_identity(identity, before, package, *, count=None, revision=None):
    verified = identity["packaged"] if revision is None else revision["identity"]
    require(identity["status"] == "PASS" and not identity["differences"]
            and identity["original_signoff"] == before["signoff_sha256"]
            and verified["original"] == package["signoff_sha256"]
            and identity["geometric"] == identity["candidate"]
            and verified["pads"] == package["io_contacts"]
            and [verified["y"]] == package["pin_y"]
            and (count is None or identity["mapping_size"] == count),
            "identity trial is incomplete or belongs to a different die")


def bind_flash(before, board, record):
    require(record["status"] == "PASS" and record["edges"] == 40
            and record["signoff_sha256"] == board["signoff_sha256"]
            and record["layout_sha256"] == board["layout_sha256"]
            and record["socket_bits"] == board["socket_bits"]
            and record["checked_bits"] == board["checked_bits"]
            and record["input_sha256"] == before["input_sha256"],
            "blind trial uses another image or another physical board")


def geometry(bare, packaged, before, after, shell):
    """Expose any beam-dependent change to balance, occupancy or protrusions."""
    from rededa.pnr import io_package

    def read(folder, board):
        file = folder / "board/layout.json"
        require(digest(file) == board["layout_sha256"], "replaced release geometry")
        return io.read(file)

    original = io_package.measure(read(bare, before))
    layout = read(packaged, after)
    finished = io_package.measure(layout)
    meta = layout["io_package"]
    points = set(map(tuple, meta["frame"]))
    functional = [row for row in layout["blocks"] if tuple(row[:3]) not in points]
    require(original == shell["bare"] == meta["bare"]
            and finished == shell["finished"] == meta["finished"]
            and len(points) == len(meta["frame"]) == shell["frame_blocks"]
            and len(functional) == shell["functional_blocks"]
            and io_package._bounds(functional) == (layout["low"], layout["high"], layout["size"]),
            "unbound area or inflated mechanical envelope")
    wired = io_package.measure(dict(layout, blocks=functional))
    require(wired["loaded_chunks"] == finished["loaded_chunks"] <= original["loaded_chunks"],
            "frame added a loaded chunk")
    return dict(bare=original, wired=wired, finished=finished, frame=len(points))


def shape_gate(census):
    """No credit for covering a void or a protrusion with a passive frame."""
    return all(census[k]["section_balance"] >= .85 and census[k]["protruding_blocks"] == 0
               and census[k]["protrusion_ratio"] == 0 for k in ("bare", "wired", "finished"))


def full_contract(base, before, after, selection, rename, repeat, images):
    """Check the original unrestricted instruction interface and the blind input."""
    from tools.weave3_identity import ENTRY

    require(selection["design"]["family"] == "rv32" and rename["mapping_size"] == 247
            and rename["seed"] is not None and repeat["seed"] is None
            and repeat["hash_seed"] != selection["hash_seed"] and repeat["mapping_size"] == 0,
            "missing independent identifier or hash-seed trial")
    for die in (base, before, after):
        require(die["base"] == io.BASE and die["status"] == "CLOSED"
                and die["top"] == selection["design"]["top"] and die["loads"] == 2
                and die["state_bits"] == 1779 and die["output_bits"] == 24
                and die["checked_bits"] == 1803 and die["socket_bits"] == 1809
                and die["free_instruction_bits"] == 32 and die["skew_gt"] == 0
                and die["rtl_sha256"] == before["rtl_sha256"]
                and die["image_sha256"] == before["image_sha256"],
                "not the same fully proved CPU, timing or unrestricted instruction interface")
    expected = digest(ENTRY.with_name("ram.S"))
    require(len(images) == 2 and all(item["input_sha256"] == expected and item["edges"] == 40
                                   and item["status"] == "PASS" for item in images),
            "the unrestricted interface was not tested with the published blind program")


def check(root, trials, bindings, *, source_prefix=None):
    """Check the association when packaging and after replaying all of its parts."""
    role = bindings["role"]
    require(role in ("family", "medium", "full"), "unknown cross-check requirement")
    labels = {"cold": "cold", "bare": "release", "package": "release", "identity": "identity"}
    if role != "family":
        labels.update(blind_bare="blind", blind_package="blind",
                      reference="reference", packaging="packaging")
        if "finished" in bindings:
            labels["finished"] = "reference"
    if role == "full":
        labels["hash_seed"] = "identity"
    if role == "family" and "meter" in bindings:
        labels["meter"] = "family-meter"
    if role == "full" or (role == "medium" and "views" in bindings):
        labels["views"] = "views"
    if "pins" in bindings:
        labels["pins"] = "pins"
    if "postroute" in bindings:
        require(role == "medium", "a new production board requires its own cold compile")
        labels["postroute"] = "postroute"
    if "public_match" in bindings:
        require("postroute" in bindings, "no prior assembly to bind")
        labels.update(public_cold="cold", public_identity="identity", public_match="public-match")
    require(set(bindings) == {"role", *labels} and
            len(set(bindings[k] for k in labels)) == len(labels),
            "missing, surplus or duplicated experiment in logical board")
    from .evidence_kit import RECEIPTS

    folders, data = {}, {}
    for k, protocol in labels.items():
        row = trials[bindings[k]]
        require(row["protocol"] == protocol, "wrong protocol for " + k)
        key = row["path"]
        if source_prefix is not None:
            require(key.startswith(source_prefix + "/"), "unbound source evidence")
            key = key.removeprefix(source_prefix + "/")
        path = folders[k] = safe(root, key)
        file = path / RECEIPTS[protocol]
        require(digest(file) == row["sha256"], "modified receipt after its replay")
        data[k] = io.read(file)
    cold = data["cold"]
    selection = io.read(folders["cold"] / "selection.json")
    require(cold["selection"] == digest(folders["cold"] / "selection.json")
            and cold["bare"]["rtl"] == cold["packaged"]["rtl"],
            "different source or public selection")
    a = bind_board(cold["bare"], data["bare"])
    revised = data.get("postroute")
    if revised is not None:
        require(revised["parent"] == digest(folders["identity"] / "identity.json")
                and revised["assignments"] == data["identity"]["mapping_size"]
                and revised["status"] == "PASS", "post-route identity not bound to source")
    assembled = revised["product"] if revised is not None else cold["packaged"]
    b = bind_board(assembled, data["package"], packaged=True)
    shell = assembled["package"]
    require(shell["parent_signoff_sha256"] == a["signoff_sha256"]
            and shell["parent_layout_sha256"] == a["layout_sha256"]
            and shell["parent_graph_sha256"] == a["physical_graph_sha256"],
            "unrelated parent for I/O package")
    result = dict(family=selection["design"]["family"], top=a["top"],
                  blocks=[a["blocks"], b["blocks"]], terminals=b["io_contacts"],
                  y=b["pin_y"][0], status="CLOSED")
    result["geometry"] = geometry(folders["bare"], folders["package"], a, b, shell)
    if "pins" in data:
        guide = data["pins"]
        require(guide["signoff"] == b["signoff_sha256"] and guide["y"] == b["pin_y"][0]
                and len(guide["contacts"]) == b["io_contacts"], "published pin map was substituted")
    rename = data["identity"]
    bind_identity(rename, a, b, count=247 if role == "full" else None, revision=revised)
    if revised is not None:
        result["postroute"] = revised["phase"]
    if "public_match" in data:
        again = data["public_match"]
        new, variant = data["public_cold"], data["public_identity"]
        require(again["status"] == variant["status"] == "PASS"
                and again["compile"] == digest(folders["public_cold"] / "compile.json")
                and again["identity"] == digest(folders["public_identity"] / "identity.json")
                and again["bare"]["installed"] == a["signoff_sha256"]
                and again["packaged"]["installed"] == b["signoff_sha256"]
                and again["bare"]["fresh"] == new["bare"]["signoff"] == variant["original_signoff"]
                and again["packaged"]["fresh"] == new["packaged"]["signoff"]
                == variant["packaged"]["original"] and variant["mapping_size"] == rename["mapping_size"]
                and not variant["differences"], "different post-adoption CLI products")
        result["public_match"] = again
    require(rename["seed"] is not None and rename["mapping_size"] > 0,
            "identity run did not rename any identifiers")
    result["identifiers"] = rename["mapping_size"]
    if role == "family":
        if "meter" in data:
            header = io.read(folders["meter"] / "header.json")
            record = data["meter"]
            require(header["mode"] == "family-packaging" and header["boards"] == {"A": a, "B": b}
                    and header["orders"] == ["ABBA", "BAAB"] and header["max_jitter"] == "1/10"
                    and record["header_sha256"] == digest(folders["meter"] / "header.json")
                    and header["release_bindings"]["A"]["result.json"]
                    == digest(folders["bare"] / "result.json")
                    and header["release_bindings"]["B"]["result.json"]
                    == digest(folders["package"] / "result.json"), "different family crossover")
            result["status"] = record["status"]
            result["gt_per_s_gain"] = record["gt_per_s_gain"]
        return result
    for tag, board in (("blind_bare", a), ("blind_package", b)):
        bind_flash(data["blind_bare"], board, data[tag])
    headers = {}
    for tag in ("reference", "packaging", "finished"):
        if tag not in data:
            continue
        header = headers[tag] = io.read(folders[tag] / "header.json")
        require(data[tag]["header_sha256"] == digest(folders[tag] / "header.json")
                and header["base"] == io.BASE and header["orders"] == ["ABBA", "BAAB"]
                and header["boards"]["B"] == (a if tag == "reference" else b)
                and (tag != "packaging" or header["boards"]["A"] == a),
                "comparison was run on another physical project")
    if "finished" in headers:
        require(headers["reference"]["boards"]["A"] == headers["finished"]["boards"]["A"],
                "packaged comparison changed its denominator")
    if role == "full":
        repeat = data["hash_seed"]
        bind_identity(repeat, a, b, count=0)
        full_contract(headers["reference"]["boards"]["A"], a, b, selection, rename, repeat,
                      (data["blind_bare"], data["blind_package"]))
    if "views" in data:
        snapshots = [headers["reference"]["boards"]["A"], a, b]
        require(all(all(view[k] == original[k] for k in ("snapshot_sha256", "blocks", "size",
                                                          "volume", "signoff_sha256"))
                    for view, original in zip(data["views"]["boards"], snapshots, strict=True)),
                "rendered geometry differs from the measured boards")
    ok = all(data[k]["status"] == "PASS" for k in headers)
    if role == "full":
        result["shape_gate"] = shape_gate(result["geometry"])
        ok &= result["shape_gate"]
    result["status"] = ("PASS" if "finished" in headers else "DEFER") if ok else "REDESIGN"
    result["observations"] = {k: data[k]["status"] for k in headers}
    return result
