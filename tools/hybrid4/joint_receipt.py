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


def bind_identity(identity, before, package, *, count=None):
    require(identity["status"] == "PASS" and not identity["differences"]
            and identity["original_signoff"] == before["signoff_sha256"]
            and identity["packaged"]["original"] == package["signoff_sha256"]
            and identity["geometric"] == identity["candidate"]
            and identity["packaged"]["pads"] == package["io_contacts"]
            and [identity["packaged"]["y"]] == package["pin_y"]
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


def check(root, trials, bindings, *, source_prefix=None):
    """Check the association when packaging and after replaying all of its parts."""
    role = bindings["role"]
    require(role in ("family", "medium", "full"), "unknown cross-check requirement")
    labels = {"cold": "cold", "bare": "release", "package": "release"}
    if role != "family":
        labels.update(identity="identity", blind_bare="blind", blind_package="blind",
                      reference="reference", packaging="packaging")
        if "finished" in bindings:
            labels["finished"] = "reference"
    if role == "full":
        labels["hash_seed"] = "identity"
    if role == "full" or (role == "medium" and "views" in bindings):
        labels["views"] = "views"
    if "pins" in bindings:
        labels["pins"] = "pins"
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
    b = bind_board(cold["packaged"], data["package"], packaged=True)
    shell = cold["packaged"]["package"]
    require(shell["parent_signoff_sha256"] == a["signoff_sha256"]
            and shell["parent_layout_sha256"] == a["layout_sha256"]
            and shell["parent_graph_sha256"] == a["physical_graph_sha256"],
            "unrelated parent for I/O package")
    result = dict(family=selection["design"]["family"], top=a["top"],
                  blocks=[a["blocks"], b["blocks"]], terminals=b["io_contacts"],
                  y=b["pin_y"][0], status="CLOSED")
    if "pins" in data:
        guide = data["pins"]
        require(guide["signoff"] == b["signoff_sha256"] and guide["y"] == b["pin_y"][0]
                and len(guide["contacts"]) == b["io_contacts"], "published pin map was substituted")
    if role == "family":
        return result
    rename = data["identity"]
    bind_identity(rename, a, b, count=247 if role == "full" else None)
    require(rename["seed"] is not None and rename["mapping_size"] > 0,
            "identity run did not rename any identifiers")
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
        require(repeat["seed"] is None and repeat["hash_seed"] != selection["hash_seed"]
                and a["socket_bits"] == b["socket_bits"] == 1809
                and a["free_instruction_bits"] == b["free_instruction_bits"] == 32,
                "missing independent hash run or unrestricted instruction socket")
    if "views" in data:
        snapshots = [headers["reference"]["boards"]["A"], a, b]
        require(all(all(view[k] == original[k] for k in ("snapshot_sha256", "blocks", "size",
                                                          "volume", "signoff_sha256"))
                    for view, original in zip(data["views"]["boards"], snapshots, strict=True)),
                "rendered geometry differs from the measured boards")
    ok = all(data[k]["status"] == "PASS" for k in headers)
    result["status"] = ("PASS" if "finished" in headers else "DEFER") if ok else "REDESIGN"
    result["identifiers"] = rename["mapping_size"]
    result["observations"] = {k: data[k]["status"] for k in headers}
    return result
