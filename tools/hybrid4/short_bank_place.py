"""Placement-only screen, stopping before negotiation or routing any CPU."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from hashlib import sha256

from rededa.pnr import memory_mesh, near_place, negotiated, output_face, pixel_panel
from rededa.pnr import gated_word
from . import short_bank
from .bank_guard_study import _json
from .short_bank_proof import check


class _Complete(Exception):
    pass


def placement(plan, grid):
    """Allocate all real latches, bank pins and copy apertures, then stop."""
    c = plan.c
    nx, nz, nc = grid
    rejected = []
    proposal = None
    count = len(c.outputs)
    for rows in range(1, min(len(c.state) // nc, count) + 1):
        if count % rows or count // rows > nc:
            continue
        try:
            proposal = output_face.permutation(c, grid, rows)
            break
        except ValueError as err:
            rejected.append((rows, str(err)))
    if proposal is None:
        proposal = near_place.order(c, grid, distributed=True)
    result = dict(grid=grid, rejected_output_shapes=rejected)

    def contacts(pack):
        pixel_panel.switch_sites(pack, *pack.grid)
        near_place.read_contacts(pack)
        pack.distributed_io = True
        near_place.branch_inputs(pack)
        gated_word.validate(pack.plan.c, pack.sites)
        controls = set(c.ingress.inputs) & c.state.keys()
        ordinals = {n: i for i, n in enumerate(c.state)}
        all_areas = []
        for area in pack.areas.values():
            specimen = area.spec
            if isinstance(specimen, short_bank.Plan):
                # The actual obstacle model must match the eventual body,
                # including real folded taps and phase-adjusted literals.
                m = memory_mesh.near_bank.Array(replace(specimen, q_y=0), None)
                check(isinstance(m, short_bank.Array) and m.high[2] <= specimen.extent_z,
                      "memory obstruction pass selected another master")
                odd = {(x, z) for x, _, z in m.blocks if x % 2 and z % 2}
                reserved = near_place._clearance(specimen.rows, specimen.width, specimen.groups)[1]
                check(odd <= reserved, "a late interior tap consumes an unreserved aperture")
            all_areas.append(dict(
                rows=len(specimen.rows), width=specimen.width, plane=area.plane,
                left=area.left, right=area.right, north=area.z, back=area.back,
                clock_y=area.clock_y, aperture_rt=specimen.clock_delay_rt,
                mirrored=area.reflect_x is not None, folded=isinstance(specimen, short_bank.Plan),
                outlets=len(specimen.outputs),
                read_taps=list(specimen.read_taps),
                taps=sum(p is not None for p in specimen.read_taps),
            ))
        blocked = [name for name in controls if not near_place._eligible(
            c, pack.sites[name], pack.areas
        )]
        check(not blocked, "registered downward shaft intersects a real bank or ROM contact")
        check(len(pack.lower_pins) == len(set(pack.lower_pins.values())),
              "aliased lower receiver contacts")
        check(all((p[0] % 2 == p[1] % 2 == 0) for p in pack.lower_targets.values()),
              "off-lattice external write socket")
        result.update(
            status="PLACED", registers=len(pack.sites), receiving_registers=len(controls),
            gated_strips=len(getattr(c, "word_strips", {})), areas=all_areas,
            candidate_slots=sum(near_place._eligible(c, q, pack.areas) for q in pack.sites.values()),
            read_ports=len(pack.read_lanes), lower_drivers=len(pack.lower_pins),
            lower_targets=len(pack.lower_targets), clock_levels=sorted(a.clock_y for a in pack.areas.values()),
            aperture_rows=dict(sorted(Counter(pack.sites[n][1] for n in controls).items())),
            assigned_sha256=sha256(_json(sorted((ordinals[n], q) for n, q in pack.sites.items()))).hexdigest(),
        )
        raise _Complete

    try:
        negotiated.Packed(plan, nx, nz, nc, seed=17, iters=0, padding=1,
                          permutation=proposal, diagnose=True, escape=3, pinout=contacts)
    except _Complete:
        return result
    raise RuntimeError("placement callback was not invoked before routing")
