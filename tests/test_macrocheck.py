"""Hard-macro readback tests on fresh placements and optional released worlds."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import anvil, assembly, hierarchy, lvs, macro_rtl, macrocheck, padcheck

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "examples" / "macros" / "rtl"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys is needed to create a real, verified hard master")
    out = tmp_path_factory.mktemp("macrocheck")
    # Two independent instances share a single master. Clock and WE names on
    # the package intentionally differ from the master-local names.
    name = "banked_sram"
    design = macro_rtl.split([SOURCE / (name + ".sv")], name, [])
    masters, _ = hierarchy.realize(design, {}, {}, out, 60000, proof_engine="yosys-z3")
    tech = read(ROOT / "src/minechip/pdk/weave26.json")
    chip, _ = assembly.build(design, masters, tech, mirror="pair")
    layout = chip.layout(name)
    layout.update(
        instances=chip.instances,
        core=chip.core,
        keepouts=chip.keepouts,
        memories=chip.memories,
        die={"low": chip.low, "high": chip.high},
        nets=[{"name": k, "paths": v} for k, v in chip.nets.items()],
    )
    write(out / "layout.json", layout)
    return out


def test_readback_ignores_dynamic_flags_and_tag_names(project):
    def snapshot():
        return {
            p: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in project.rglob("*")
            if p.is_file()
        }

    files = snapshot()
    initial = macrocheck.verify(project)
    assert initial["instances"] == 2 and initial["masters"] == 1
    assert initial["mirrored"] == 1 and initial["pins"] == 26
    assert initial["inputs"] == 18 and initial["state_bits"] == 64
    layout = read(project / "layout.json")
    unchanged = json.dumps(layout)
    actual = {}
    for x, y, z, b, *_ in layout["blocks"]:
        name, attrs = anvil._parse(b)
        # Set both high and low phases and explicitly store default properties
        # in a different order than the original planned state.
        state = {**anvil._defaults(name), **attrs}
        for k in ("powered", "locked", "lit"):
            if k in state:
                state[k] = "true" if x & 1 else "false"
        extra = (
            "[" + ",".join(f"{k}={v}" for k, v in reversed(state.items())) + "]"
            if state
            else ""
        )
        actual[x, y, z] = "minecraft:" + name + extra
    assert macrocheck.verify(project, layout, actual) == initial
    assert json.dumps(layout) == unchanged and snapshot() == files
    for block in layout["blocks"]:
        block[4:] = ["wrong-net", "missing"]
    assert macrocheck.verify(project, layout) == initial


def test_transforms_shift_xyz_and_flip_only_x():
    template = SimpleNamespace(
        low=(-5, 0, 1), size=[7, 5, 11], spec=SimpleNamespace(name="mac")
    )
    box = ((19, 75, -28), (25, 79, -18))
    r = macrocheck._transform(box, template, "R0")
    m = macrocheck._transform(box, template, "MY")
    assert r((-5, 0, 1)) == (19, 75, -28)
    assert m((-5, 0, 1)) == (25, 75, -28)
    assert m((1, 4, 11)) == (19, 79, -18)
    with pytest.raises(ValueError, match="orientation"):
        macrocheck._transform(box, template, "R90")


def test_multiple_external_drivers_are_not_resolved_by_label():
    pos = (0, 80, 0)
    blocks = {
        pos: "lime_concrete",
        (0, 80, -1): "repeater[facing=north]",
        (0, 80, -2): "blue_concrete",
        (0, 79, -1): "blue_stained_glass",
    }
    surface = padcheck._Surface({"blocks": blocks})
    assert macrocheck._driver(surface, pos, "north", [], "a") == [0, 80, -1]
    blocks[(0, 79, 0)] = "redstone_torch[lit=false]"
    with pytest.raises(ValueError, match="one exterior"):
        macrocheck._driver(surface, pos, "north", [], "a")


def test_default_delay_preserved_dynamic_values_not_static_geometry():
    assert macrocheck._static("repeater") == macrocheck._static(
        "minecraft:repeater[locked=true,powered=true,facing=north,delay=1]"
    )
    assert macrocheck._static("repeater") != macrocheck._static("repeater[delay=2]")
    assert macrocheck._static("redstone_wall_torch[facing=east]") != macrocheck._static(
        "redstone_wall_torch[facing=west]"
    )
    with pytest.raises(ValueError):
        macrocheck._static("repeater[powered=unknown]")


@pytest.mark.parametrize(
    "fault",
    [
        "orientation",
        "mirror",
        "pin_alias",
        "wrong_pin",
        "bad_role",
        "bad_face",
        "unbound",
        "spoof_net",
        "no_socket",
        "size",
        "overlap",
        "foreign_core",
        "keepout",
        "missing_q",
        "moved_q",
        "swapped_names",
        "clock_state",
        "wrong_bank_count",
        "duplicate",
        "nonlocal_master",
    ],
)
def test_hierarchical_contract_faults(project, fault):
    l = read(project / "layout.json")
    a, b = l["instances"]
    p = b["pins"][0]
    reg = l["registers"]
    key = next(iter(reg))
    if fault == "orientation":
        b["orient"] = "MX"
    if fault == "mirror":
        b["orient"] = "R0"
    if fault == "pin_alias":
        b["pins"].append(dict(p))
    if fault == "wrong_pin":
        p["position"][0] += 1
    if fault == "bad_role":
        p["use"] = "clock"
    if fault == "bad_face":
        p["face"] = "south"
    if fault == "unbound":
        b["output_nets"].pop("dout[0]")
    if fault == "spoof_net":
        b["input_nets"]["we"] = "bank0.we"
    if fault == "no_socket":
        p.pop("socket")
    if fault == "size":
        b["high"][1] -= 1
    if fault == "overlap":
        b.update(low=a["low"], high=a["high"])
    if fault == "foreign_core":
        l["core"]["low"][1] = b["low"][1] + 1
    if fault == "keepout":
        l["keepouts"][0]["low"][0] -= 1
    if fault == "missing_q":
        reg.pop(key)
    if fault == "moved_q":
        reg[key]["q"][0] += 2
    if fault == "swapped_names":
        reg["unrelated"] = reg.pop(key)
    if fault == "clock_state":
        reg[key]["lock"][2] += 1
    if fault == "wrong_bank_count":
        l["memories"]["banks"] += 1
    if fault == "duplicate":
        b["name"] = a["name"]
    if fault == "nonlocal_master":
        b["master"] = "../unknown"
    with pytest.raises(ValueError, match="macro correspondence"):
        macrocheck.verify(project, l)


@pytest.mark.parametrize(
    "fault",
    [
        "open",
        "backwards",
        "unsupported",
        "floating",
        "duplicate",
        "extra_inside",
        "missing_body",
        "misoriented_bit",
        "wrong_delay",
        "fake_lever",
        "mirrored_torch",
    ],
)
def test_actual_geometry_faults_without_changing_layout_metadata(project, fault):
    l = read(project / "layout.json")
    b = l["instances"][1]
    raw = lvs.layout_blocks(l)
    x, y, z = b["pins"][0]["socket"]
    lead = x, y, z - 1
    if fault == "open":
        del raw[lead]
    if fault == "backwards":
        raw[lead] = "repeater[facing=south]"
    if fault == "unsupported":
        del raw[x, y - 1, z - 1]
    if fault == "floating":
        del raw[x, y, z - 2]
    if fault == "duplicate":
        raw[x, y - 1, z] = "redstone_torch"
    if fault == "extra_inside":
        lo = b["low"]
        q = next(
            (lo[0], lo[1], j)
            for j in range(lo[2], b["high"][2] + 1)
            if (lo[0], lo[1], j) not in raw
        )
        raw[q] = "blue_concrete"
    if fault == "missing_body":
        del raw[x, y, z]
    reg = l["registers"]["bank1.mem[0][0]"]
    if fault == "misoriented_bit":
        raw[tuple(reg["lock"])] = "repeater[facing=north]"
    if fault == "wrong_delay":
        raw[tuple(reg["q"])] = "repeater[facing=north,delay=4,powered=true]"
    if fault == "fake_lever":
        raw[lead] = "lever[facing=north,face=wall]"
    if fault == "mirrored_torch":
        inside = macrocheck._box(b)
        q = next(
            q
            for q, s in raw.items()
            if macrocheck._inside(q, inside)
            and s.startswith("redstone_wall_torch")
            and ("east" in s or "west" in s)
        )
        raw[q] = (
            raw[q].replace("east", "west")
            if "east" in raw[q]
            else raw[q].replace("west", "east")
        )
    with pytest.raises(ValueError, match="macro correspondence"):
        macrocheck.verify(project, l, raw)


@pytest.mark.parametrize(
    "item",
    [
        "layout.json",
        "fixture.json",
        "physical.json",
        "formal/proof.smt2",
        "formal/rtl/manifest.json",
        "formal/rtl/gold.sv",
        "mc_sram_8x4.lib",
        "mc_sram_8x4.svg",
        "bom.csv",
    ],
)
def test_manifest_authenticates_every_retained_view(project, tmp_path, item):
    out = shutil.copytree(project, tmp_path / "bad")
    path = out / "masters/mc_sram_8x4" / item
    with path.open("ab") as fp:
        fp.write(b"\n")
    with pytest.raises(ValueError, match="changed or missing view"):
        macrocheck.verify(out)


@pytest.mark.parametrize(
    "failure",
    ["hash", "manifest", "path", "proof", "target", "missing_view", "replaced_source"],
)
def test_rehashing_a_broken_master_still_fails_local_contract(
    project, tmp_path, failure
):
    out = shutil.copytree(project, tmp_path / "bad")
    folder = out / "masters/mc_sram_8x4"
    manifest = read(folder / "manifest.json")
    index = read(out / "library.json")
    if failure == "hash":
        index["masters"][0]["manifest_sha256"] = "f" * 64
    if failure == "manifest":
        manifest["blocks"] += 1
    if failure == "path":
        manifest["files"]["../outside"] = "0" * 64
    if failure == "missing_view":
        manifest["files"].pop("layout.json")
    if failure == "replaced_source":
        rel = "formal/rtl/gold.sv"
        (folder / rel).write_bytes(b"module different; endmodule")
        manifest["files"][rel] = hashlib.sha256((folder / rel).read_bytes()).hexdigest()
    if failure in ("proof", "target"):
        rel = "formal/equivalence.json"
        proof = read(folder / rel)
        if failure == "proof":
            proof["status"] = "UNKNOWN"
        else:
            proof["physical_graph_sha256"] = "0" * 64
        write(folder / rel, proof)
        manifest["files"][rel] = hashlib.sha256((folder / rel).read_bytes()).hexdigest()
    write(folder / "manifest.json", manifest)
    if failure != "hash":
        index["masters"][0]["manifest_sha256"] = hashlib.sha256(
            (folder / "manifest.json").read_bytes()
        ).hexdigest()
    write(out / "library.json", index)
    with pytest.raises(ValueError, match="macro correspondence"):
        macrocheck.verify(out)


@pytest.mark.parametrize(
    "top",
    [
        "banked_sram",
        "generated_banks",
        "inline_memory",
        "rom_to_ram",
        "indirect",
        "inline_lookup",
        "memory_engine",
    ],
)
def test_optional_assembled_java_world_on_disk(top):
    out = ROOT / "build" / "v2" / top
    archive = out / (top + ".zip")
    if not archive.is_file():
        pytest.skip("optional hierarchical V2 archive absent")
    layout = read(out / "layout.json")
    actual = anvil.read_blocks(
        archive, tuple(layout["low"]), tuple(layout["high"]), margin=0
    )
    report = macrocheck.verify(out, layout, actual)
    assert report == macrocheck.verify(out)
    assert report["instances"] == len(layout["instances"])
    assert report["state_bits"] == len(layout["registers"])


@pytest.mark.parametrize(
    "fault",
    ["hold", "high_clock", "lamp", "retained_bit", "wrong_final", "swapped_script"],
)
def test_cold_reload_rejects_wrong_or_unclocked_observation(tmp_path, fault):
    from minechip import verify as verify_v2

    src = ROOT / "build/v2/banked_sram"
    if not (src / "banked_sram.zip").is_file():
        pytest.skip("optional bundled cold reload fixture absent")
    out = shutil.copytree(src, tmp_path / "chip")
    layout = read(out / "layout.json")
    report = read(out / "report.json")
    program = read(out / "cold-program.json")
    stage = out / report["game"]["cold_reload"]["evidence"]
    coords = {tuple(b[:3]) for b in layout["blocks"]}
    case = [tuple(program["samples"][0])]
    assert verify_v2._cold(out, report, layout, case, coords)["clock_edges"] == 0
    if fault == "hold":
        program["samples"][1][2] = "0" * 64
    if fault == "high_clock":
        program["samples"][2][0] = program["samples"][2][0][:-1] + "1"
    if fault == "lamp":
        s = program["samples"][2][1]
        program["samples"][2][1] = str(1 - int(s[0])) + s[1:]
    if fault == "wrong_final":
        program["final_q"] = "0" * 64
    if fault == "retained_bit":
        audit = read(stage / "before.json")
        state = audit["idle"]["registers"]
        state[next(iter(state))] ^= 1
        write(stage / "before.json", audit)
    if fault == "swapped_script":
        script = stage / "test.txt"
        lines = script.read_text().splitlines()
        lines[-2], lines[-3] = lines[-3], lines[-2]
        script.write_text("\n".join(lines) + "\n")
    write(out / "cold-program.json", program)
    with pytest.raises(ValueError):
        verify_v2._cold(out, report, layout, case, coords)


@pytest.fixture(scope="module")
def controller(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys required for the controller masters")
    out = tmp_path_factory.mktemp("controller")
    name = "memory_engine"
    design = macro_rtl.split([SOURCE / (name + ".sv")], name, [], allow_registers=True)
    masters, _ = hierarchy.realize(design, {}, {}, out, 60000, proof_engine="yosys-z3")
    chip, _ = assembly.build(
        design, masters, read(ROOT / "src/minechip/pdk/weave26.json"), mirror="pair"
    )
    layout = chip.layout(name)
    layout.update(
        instances=chip.instances,
        core=chip.core,
        keepouts=chip.keepouts,
        memories=chip.memories,
        die={"low": chip.low, "high": chip.high},
        nets=[{"name": k, "paths": v} for k, v in chip.nets.items()],
    )
    write(out / "layout.json", layout)
    return out


def test_peripheral_readback_counts_storage_and_controller_separately(controller):
    data = read(controller / "layout.json")
    got = macrocheck.verify(controller)
    assert (got["storage_bits"], got["peripheral_bits"], got["state_bits"]) == (
        32,
        8,
        40,
    )
    blocks = lvs.layout_blocks(data)
    for event in data["events"]:
        p = tuple(event["source"])
        k, a = anvil._parse(blocks[p])
        a.update(open="true", powered="true")
        blocks[p] = k + "[" + ",".join(f"{i}={v}" for i, v in a.items()) + "]"
    assert macrocheck.verify(controller, data, blocks) == got


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_count",
        "unknown_q",
        "extra_column",
        "wrong_kind",
        "shifted_tap",
        "different_slave",
        "extra_field",
        "wrong_lock",
        "wrong_d",
        "missing_observer",
        "wrong_observer",
        "wrong_door",
        "wrong_q",
        "wrong_bulb",
        "wrong_comparator",
        "wrong_buffer",
        "missing_rise",
        "shorted_q",
    ],
)
def test_controller_return_has_a_unique_physical_owner(controller, fault):
    data = read(controller / "layout.json")
    blocks = lvs.layout_blocks(data)
    event = data["events"][0]
    reg = data["registers"][event["state"]]
    x, t, z = reg["q"]
    _, start, _ = event["receiver"]
    if fault == "wrong_count":
        data["memories"]["peripheral_bits"] -= 1
    if fault == "unknown_q":
        event["state"] = "alien"
    if fault == "extra_column":
        data["events"].append(dict(event))
    if fault == "wrong_kind":
        event["kind"] = "wall"
    if fault == "shifted_tap":
        event["destination"][1] += 1
    if fault == "different_slave":
        reg["slave"][0] += 1
    if fault == "extra_field":
        reg["master"] = reg["q"]
    if fault == "wrong_lock":
        reg["lock"][2] -= 1
    if fault == "wrong_d":
        reg["d"][2] += 1
    if fault == "missing_observer":
        del blocks[x, t - 1, z + 2]
    if fault == "wrong_observer":
        blocks[x, t - 2, z + 2] = "observer[facing=down]"
    if fault == "wrong_door":
        blocks[x, t, z + 2] = "iron_trapdoor[facing=north]"
    if fault == "wrong_q":
        blocks[x, t, z] = "repeater[facing=north,delay=2]"
    if fault == "wrong_bulb":
        blocks[x, start, z + 2] = "redstone_lamp"
    if fault == "wrong_comparator":
        blocks[x, start, z + 1] = "comparator[facing=south,mode=subtract]"
    if fault == "wrong_buffer":
        blocks[x, start, z] = "repeater[facing=north]"
    if fault == "missing_rise":
        del blocks[x, start + 3, z - 1]
    if fault == "shorted_q":
        data["registers"][data["events"][1]["state"]] = reg
    with pytest.raises(ValueError, match="macro correspondence"):
        macrocheck.verify(controller, data, blocks)
