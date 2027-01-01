"""Re-read editable contacts and the forty observed edges for offline inspection.

Neither the widget nor the coordinate sheet performs writes. Material changes
and sampled instruction addresses are recomputed from the exact signed board.
"""

from __future__ import annotations

import csv
from hashlib import sha256
from io import StringIO
import json
import re

from rededa.pnr import hex_program, program_rom
from tools.weave3_micro.meter import require


def _load(get, key, checksum):
    data = get(key)
    require(sha256(data).hexdigest() == checksum, "different flash record " + key)
    return data


def _words(data, shape):
    words = [int(v, 16) for v in data.decode("ascii").splitlines()]
    require(shape.hex(words) == data, "image does not fit physical instruction contacts")
    return words


def placement(pins, before, after, patch):
    """Reconstruct the complete old and new masks, including unchanged sites."""
    shape = program_rom.Shape.pins(pins)
    require(pins.get("hex") and shape.strength, "missing calibrated Hex readout")
    width = 4 * (shape.width//4)
    changed = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
    require(patch["changed_words"] == changed and patch["changed_bits"]
            == sum((a ^ b).bit_count() for a, b in zip(before, after, strict=True)),
            "inconsistent word or bit exposure")
    table, edits, seen = [], [], set()
    for (row, bit, p), (first, a), (second, b) in zip(
        hex_program.contacts(pins), hex_program.edits(pins, before),
        hex_program.edits(pins, after), strict=True,
    ):
        require(p == first == second and p not in seen, "shared or displaced readout reference")
        seen.add(p)
        slot = len(table) % (width//2 + shape.width - width)
        role = ("lo" if slot % 2 else "hi") if bit < width else "binary"
        table.append([row, bit, role, *p, a, b])
        if a != b:
            edits.append(dict(row=row, bit=bit, role=role, position=list(p), before=a, after=b))
    require(len(table) == shape.depth * (width//2 + shape.width - width) and edits == patch["changes"],
            "unaccounted electrode, incorrect reference or incomplete mask edits")
    return table


def _trace(raw, reads, controls, image, trial):
    source = list(csv.DictReader(StringIO(raw.decode("ascii")), strict=True))
    addresses = list(csv.DictReader(StringIO(reads.decode("ascii")), strict=True))
    require(len(source) == len(addresses) == trial["edges"] == 40, "incomplete forty-edge trace")
    probes = controls["address"]
    require(probes and len(set(probes)) == len(probes) and len(image) == 1 << len(probes)
            and all(0 <= p < trial["register_bits"] for p in probes), "invalid address projection")
    output = []
    prev, last = None, None
    for i, (s, seen) in enumerate(zip(source, addresses, strict=True)):
        q, lights = s["observed_q"], s["observed"]
        stamp = int(s["sample_gt"])
        require(int(s["edge"]) == int(seen["edge"]) == i and stamp == int(seen["sample_gt"])
                and int(s["rise_gt"]) < int(s["fall_gt"]) <= stamp
                and (last is None or stamp > last)
                and len(q) == trial["register_bits"] and len(lights) == trial["lamp_bits"]
                and set(q + lights) <= {"0", "1"}, "misordered blind sample or wrong interface")
        pointer = sum(int(q[v]) << j for j, v in enumerate(probes))
        require(int(seen["address"]) == pointer and int(seen["word"], 16) == image[pointer],
                "read word or address disagrees with observed state")
        flips = None if prev is None else sum(a != b for a, b in zip(q, prev, strict=True))
        output.append([i, stamp, pointer, seen["word"], lights, flips])
        prev, last = q, stamp
    require(sorted({r[2] for r in output}) == trial["addresses"]
            and len({r[4] for r in output}) == trial["distinct_displays"],
            "different blind observation coverage")
    return output


def inspect(get, result, release):
    """Read only a selected PASS trial. All other trials stay in the full kit."""
    chosen = result["attempts"][-1]
    name = result["selected"]
    require(re.fullmatch(r"attempt-[0-9]{2,3}", name) and chosen["attempt"] == name
            and chosen["status"] == result["status"] == "PASS"
            and all(r["status"] == "INVALID" for r in result["attempts"][:-1])
            and result["master_sha256"] == release["archive_sha256"]
            and result["signoff_sha256"] == release["signoff_sha256"]
            and result["layout_sha256"] == release["layout_sha256"]
            and result["socket_bits"] == release["socket_bits"]
            and chosen["register_bits"] == release["state_bits"]
            and chosen["lamp_bits"] == release["output_bits"]
            and chosen["period_gt"] == release["period_gt"], "wrong blind master or selected trial")
    sign = json.loads(_load(get, "board/signoff.json", release["signoff_sha256"]))

    def original(key):
        return _load(get, "board/" + key, sign["bindings"][key])

    pins = json.loads(original("program-rom.json"))
    osc = json.loads(original("osc.json"))
    order = {r["name"]: i for i, r in enumerate(osc["registers"])}
    require(len(order) == len(osc["registers"]) == release["state_bits"], "different Q ordering")
    shape = program_rom.Shape.pins(pins)
    before = _words(original("firmware/program.hex"), shape)
    prefix = name + "/"
    after = _words(_load(get, prefix+"firmware/program.hex", chosen["program_sha256"]), shape)
    changes = json.loads(get(prefix+"changes.json"))
    require(changes["source_sha256"] == result["master_sha256"]
            and changes["archive_sha256"] == chosen["archive_sha256"]
            and changes["before_hex_sha256"] == sign["bindings"]["firmware/program.hex"]
            and changes["hex_sha256"] == chosen["program_sha256"]
            and changes["changed_bits"] == chosen["changed_bits"]
            and len(changes["changes"]) == chosen["changed_contacts"]
            and len(changes["changed_words"]) == chosen["changed_words"], "unbound reflash")
    sites = placement(pins, before, after, changes)
    trace = _trace(_load(get, prefix+"raw-trace.csv", chosen["raw_samples_sha256"]),
                   _load(get, prefix+"rom-reads.csv", chosen["rom_reads_sha256"]),
                   dict(address=[order[key] for key in pins["address_q"]]), after, chosen)
    return dict(depth=shape.depth, width=shape.width, digits=shape.digits, input=result["input_sha256"],
                master=result["master_sha256"], flashed=chosen["archive_sha256"],
                program=chosen["program_sha256"], take=chosen["take"], period=chosen["period_gt"],
                retry=len(result["attempts"])-1, words=chosen["changed_words"],
                bits=chosen["changed_bits"], edits=chosen["changed_contacts"], sites=sites,
                before=shape.hex(before).decode().splitlines(), after=shape.hex(after).decode().splitlines(),
                trace=trace)


def pair(bare, packaged):
    """Different world coordinates and sample times are permitted, different programs are not."""
    require(all(bare[k] == packaged[k] for k in ("depth", "width", "digits", "input", "program",
                                                 "words", "bits", "edits", "before", "after"))
            and bare["take"] != packaged["take"] and bare["master"] != packaged["master"]
            and [r[2:] for r in bare["trace"]] == [r[2:] for r in packaged["trace"]]
            and [site[:3]+site[6:] for site in bare["sites"]]
            == [site[:3]+site[6:] for site in packaged["sites"]],
            "not two independent flashes of the same program")
    return {"bare": bare, "package": packaged}


def coordinates(boards):
    """A spreadsheet-safe address-to-world index for both released images."""
    buf = StringIO(newline="")
    file = csv.writer(buf)
    file.writerow(("board", "address", "lsb", "role", "x", "y", "z", "before", "after", "changed"))
    for name in ("bare", "package"):
        for row in boards[name]["sites"]:
            file.writerow((name, *row, int(row[-1] != row[-2])))
    return buf.getvalue().encode("utf-8-sig")
