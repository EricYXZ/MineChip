"""The PicoRV32 socket admits any bit pattern, including data and trap opcodes.

The independent socket miter quantifies over all 32 data bits and verifies
the six physical address leads. No opcode or reachability assumption is
needed to keep routing and timing unchanged after a mask edit.
"""

from __future__ import annotations

import json
import re

TOP = "pico_board"
ADDRESS = [f"cpu.mem_addr[{i}]" for i in range(2, 8)]
PANEL = [f"panel[{i}]" for i in range(24)]
SWITCHES = ["reset", "prog", "boot_ram", "stall", *(f"nibble[{i}]" for i in range(4)), "clk"]


def _require(ok, message):
    if not ok:
        raise ValueError("PicoRV32 flash: " + message)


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
    _require(
        signed.get("status") == "CLOSED"
        and signed.get("top") == report["top"] == frozen["top"] == TOP
        and signed.get("game") == game["status"] == "PASS"
        and signed["signoff_sha256"] == closure.digest(project / "signoff.json")
        and all(signed.get(k) == v for k, v in frozen.items() if k != "bindings")
        and game["game"] == "Java 26.4"
        and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", game["lab"])
        and signed["loads"] == len(game["runs"]) >= 2
        and clock == game["autonomous"]
        and clock["status"] == saved.get("status") == readings.get("status") == "PASS"
        and clock["skew_gt"] == clock["max_pair_skew_gt"] == 0
        and clock["register_bits"] == 1779
        and clock["output_bits"] == 24
        and clock["edges"] == readings["samples"]
        and saved["hex_sha256"]
        == readings["program_sha256"]
        == frozen["program_rom"]["program_sha256"]
        and saved["archive_sha256"] == signed["archive_sha256"],
        "expected a closed, independently reread socketed board",
    )
    archive = verify._archive(project, TOP, game, _world_identity(project / "layout.json"), False)
    _require(archive["sha256"] == signed["archive_sha256"], "altered master ZIP")
    return dict(top=TOP, archive=archive)


def _ports(approval):
    if approval.get("distributed_io") is True:
        pins = approval.get("pads", {})
        return (not approval.get("lamp_panel") and pins.get("status") == "PASS"
                and pins.get("outputs") == 24 and pins.get("inputs") == 8
                and pins.get("clocks") == pins.get("run") == 1)
    return approval.get("lamp_panel", {}).get("size") == [4, 6]


def check_socket(project, approval):
    """Check both the closed and open pin counts and their bound evidence."""
    rom = approval.get("program_rom") or {}
    socket = rom.get("socket") or {}
    formal = approval["formal"]
    timing = rom.get("all_masks_timing") or {}
    bindings = approval["bindings"]
    _require(
        approval["top"] == TOP
        and approval.get("drc") == approval.get("lvs") == "PASS"
        and approval.get("dust") == 0
        and _ports(approval)
        and formal.get("checked_bits") == 1803
        and formal.get("scope") == "single_clock_induction"
        and rom.get("status") == "PASS"
        and rom.get("read_bits") == timing.get("contacts") == 2048
        and rom.get("used_data_bits") == list(range(32))
        and timing.get("skew_rt") == 0
        and timing.get("hold_rt", 0) > 0
        and socket.get("format") == "minechip/direct-socket-1"
        and socket.get("top") == TOP
        and socket.get("status") == "PROVED"
        and socket.get("checked_bits") == formal["checked_bits"] + 6
        and socket.get("address_bits") == 6
        and socket.get("free_instruction_bits") == 32
        and socket.get("projected_address") == ADDRESS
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
    pins = _read(project / "program-rom.json")
    proof = _read(project / "firmware/socket/redproof.json")
    _require(
        pins.get("direct") is True
        and pins.get("socket") is True
        and pins["address_q"] == ADDRESS
        and socket == _read(project / "firmware/socket/binding.json")
        and proof["status"] == "PROVED"
        and proof["top"] == TOP
        and proof["data_bits"] == 40
        and proof["state_bits"] == 1779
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
    switches = {p["name"]: p["contact"] for p in pads if p["kind"] in ("input", "clock")}
    lights = {p["name"]: p["contact"] for p in pads if p["kind"] == "output"}
    _require(
        signed["top"] == TOP
        and signed["status"] == "CLOSED"
        and _ports(signed)
        and signed["clock"]["status"] == "PASS"
        and osc["period_gt"] == signed["clock"]["period_gt"]
        and switches.keys() == set(SWITCHES)
        and lights.keys() == set(PANEL)
        and switches["clk"] == osc["clock"]
        and [p["contact"] for p in pads if p["kind"] == "run"] == [osc["run"]],
        "invalid PicoRV32 pin interface",
    )
    return dict(
        distributed=signed.get("distributed_io") is True,
        switches=[switches[k] for k in SWITCHES],
        lamps=[lights[k] for k in PANEL],
        run=osc["run"],
        root=osc["root"],
        wait=signed["timing"]["sample_gt"],
        period=osc["period_gt"],
        delay=signed["clock"]["sample_delay_gt"],
        rate=600,
    )
