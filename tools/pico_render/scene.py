"""Build, verify and render editable, self-contained PicoRV32 Blender scenes."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
import bpy

D = Path(__file__).resolve().parent
sys.path.insert(0, str(D))
import studio
from shapes import shape, build_master, preview_master

start = time.perf_counter()


def log(*values):
    print("MC", round(time.perf_counter() - start, 1), *values, flush=True)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check(ok, why):
    if not ok:
        raise ValueError(why)


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


def mesh_object(part, name, col, swatches):
    data = bpy.data.meshes.new(name)
    data.from_pydata(part.v, [], part.f)
    names = list(dict.fromkeys(part.m))
    matid = {key: i for i, key in enumerate(names)}
    for key in names:
        data.materials.append(swatches[key])
    ids = np.asarray([matid[v] for v in part.m], dtype=np.int32)
    data.polygons.foreach_set("material_index", ids)
    data.update()
    if data.validate(verbose=False, clean_customdata=False):
        raise RuntimeError(name + " mesh invalid")
    return studio.obj(col, name, data)


def instance_nodes(full, lite):
    node = bpy.data.node_groups.new("MC  |  lossless strip instances", "GeometryNodeTree")
    node.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    node.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    f = node.interface.new_socket(
        name="Detailed viewport", in_out="INPUT", socket_type="NodeSocketBool"
    )
    f.default_value = False

    def new(model, x, y, label):
        ob = node.nodes.new(model)
        ob.location = (x, y)
        ob.label = label
        return ob

    root = new("NodeGroupInput", -720, 350, "Placed strip origins")
    out = new("NodeGroupOutput", 510, 350, "PicoRV32 core")
    idx = new("GeometryNodeInputNamedAttribute", -130, -250, "Validated master ID")
    idx.data_type = "INT"
    idx.inputs["Name"].default_value = "mc_index"
    models = []
    for y, col in ((70, full), (-215, lite)):
        get = new("GeometryNodeCollectionInfo", -475, y, col.name)
        get.inputs["Collection"].default_value = col
        get.inputs["Separate Children"].default_value = True
        get.inputs["Reset Children"].default_value = True
        get.transform_space = "ORIGINAL"
        models.append(get)
    viewed = new("GeometryNodeIsViewport", -750, 90, "Use a lightweight preview")
    active = new("FunctionNodeBooleanMath", -462, 350, "Viewport only")
    active.operation = "NIMPLY"
    link = lambda a, b, c, d: node.links.new(a.outputs[b], c.inputs[d])
    link(viewed, 0, active, 0)
    link(root, "Detailed viewport", active, 1)
    switch = new("GeometryNodeSwitch", -193, 90, "Full geometry in final renders")
    switch.input_type = "GEOMETRY"
    link(active, 0, switch, "Switch")
    link(models[0], 0, switch, "False")
    link(models[1], 0, switch, "True")
    inst = new("GeometryNodeInstanceOnPoints", 128, 350, "Individual redstone parts")
    inst.inputs["Pick Instance"].default_value = True
    link(root, "Geometry", inst, "Points")
    link(switch, 0, inst, "Instance")
    link(idx, "Attribute", inst, "Instance Index")
    link(inst, "Instances", out, "Geometry")
    return node


def documents(info):
    doc = bpy.data.texts.new("PicoRV32 | 阅读说明")
    doc.write(
        "MineChip   /   PicoRV32\n\n"
        "01  主视图含 CPU、寄存器堆、8 × 32 位 RAM 和组合 ROM。\n"
        "06  仅显示 CPU 与寄存器堆，时钟和信号轨道裁至内部端点。\n"
        "05、09 是抽离逻辑层后的结构视图。10 仅保留新增的 RAM 与 ROM 体素。\n\n"
        "从窗口上方的 Scene 列表切换视图。按 F12 渲染详细器件。为便于旋转，"
        "实体视口默认显示简化的导线段。单独选择某层，在几何节点修改器启用 Detailed viewport "
        "即可切换。每一格对应 1 m。模型不带板卡外设、面板、装载器、开关或外部振荡器。\n\n"
        "这是一份来自同一物理版图的可视化切片，离开完整板卡无法独立运行。"
        "方块位置及开关状态来自数据源。机位、倒角、材质和摄影棚用于观察结构。\n\n"
    )
    doc.write(json.dumps(info, indent=2, ensure_ascii=False))


def create_geometry(info, instances, masters):
    """Place instanced meshes without ever realizing the million-block model."""
    swatches = studio.palette()
    templates = [shape(k) for k in info["palette"]]
    detailed = bpy.data.collections.new("Library | Detailed components")
    proxy = bpy.data.collections.new("Library | Viewport proxies")
    lengths = np.array(list(map(len, masters)), np.int64)
    tris = np.empty(len(masters), np.int64)
    for j, offsets in enumerate(masters):
        part = build_master(offsets, templates)
        ob = mesh_object(part, f"Part.{j:05d}", detailed, swatches)
        ob["block_count"] = len(offsets)
        ob["offsets"] = json.dumps(offsets, separators=(",", ":"))
        tris[j] = sum(len(face) - 2 for face in part.f)
        mesh_object(preview_master(part), f"Proxy.{j:05d}", proxy, swatches)
    log("templates", len(masters), "triangles", int(tris[instances[:, 3]].sum()))
    tree = instance_nodes(detailed, proxy)
    groups = {}
    for i, (owner, family, title) in enumerate(info["sections"]):
        if (owner, family) not in groups:
            prefix = {"CPU": 0, "RAM": 4, "ROM": 8}[owner]
            number = prefix + ("Signal", "Storage", "Returns", "Clock").index(family) + 1
            col = studio.collection(f"{number:02d}  |  {owner}  |  {family}")
            col["owner"], col["family"] = owner, family
            groups[owner, family] = col
        col = groups[owner, family]
        selected = instances[instances[:, 4] == i]
        points = np.ascontiguousarray(selected[:, [0, 2, 1]], dtype=np.float32)
        points[:, 1] *= -1
        points += np.asarray(studio.xyz(info, (0, 0, 0)), np.float32)
        indices = np.ascontiguousarray(selected[:, 3], dtype=np.int32)
        name = f"{owner} / {family} / {title}"
        mesh = bpy.data.meshes.new(name)
        mesh.vertices.add(len(points))
        mesh.vertices.foreach_set("co", points.ravel())
        attr = mesh.attributes.new(name="mc_index", type="INT", domain="POINT")
        attr.data.foreach_set("value", indices)
        mesh.update()
        ob = studio.obj(col, name, mesh)
        ob.modifiers.new("MineChip | Physical components", "NODES").node_group = tree
        ob["block_count"] = int(lengths[indices].sum())
        ob["section"] = i
    return groups


def expected(info, camera):
    owners = camera["owners"].split(",")
    families = camera["sections"].split(",") if camera["sections"] else None
    return sum(
        count
        for key, count in info["categories"].items()
        if (key.split("/")[0] in owners and (not families or key.split("/")[1] in families))
    )


def build(file, info, instances, masters, reference):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1
    groups = create_geometry(info, instances, masters)
    documents(info)
    studio.lighting()
    cameras = studio.cameras(info, reference)
    studio.configure(scene, 40, "CPU")
    scene["layout_sha256"] = info["layout_sha256"]
    scene["coordinates"] = "Minecraft (X,Y,Z) to Blender (X,-Z,Y) + mc_offset"
    scene["mc_offset"] = list(studio.xyz(info, (0, 0, 0)))
    scene["sample"] = info["sample"]
    scene["geometry_sha256"] = info["expanded_sha256"]
    scenes = []
    for j, camera in enumerate(cameras):
        shot = scene.copy() if j else scene
        for (owner, family), col in groups.items():
            if owner not in camera["owners"].split(",") or (
                camera["sections"] and family not in camera["sections"].split(",")
            ):
                shot.collection.children.unlink(col)
        shot.name = camera.name
        shot.use_fake_user = True
        shot.camera = camera
        shot["visible_blocks"] = expected(info, camera)
        shot.render.resolution_x = camera["width"]
        shot.render.resolution_y = camera["height"]
        shot.render.filepath = "//" + camera.name + ".png"
        scenes.append(shot)
    bpy.context.window.scene = scenes[0]
    for ob in scene.objects:
        ob.select_set(False)
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type != "VIEW_3D":
                continue
            view = area.spaces.active
            view.overlay.show_overlays = False
            view.clip_start, view.clip_end = 0.1, 9000
            view.region_3d.view_perspective = "CAMERA"
            view.region_3d.view_camera_zoom = -7
            view.region_3d.view_distance = 945
            view.region_3d.view_location = (0, 0, info["size"][1] / 2)
            view.camera = scenes[0].camera
            view.shading.type = "SOLID"
            view.shading.color_type = "MATERIAL"
            view.shading.show_cavity = False
    bpy.context.preferences.filepaths.save_version = 0
    check(
        "FINISHED" in bpy.ops.wm.save_as_mainfile(filepath=str(file), compress=True), "save failed"
    )
    log("saved", file.name, file.stat().st_size)


def audit(file, info, instances, masters):
    """Reopen, verify index order and prove all stored origins survived serialization."""
    bpy.ops.wm.open_mainfile(filepath=str(file), load_ui=False)
    check(not bpy.data.libraries, "unexpected external .blend library")
    check(
        not [im for im in bpy.data.images if im.filepath and not im.packed_file], "unpacked image"
    )
    library = bpy.data.collections["Library | Detailed components"]
    check(len(library.objects) == len(masters), "incomplete component library")
    for j, ob in enumerate(library.objects):
        check(ob.name == f"Part.{j:05d}", "instance index order changed")
        check(json.loads(ob["offsets"]) == masters[j], "master offsets changed")
        check(not ob.data.validate(verbose=False), f"invalid mesh in {ob.name}")
        check(all(ob.data.materials), f"missing material in {ob.name}")
    verified = {}
    for sc in bpy.data.scenes:
        check(sc.camera.name == sc.name, "invalid active camera")
        check(sc["geometry_sha256"] == info["expanded_sha256"], "stale geometry")
        check(sc["layout_sha256"] == info["layout_sha256"], "stale layout")
        count = sum(ob.get("block_count", 0) for ob in sc.objects)
        check(count == expected(info, sc.camera) == sc["visible_blocks"], "unexpected view count")
        verified[sc.name] = {
            "cells": count,
            "pixels": [sc.render.resolution_x, sc.render.resolution_y],
            "type": sc.camera.data.type,
            "ortho_scale": sc.camera.data.ortho_scale,
            "location": list(sc.camera.location),
            "rotation": list(sc.camera.rotation_quaternion),
        }
    scene = bpy.data.scenes["01_Axonometric"]
    seen = set()
    for ob in scene.objects:
        if "section" not in ob:
            continue
        group = ob["section"]
        check(group not in seen, "duplicate section")
        seen.add(group)
        rows = instances[instances[:, 4] == group]
        points = np.empty((len(rows), 3), np.float32)
        ids = np.empty(len(rows), np.int32)
        ob.data.vertices.foreach_get("co", points.ravel())
        ob.data.attributes["mc_index"].data.foreach_get("value", ids)
        points -= np.asarray(studio.xyz(info, (0, 0, 0)), np.float32)
        points[:, 1] *= -1
        check(np.array_equal(points[:, [0, 2, 1]], rows[:, :3]), "origin changed")
        check(np.array_equal(ids, rows[:, 3]), "instance ID changed")
    check(len(seen) == len(info["sections"]), "lost component sections")
    check(verified["06_CPU"]["cells"] == info["cpu"]["blocks"], "CPU-only count changed")
    check(verified["01_Axonometric"]["cells"] == info["blocks"], "assembly count changed")
    log("PASS", len(masters), "meshes", len(instances), "placements", len(verified), "views")
    return verified


def audit_parts(scripts, info):
    """Run the optional Blender asset checker on each distinct source state."""
    sys.path.insert(0, str(scripts))
    import qa_check

    bpy.ops.wm.read_factory_settings(use_empty=True)
    swatches = studio.palette()
    col = studio.collection("Single-cell QA")
    result = []
    for i, state in enumerate(info["palette"]):
        ob = mesh_object(shape(state), f"Cell.{i:03d}", col, swatches)
        ob.location.z = -min(v.co.z for v in ob.data.vertices)
        bpy.context.view_layer.update()
        test = qa_check.run(objects=[ob.name], profile="render", uv=False, eps=0.0001, tol=0.012)
        result.append(
            {"state": state, **{k: test[k] for k in ("pass", "errors", "warnings", "skipped")}}
        )
        bpy.data.objects.remove(ob, do_unlink=True)
    return result


def render(args, info, verified):
    target = args.folder / args.output
    target.mkdir(exist_ok=True, parents=True)
    for number in map(int, args.render.split(",")):
        shot = next(s for s in bpy.data.scenes if s.name.startswith(f"{number:02d}_"))
        studio.configure(shot, args.samples, args.device)
        # Separate scenes share topology, but should never retain one BVH per view.
        shot.render.use_persistent_data = False
        shot.cycles.use_auto_tile = False
        dim = verified[shot.name]["pixels"]
        scale = min(1, args.cap / dim[0]) if args.cap else 1
        size = [round(v * scale) for v in dim]
        shot.render.resolution_x, shot.render.resolution_y = size
        image = target / (shot.name + ".png")
        shot.render.filepath = str(image)
        log("render", shot.name, size, args.samples, "samples")
        t = time.perf_counter()
        status = bpy.ops.render.render(write_still=True, scene=shot.name)
        check("FINISHED" in status and image.is_file(), "could not render " + shot.name)
        seconds = round(time.perf_counter() - t, 2)
        log("PASS", image.name, image.stat().st_size, "bytes", seconds, "s")
        save(
            image.with_suffix(".json"),
            {
                **verified[shot.name],
                "pixels": size,
                "device": args.device,
                "engine": shot.render.engine,
                "max_samples": args.samples,
                "seconds": seconds,
                "layout_sha256": info["layout_sha256"],
                "geometry_sha256": info["expanded_sha256"],
                "image_sha256": sha(image),
                "version": bpy.app.version_string,
            },
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--reference", type=Path, help="baseline geometry folder for matched views")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--qa", type=Path, help="optional directory containing qa_check.py")
    parser.add_argument("--render", help="comma-separated camera numbers")
    parser.add_argument("--output", default="stills")
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument("--cap", type=int, default=0, help="preview width, 0 for full-size")
    parser.add_argument("--device", default="CPU", choices=("CPU", "OPTIX", "CUDA", "METAL", "HIP"))
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])
    args.folder = base = args.folder.resolve()
    info = json.loads((base / "board.json").read_bytes())
    check(sha(base / "instances.npy") == info["instances_sha256"], "instance file changed")
    check(sha(base / "masters.json") == info["masters_sha256"], "template file changed")
    masters = json.loads((base / "masters.json").read_bytes())
    instances = np.load(base / "instances.npy", allow_pickle=False)
    dest = base / "PicoRV32.blend"
    if args.build:
        reference = json.loads(((args.reference or base) / "board.json").read_bytes())
        check(info["input_sha256"] == reference["input_sha256"], "different input HDL")
        build(dest, info, instances, masters, reference)
    shots = audit(dest, info, instances, masters)
    save(base / "scenes.json", {"blend_sha256": sha(dest), "shots": shots})
    if args.render:
        render(args, info, shots)
    if args.qa:
        tests = audit_parts(args.qa.resolve(), info)
        save(base / "components.json", tests)
        failures = [test for test in tests if not test["pass"] or test["errors"] or test["skipped"]]
        check(not failures, repr(failures[:3]))
        log("PASS", len(tests), "component states")


if __name__ == "__main__":
    main()
