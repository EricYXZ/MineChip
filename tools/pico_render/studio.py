"""Fixed studio and projection for before/after photographs of the routed board."""

from itertools import product
from math import radians, sin, cos, ceil

import bpy
from mathutils import Vector, Quaternion
from shapes import SWATCHES


def rgb(web, gain=1.0):
    srgb = [int(web[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [gain * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4) for v in srgb]
    return (*linear, 1.0)


def link(nt, a, out, b, inp):
    nt.links.new(a.outputs[out], b.inputs[inp])


def shader(key, color, metal, rough):
    mat = bpy.data.materials.new("MC  |  " + key)
    mat.use_nodes = True
    mat.diffuse_color = rgb(color)
    if hasattr(mat.cycles, "emission_sampling"):
        mat.cycles.emission_sampling = "NONE"
    nt = mat.node_tree
    sh = nt.nodes.get("Principled BSDF")
    out = nt.nodes.get("Material Output")
    sh.location = (0, 120)
    out.location = (490, 120)
    sh.inputs["Base Color"].default_value = rgb(color)
    sh.inputs["Metallic"].default_value = metal
    sh.inputs["Roughness"].default_value = rough
    sh.inputs["IOR"].default_value = 1.47
    if key.endswith("_G"):
        sh.inputs["Coat Weight"].default_value = 0.34
        sh.inputs["Coat Roughness"].default_value = 0.2
        clear = nt.nodes.new("ShaderNodeBsdfTransparent")
        clear.location = (0, -750)
        clear.inputs["Color"].default_value = (0.84, 0.89, 0.95, 1)
        mix = nt.nodes.new("ShaderNodeMixShader")
        mix.location = (250, 110)
        mix.inputs[0].default_value = 0.25
        link(nt, sh, 0, mix, 1)
        link(nt, clear, 0, mix, 2)
        link(nt, mix, 0, out, "Surface")
    if key in ("ember", "hot", "lineOn"):
        sh.inputs["Emission Color"].default_value = rgb(
            {"ember": "ff240d", "hot": "ff8d28", "lineOn": "ff2d11"}[key]
        )
        sh.inputs["Emission Strength"].default_value = {"ember": 2.3, "hot": 4.25, "lineOn": 0.85}[
            key
        ]
    if key in (
        "cyan",
        "red",
        "magenta",
        "orange",
        "blue",
        "yellow",
        "black",
        "steel",
        "anodized",
        "porcelain",
        "shaft",
        "shaftLight",
        "brick",
    ):
        geom = nt.nodes.new("ShaderNodeNewGeometry")
        geom.location = (-1130, 100)
        mul = nt.nodes.new("ShaderNodeVectorMath")
        mul.operation = "SCALE"
        mul.location = (-920, 100)
        mul.inputs["Scale"].default_value = 16
        flat = nt.nodes.new("ShaderNodeVectorMath")
        flat.operation = "FLOOR"
        flat.location = (-730, 100)
        noise = nt.nodes.new("ShaderNodeTexWhiteNoise")
        noise.location = (-515, 100)
        ramp = nt.nodes.new("ShaderNodeMixRGB")
        ramp.blend_type = "MIX"
        ramp.location = (-260, 100)
        ramp.inputs[1].default_value = rgb(color, 0.82)
        ramp.inputs[2].default_value = rgb(color, 1.14)
        link(nt, geom, "Position", mul, 0)
        link(nt, mul, 0, flat, 0)
        link(nt, flat, 0, noise, 0)
        link(nt, noise, 0, ramp, 0)
        link(nt, ramp, 0, sh, "Base Color")
    return mat


def palette():
    return {k: shader(k, *v) for k, v in SWATCHES.items()}


def collection(name):
    col = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(col)
    return col


def obj(col, name, data):
    ob = bpy.data.objects.new(name, data)
    col.objects.link(ob)
    return ob


def aim(ob, point):
    ob.rotation_mode = "QUATERNION"
    ob.rotation_quaternion = (Vector(point) - ob.location).to_track_quat("-Z", "Y")


def lighting():
    """Same large area sources on both boards, anchored to the original stage."""
    rig = collection("20  |  Studio")
    world = bpy.data.worlds.new("Studio fill")
    bpy.context.scene.world = world
    world.use_nodes = True
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = rgb("ccdafa")
    background.inputs["Strength"].default_value = 0.40

    def area(name, xyz, color, power, width, height):
        data = bpy.data.lights.new(name, "AREA")
        data.color = rgb(color)[:3]
        data.energy = power
        data.shape = "RECTANGLE"
        data.size, data.size_y = width, height
        lamp = obj(rig, name, data)
        lamp.location = xyz
        aim(lamp, (0, 0, 74))

    area("Key  |  Ceramic", (-375, 456, 825), "fff1dd", 8.5e6, 560, 440)
    area("Fill  |  Sky", (505, 114, 420), "badcff", 4.5e6, 450, 380)
    area("Rim  |  Cyan", (-110, -510, 430), "a9dafa", 7.4e6, 490, 165)
    area("Edge  |  Apricot", (410, -430, 260), "ffd097", 2.45e6, 335, 135)
    area("West", (-1980, -180, 188), "ffe2c1", 22e6, 1200, 460)
    area("North", (162, 2022, 179), "e1eeff", 26.6e6, 1560, 594)
    area("East", (1954, -333, 163), "ffd9a9", 15e6, 1320, 470)
    area("South", (-1160, -1608, 222), "a1d3ff", 13.6e6, 1360, 530)
    surface = bpy.data.meshes.new("Graphite surface")
    surface.from_pydata(
        [(-6200, -6200, 0), (6200, -6200, 0), (6200, 6200, 0), (-6200, 6200, 0)],
        [],
        [(0, 1, 2, 3)],
    )
    stage = obj(rig, "Graphite table", surface)
    stage.location.z = -1.1
    # A pure matte floor also avoids the rectangular specular reflection of
    # the long side lights at the grazing angles used for the profile views.
    finish = bpy.data.materials.new("MC  |  Graphite")
    finish.use_nodes = True
    finish.diffuse_color = rgb("1e2936")
    nt = finish.node_tree
    matte = nt.nodes.new("ShaderNodeBsdfDiffuse")
    matte.inputs["Color"].default_value = finish.diffuse_color
    matte.inputs["Roughness"].default_value = 0.5
    link(nt, matte, 0, nt.nodes["Material Output"], "Surface")
    nt.nodes.remove(nt.nodes["Principled BSDF"])
    surface.materials.append(finish)
    return rig


def xyz(info, block):
    x, y, z = block
    lo = info["die"]["low"]
    hi = info["die"]["high"]
    return Vector((x - (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2 - z, y - lo[1]))


def cameras(info, reference):
    """Fit locked orthographic cameras to the *same* envelope for both boards."""
    col = collection("21  |  Cameras")
    cameras = []
    X, H, Z = reference["size"]
    shared = Vector((0, 0, (H - 1) / 2))
    x, h, z = info["size"]
    center = Vector((0, 0, (h - 1) / 2))

    def make(
        name,
        dims,
        azimuth,
        tilt,
        *,
        target=shared,
        distance=None,
        focal=None,
        aperture=None,
        frame=(X, H, Z),
        margin=0.055,
        sections=(),
        owners=("CPU", "RAM", "ROM"),
    ):
        width, height = dims
        target = Vector(target)
        a, b = radians(azimuth), radians(tilt)
        normal = Vector((sin(a) * cos(b), -cos(a) * cos(b), sin(b)))
        data = bpy.data.cameras.new(name)
        cam = obj(col, name, data)
        cam.location = target + normal
        aim(cam, target)
        if tilt == 90:
            cam.rotation_quaternion = Quaternion()
        q = cam.rotation_quaternion.inverted()
        corners = [
            q @ Vector((u * frame[0] / 2, v * frame[2] / 2, w * frame[1] / 2))
            for u, v, w in product((-1, 1), repeat=3)
        ]
        span = max(max(abs(p.x), abs(p.y) * width / height) for p in corners) * 2
        data.sensor_fit = "HORIZONTAL"
        data.sensor_width = 36
        data.clip_start, data.clip_end = 0.10, 9000
        if focal is None:
            data.type = "ORTHO"
            data.ortho_scale = 8 * ceil((span / (1 - 2 * margin)) / 8)
            distance = 1520
        else:
            data.lens = focal
            if distance is None:
                # Scan the projected corner envelope for an off-axis frame.
                left, right = max(v.z for v in corners) + 0.5, 8500
                for _ in range(40):
                    d = (left + right) * 0.5
                    us = [focal / 36 * p.x / (d - p.z) for p in corners]
                    vs = [focal / 36 * p.y / (d - p.z) for p in corners]
                    if (
                        max(max(us) - min(us), (max(vs) - min(vs)) * width / height)
                        < 1 - 2 * margin
                    ):
                        right = d
                    else:
                        left = d
                distance = d
                data.shift_x = (max(us) + min(us)) * 0.5
                data.shift_y = (max(vs) + min(vs)) * 0.5
        cam.location = target + distance * normal
        if aperture:
            data.dof.use_dof = True
            data.dof.focus_distance = distance
            data.dof.aperture_fstop = aperture
            data.dof.aperture_blades = 8
        data.display_size = 10
        cam["width"], cam["height"] = dims
        cam["sections"] = ",".join(sections)
        cam["owners"] = ",".join(owners)
        cameras.append(cam)

    make("01_Axonometric", (4160, 2640), -42, 27)
    make("02_Plan", (4096, 4096), 0, 90)
    make("03_Profile", (4800, 1792), 180, 4.9)
    make("04_Assembly", (4608, 3072), 141, 30.5, target=center, focal=106, frame=(x, h, z))
    make("05_Returns", (4320, 1710), 91, 6.5, sections=("Storage", "Returns"))
    make("06_CPU", (4160, 2640), -42, 27, owners=("CPU",))
    bit = xyz(info, info["anchors"]["cpu.cpuregs[1][0]"]["slave"])
    # The lowered register bank sits beneath other return columns. Look
    # in from the free edge so the master/slave contacts remain visible.
    interior = len(info["register_y"]) > 1
    make(
        "07_Register",
        (3840, 2400),
        -145 if interior else 136,
        32 if interior else 30,
        target=bit + Vector((-1.55, 0, -0.47) if interior else (3, -2, -1)),
        distance=30 if interior else 41,
        focal=77 if interior else 73,
        aperture=0.32 if interior else 0.38,
    )
    make(
        "08_Clock",
        (3840, 2400),
        41,
        39,
        target=Vector((x * 0.105, z * 0.085, h - 5)),
        distance=93,
        focal=68,
        aperture=0.58,
    )
    make("09_Storage", (4160, 2640), -42, 27, sections=("Clock", "Storage", "Returns"))
    make("10_Memory", (4160, 2640), -42, 27, owners=("RAM", "ROM"))
    return cameras


def configure(sc, samples=48, device="OPTIX"):
    sc.render.engine = "CYCLES"
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.image_settings.color_depth = "8"
    sc.render.image_settings.compression = 15
    sc.render.use_sequencer = False
    sc.render.pixel_aspect_x = 1
    sc.render.pixel_aspect_y = 1
    sc.render.use_persistent_data = True
    sc.render.dither_intensity = 1
    sc.render.resolution_percentage = 100
    sc.render.use_border = False
    sc.view_settings.view_transform = "AgX"
    sc.view_settings.look = "AgX - Medium High Contrast"
    sc.view_settings.exposure = 0.20
    sc.cycles.samples = samples
    sc.cycles.preview_samples = 8
    sc.cycles.max_bounces = 2
    sc.cycles.diffuse_bounces = 1
    sc.cycles.glossy_bounces = 2
    sc.cycles.transparent_max_bounces = 4
    sc.cycles.transmission_bounces = 1
    sc.cycles.caustics_reflective = False
    sc.cycles.caustics_refractive = False
    sc.cycles.use_light_tree = False
    sc.cycles.sample_clamp_indirect = 3
    sc.cycles.use_denoising = True
    sc.cycles.denoiser = "OPENIMAGEDENOISE"
    sc.cycles.denoising_use_gpu = False
    sc.cycles.use_adaptive_sampling = bool(samples >= 14)
    sc.cycles.adaptive_threshold = 0.025
    sc.cycles.adaptive_min_samples = 12
    sc.cycles.filter_width = 1.35
    sc.cycles.device = "CPU"
    if device != "CPU":
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = device
        prefs.refresh_devices()
        for d in prefs.devices:
            d.use = d.type == device
        for d in prefs.devices:
            if d.use:
                sc.cycles.device = "GPU"
                print("Device", d.name, d.type, flush=True)
        if sc.cycles.device != "GPU":
            raise RuntimeError("No active GPU for " + device)
    bpy.context.view_layer.update()
