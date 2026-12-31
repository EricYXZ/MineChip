"""True manual workload on either a frozen processor or its physical overlay.

Run each side in its own single-core process. All stimulus enters through
the external STEP lever. No intervention at an internal node is permitted.
"""

from __future__ import annotations

import gc
from hashlib import sha256
import json
from pathlib import Path

from rededa.pnr import near_bank_lvs
from rededa.verify import hybrid_timing, lvs

from . import (
    address_fast_receipt,
    address_fast_source,
    address_install,
    address_install_events,
    address_install_study,
    address_install_verify,
)
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _inventory, _read


def _base(project, original):
    raw = (project / "layout.json").read_bytes()
    check(sha256(raw).hexdigest() == original["layout_sha256"], "different physical die")
    chip = json.loads(raw)
    del raw
    blocks, pool = {}, {}
    for x, y, z, material, *_ in chip.pop("blocks"):
        check((x, y, z) not in blocks, "overlapping physical sites")
        blocks[x, y, z] = pool.setdefault(material, material)
    osc = (project / "osc.json").read_bytes()
    check(sha256(osc).hexdigest() == original["osc_sha256"], "different launch workload")
    return chip, blocks, json.loads(osc)


def _edit(blocks, overlay):
    changed = set()
    for x, y, z, was, after in overlay:
        p = x, y, z
        check(p not in changed and blocks.get(p) == was and was != after,
              "overlapping or stale installation delta")
        if after is None:
            del blocks[p]
        else:
            blocks[p] = after
        changed.add(p)


def measure(project, fast, installed, report, *, variant, reverse=False, count=None, replay=False):
    """Rebuild a released original, passive returns only, or a complete install."""
    check(variant in ("base", "returns", "guarded"), "unknown physical measurement")
    project, fast, installed, report = map(Path, (project, fast, installed, report))
    original = _read(fast / "original.json")
    projection = _read(fast / "projection.json")
    selected = _read(fast / "selection.json")["plan"]
    witness = _read(fast / "witness.json")
    source = _read(fast / "source.json")
    basis = _read(fast / "basis.json")
    site = _read(installed / "summary.json")
    check(site["status"] == "SCREENED" and site["frozen_sha256"] == sha256(_json(_inventory(fast))).hexdigest(),
          "an unverified or stale installation cannot be measured")
    chip, blocks, osc = _base(project, original)
    name = address_install.select(chip, original)
    before = chip["near_banks"][name]
    standalone, hold, contract, limits, approved = address_install_study._master(fast, projection)
    guarded = variant == "guarded"
    if guarded and "spacing" in site:
        from . import address_install_spacing as spacing

        master, hold = spacing.build(standalone[0], tuple(site["spacing"]["rows"]), limits)
        standalone = master, near_bank_lvs._probe(master)
    if variant != "base":
        check(address_fast_receipt.shell(blocks, selected["accepted"]) == witness
              and address_fast_receipt.verify(original, projection, selected, witness) == source["shape"],
              "different powered support geometry")
        _edit(blocks, selected["delta"])
    else:
        projection = original
    if guarded:
        plan = _read(installed / "plan.json")
        check(sha256(_json(plan)).hexdigest() == site["plan_sha256"], "edited placement plan")
        _edit(blocks, plan["overlay"])
        chip["registers"].update(plan["mapped_registers"])
        before.update(
            inputs={k: v["end"] for k, v in plan["inputs"].items()},
            outputs={k: v["start"] for k, v in plan["outputs"].items()},
            clock_delay_rt=hold.clock_delay_rt, blocks=len(hold.blocks),
        )
        del plan["overlay"]
    e = lvs.Extractor(chip, blocks)
    e.trace_devices()
    if guarded:
        address_install_verify._leads(e, plan)
        local, timing, nodes, gates = address_install_verify._phase(
            e, name, plan, standalone, hold, contract, limits,
        )
        check(_json(timing) == _json(site["audit"]["activation"]), "changed capture contract")
    physical = near_bank_lvs.extract(e)
    measured = hybrid_timing.audit(e, physical)
    if guarded:
        check(_json(measured) == _json(site["audit"]["measured"]),
              "the full timing audit differs before activity sampling")
    else:
        known = source["audit"]["before" if variant == "base" else "after"]
        check(sha256(_json(measured)).hexdigest() == known["measured_sha256"],
              "the full control die differs before activity sampling")
    check(_json(address_fast_source._slice(e, projection)) == _json(projection["devices"]),
          "changed registered source or initial address")
    if guarded:
        e.inputs_by_device.update(nodes)
        e.locks.update(gates)
        address_install_verify._static(e, standalone, hold, local, name)
    stats = physical.stats
    del physical, standalone, hold
    gc.collect()
    q_rt = approved["unguarded" if guarded else "baseline"]["q_read_max_rt"]
    if guarded and "spacing" in site:
        q_rt = site["spacing"]["master"]["q_read_max_rt"]
    check(guarded or q_rt == basis["baseline"]["q_read_max_rt"], "different reference memory delay")
    outcome = address_install_events.measure(
        e, stats, osc, projection, name, contract, q_read_max_rt=q_rt,
        guard=timing if guarded else None, reverse=reverse, count=count,
    )
    result = dict(
        format="minechip/address-install-meter-1", variant=variant,
        installed_sha256=sha256(_json(site)).hexdigest(), launch_sha256=projection["osc_sha256"],
        measurement=outcome, status="REJECT" if guarded and sum(outcome["extra_edges"].values())
        else "SCREENED",
    )
    _file(report, result, replay)
    return result


def compare(rows):
    """Require identical real runs and both update orders before quoting costs."""
    keys = {(record["variant"], record["measurement"]["reverse"]): record for record in rows}
    check(len(keys) == len(rows) == 6 and keys.keys() == {
        (variant, order) for variant in ("base", "returns", "guarded") for order in (True, False)
    }, "missing or duplicate physical samples")
    check(len({(r["installed_sha256"], r["launch_sha256"], r["measurement"]["trace_sha256"],
                r["measurement"]["edges"], r["measurement"]["period_gt"]) for r in rows}) == 1,
          "the measured processors did not run the same physical workload")
    result = {}
    for variant in ("base", "returns", "guarded"):
        a, b = (keys[variant, reverse]["measurement"] for reverse in (False, True))
        result[variant] = dict(
            calls=[r["measured"]["neighbor_calls"] for r in (a, b)],
            excess=[sum(r["extra_edges"].values()) for r in (a, b)],
            edges=a["edges"], peak=max(r["measured"]["peak_per_gt"] for r in (a, b)),
        )
    clean = not any(result["guarded"]["excess"])
    faster = all(proposed < base for proposed, base in zip(
        result["guarded"]["calls"], result["base"]["calls"], strict=True
    ))
    return dict(status="SCREENED" if clean and faster else "REJECT", cases=result, verdict="DEFER")
