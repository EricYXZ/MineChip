"""Direct sockets admit any bit pattern, including data and trap opcodes.

The independent socket miter quantifies over all 32 data bits and verifies
the six physical address leads. No opcode or reachability assumption is
needed to keep routing and timing unchanged after a mask edit.
"""

from __future__ import annotations

import json
import re

from rededa.pnr.program_rom import Shape

def _require(ok, message):
    if not ok:
        raise ValueError("direct socket: " + message)


def _read(path):
    return json.loads(path.read_bytes())


def kind(word, address):
    """Report the raw opcode without implying that an arbitrary word is legal."""
    if type(address) is not int or not 0 <= address < 64:
        return None
    if type(word) is not int or not 0 <= word < 2**32:
        return None
    return f"0x{word & 127:02x}"


def validate(words):
    image = tuple(words)
    _require(
        len(image) == 64 and all(kind(word, i) for i, word in enumerate(image)),
        "expected exactly 64 unsigned 32-bit words",
    )
    return image


def check_release(project):
    """Require an intact CLOSED image of the socketed processor for a world burn."""
    from rededa import closure
    from . import verify
    from .play import _world_identity

    frozen = _read(project / "signoff.json")
    signed = _read(project / "closure.json")
    report = _read(project / "report.json")
    game = report["game"]
    clock = signed.get("clock") or {}
    saved = signed.get("program_readback", {})
    readings = clock.get("program_rom", {})
    top = signed.get("top")
    _require(
        signed.get("status") == "CLOSED"
        and top == report["top"] == frozen["top"]
        and signed.get("game") == game["status"] == "PASS"
        and signed["signoff_sha256"] == closure.digest(project / "signoff.json")
        and all(signed.get(k) == v for k, v in frozen.items() if k != "bindings")
        and game["game"] == "Java 26.4"
        and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", game["lab"])
        and signed["loads"] == len(game["runs"]) >= 2
        and clock == game["autonomous"]
        and clock["status"] == saved.get("status") == readings.get("status") == "PASS"
        and clock["skew_gt"] == clock["max_pair_skew_gt"] == 0
        and clock["register_bits"] == report["registers"]
        and clock["output_bits"] == output_count(frozen)
        and clock["register_bits"] + clock["output_bits"] == frozen["formal"]["checked_bits"]
        and clock["edges"] == readings["samples"]
        and saved["hex_sha256"]
        == readings["program_sha256"]
        == frozen["program_rom"]["program_sha256"]
        and saved["archive_sha256"] == signed["archive_sha256"],
        "expected a closed, independently reread socketed board",
    )
    archive = verify._archive(project, top, game, _world_identity(project / "layout.json"), False)
    _require(archive["sha256"] == signed["archive_sha256"], "altered master ZIP")
    return dict(top=top, archive=archive)


def output_count(approval):
    pins = approval.get("pads") or {}
    panel = approval.get("lamp_panel") or {}
    size = panel.get("size", ())
    if size:
        if len(size) != 2 or any(type(n) is not int or n <= 0 for n in size):
            return 0
        count = size[0] * size[1]
        if pins and pins.get("outputs") != count:
            return 0
        return count
    return pins.get("outputs", 0)


def _ports(approval):
    pins = approval.get("pads") or {}
    outputs = output_count(approval)
    if type(outputs) is not int or outputs <= 0:
        return False
    if approval.get("distributed_io") and approval.get("lamp_panel"):
        return False
    if not pins:
        return bool(approval.get("lamp_panel"))
    return (pins.get("status") == "PASS"
            and type(pins.get("inputs")) is int and pins["inputs"] >= 0
            and pins.get("clocks") == pins.get("run") == 1
            and pins.get("contacts", outputs + pins["inputs"] + 2) == outputs + pins["inputs"] + 2)


