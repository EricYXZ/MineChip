"""Clock-triggered viewpoints. Shared by the game rig and the standalone reader."""


def clocked_plan(scene, spec, *, full=False):
    """Take a real frame after each changed output word on a RUN-only copy."""
    if spec.get("reset") or set(spec.get("inputs", "")) != {"0"}:
        raise ValueError("clocked shots require a zero-input power-on board")
    views = scene["views"]
    shots = [
        dict(name="panel", pose=views["console"], edge=0, settleTicks=100),
        dict(name="programmer", pose=views["pins"], edge=0, settleTicks=40),
    ]
    if not spec.get("expected"):
        raise ValueError("clocked camera needs sampled states")
    count = len(spec["expected"][0]["out"])
    lamps = scene.get("terminals", {}).get("outputs", [])
    if not count or (lamps and len(lamps) != count):
        raise ValueError("clocked camera expects one sample bit per display terminal")
    width, height = scene.get("capture_size", (1080, 1080))
    if any(type(v) is not int or not 1 <= v <= 8192 for v in (width, height)):
        raise ValueError("invalid camera resolution")
    last = "0" * count
    for edge, row in enumerate(spec["expected"], 1):
        value = row["out"]
        if len(value) != count or set(value) - set("01"):
            raise ValueError("clocked camera expects equal-length binary outputs")
        if value != last:
            shots.append(dict(name=f"edge-{edge:05d}", pose=views["outputs"], edge=edge))
            last = value
    if not 2 < len(shots) <= 130:
        raise ValueError("expected 1..128 changes of the display")
    if full:
        shots.append(dict(name="live-console", pose=views["console"], edge=shots[-1]["edge"]))
    return dict(
        clocked=True,
        views=shots,
        width=width,
        height=height,
        renderDistance=4,
        renderReadyTicks=3,
        maxRenderTicks=3600,
        timeoutSeconds=3600,
        heapMB=1536,
        settleTicks=12,
        nightVision=True,
        time=5500,
        gamma=0.5,
    )
