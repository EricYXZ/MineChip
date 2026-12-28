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
    if count not in (24, 128, 256):
        raise ValueError("clocked camera expects a display word")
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
        width={24: 1280, 128: 960, 256: 1080}[count],
        height=800 if count == 24 else 1080,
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


def snake_plan(scene, spec):
    """Frame the first move and first growth on the signed, unmodified square board.

    Use the release trace only to choose trigger edges. The shot list carries
    camera coordinates and edge numbers, never a framebuffer or switch drive.
    """
    panel = scene["terminals"]["outputs"]
    if len(panel) != 256 or spec.get("inputs") != "0" * 9:
        raise ValueError("snake photos require a 16x16 zero-input board")
    x, y, z = panel[0]["pin"]
    for index, lamp in enumerate(panel):
        row, col = divmod(index, 16)
        if (
            lamp["name"] != f"led[{index}]"
            or tuple(lamp["pin"]) != (x - 2 * col, y - 2 * row, z)
            or lamp["facing"] != "north"
        ):
            raise ValueError("snake photos require the original north-facing lamp order")

    cfg = clocked_plan(scene, spec)
    # The CPU consumes the first fruit before the *next* food write appears
    # on the lamps. Trigger on the visible change, not the MMIO write cycle.
    changes = cfg["views"][2:5]
    counts = [spec["expected"][shot["edge"] - 1]["out"].count("1") for shot in changes]
    if counts != [4, 4, 5]:
        raise ValueError("snake trace lacks the initial body, first move or visible growth")

    # Give forced chunks time to load before RUN. A second view at the same
    # edge is taken while the integrated server is still frozen.
    views = [dict(cfg["views"][0], settleTicks=120, fov=72)]
    for i, change in enumerate(changes):
        views.append(dict(change, fov=65))
        if i != 1:
            edge = change["edge"]
            views.append(
                dict(
                    name=f"console-{edge:05d}",
                    pose=scene["views"]["console"],
                    edge=edge,
                    fov=72,
                    settleTicks=24,
                )
            )
    cfg.update(views=views, renderReadyTicks=6)
    return cfg