def check_socket(project, approval):
    """Check both the closed and open pin counts and their bound evidence."""
    from rededa.verify.socket_proof import hold_safe

    rom = approval.get("program_rom") or {}
    socket = rom.get("socket") or {}
    formal = approval["formal"]
    timing = rom.get("all_masks_timing") or {}
    bindings = approval["bindings"]
    pins = _read(project / "program-rom.json")
    address = pins.get("address_q", ())
    proof = _read(project / "firmware/socket/redproof.json")
    data_width = socket.get("free_instruction_bits")
    receiver = Shape.pins(pins) if "hex" in pins else None
    shape = Shape(len(address), data_width, receiver is not None,
                  bool(receiver and receiver.balanced), bool(receiver and receiver.folded))
    if shape.strength:
        from rededa import program_readback

        program_readback._pins((project / "program-rom.json").read_bytes())
    outputs = output_count(approval)
    pads = approval.get("pads") or {}
    inputs = pads.get("inputs")
    _require(
        approval.get("drc") == approval.get("lvs") == "PASS"
        and approval.get("dust") == 0
        and _ports(approval)
        and formal.get("checked_bits") == proof["state_bits"] + outputs
        and formal.get("scope") == "single_clock_induction"
        and rom.get("status") == "PASS"
        and rom.get("read_bits") == timing.get("contacts") == shape.contacts
        and rom.get("used_data_bits") == list(range(data_width))
        and timing.get("skew_rt") == 0
        and hold_safe(timing)
        and socket.get("format") == "minechip/direct-socket-1"
        and socket.get("top") == approval["top"]
        and socket.get("status") == "PROVED"
        and socket.get("checked_bits") == formal["checked_bits"] + shape.address_bits
        and socket.get("address_bits") == len(address) == len(set(address))
        and socket.get("projected_address") == address
        and socket["rtl_sha256"] == formal["rtl_sha256"]
        and socket["cpu_sha256"] == bindings.get("firmware/socket/gold.json")
        and socket["binary_sha256"] == bindings.get("firmware/program.bin")
        and socket["assembly_sha256"] == bindings.get("firmware/boot.S")
        and socket["program_sha256"]
        == rom["program_sha256"]
        == bindings.get("firmware/program.hex")
        and {
            "firmware/socket/binding.json",
            "firmware/socket/redproof.json",
            "firmware/socket/redproof.trace",
            "program-rom.json",
        }
        <= bindings.keys(),
        "missing full-word instruction proof or timing envelope",
    )
    _require(
        pins.get("direct") is True
        and pins.get("socket") is True
        and (not {"address_z", "data_z"}.intersection(pins) or Shape.pins(pins) == shape)
        and socket == _read(project / "firmware/socket/binding.json")
        and proof["status"] == "PROVED"
        and proof["top"] == approval["top"]
        and type(inputs) is int and proof["data_bits"] == inputs + data_width
        and proof["state_bits"] > 0
        and proof["checked_bits"] == socket["checked_bits"]
        and proof["miter_sha256"] == socket["miter"]
        and proof["evidence_sha256"] == bindings["firmware/socket/redproof.trace"],
        "socket evidence or tap order differs",
    )


def monitor(project):
    """Expose coordinates and timing only to the blind JVM monitor."""
    signed = _read(project / "closure.json")
    osc = _read(project / "osc.json")
    pads = _read(project / "pin-map.json")["pins"]
    switches = [p["contact"] for p in pads if p["kind"] == "input"]
    clocks = [p["contact"] for p in pads if p["kind"] == "clock"]
    light_map = {p["name"]: p["contact"] for p in pads if p["kind"] == "output"}
    pin_order = _read(project / "program-rom.json").get("visible_outputs", list(light_map))
    _require(len(pin_order) == len(light_map) and set(pin_order) == light_map.keys(),
             "visible output order does not cover the signed terminals")
    lights = [light_map[key] for key in pin_order]
    _require(
        signed["status"] == "CLOSED"
        and _ports(signed)
        and signed["clock"]["status"] == "PASS"
        and osc["period_gt"] == signed["clock"]["period_gt"]
        and len({(p["name"], p["kind"]) for p in pads}) == len(pads)
        and len({tuple(p["contact"]) for p in pads}) == len(pads)
        and len(switches) == (signed.get("pads") or {}).get("inputs", len(switches))
        and len(lights) == output_count(signed)
        and clocks == [osc["clock"]]
        and [p["contact"] for p in pads if p["kind"] == "run"] == [osc["run"]],
        "invalid signed pin interface",
    )
    return dict(
        distributed=signed.get("distributed_io") is True,
        switches=switches + clocks,
        lamps=lights,
        run=osc["run"],
        root=osc["root"],
        wait=signed["timing"]["sample_gt"],
        period=osc["period_gt"],
        delay=signed["clock"]["sample_delay_gt"],
        rate=600,
    )
