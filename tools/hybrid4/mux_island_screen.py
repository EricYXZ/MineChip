"""Offline, post-macro selector census and conditional fixed-boundary lower bound.

Create one self-contained study with --project DIE --bridge SIGNED_M3.
Replay needs only the study directory and the source tree. It never invokes
a solver, compiles RTL, writes to a signed project or launches a game.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from tools.weave3_micro.meter import digest

from . import lab_io as io, mesh_rescue_budget, mux_island as mux
from . import mux_island_material as material, mux_island_verify as verify
from .mesh_cut import require


def _copy(project, bridge, dest):
    for source in (project, bridge):
        require(not dest.resolve().is_relative_to(source.resolve())
                and not source.resolve().is_relative_to(dest.resolve()), "overlapping archive")
    dest.mkdir(parents=True, exist_ok=False)
    for base, local, files in (
        (project, "die", ("signoff.json", "process.json", "report.json", "route.json", "layout.json",
                          "domains.json", "program-rom.json")),
        (bridge, "bridge", ("selection.json", "costs.json", "timing/header.json", "timing/result.json")),
    ):
        for name in files:
            archive = dest / local / name
            archive.parent.mkdir(exist_ok=True, parents=True)
            if name in ("layout.json", "route.json", "report.json"):
                with (base / name).open("rb") as src, Path(str(archive) + ".gz").open("xb") as out:
                    with gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0,
                                       compresslevel=3) as encoded:
                        shutil.copyfileobj(src, encoded, 1 << 18)
            else:
                shutil.copyfile(base / name, archive)
                require(digest(base / name) == digest(archive), "changed archive input")


def _prices(folder):
    """Rebuild only the admitted bridge and account for its actual sections."""
    from . import bridge

    trial = io.read(folder / "timing/result.json")
    info = io.read(folder / "selection.json")
    record = io.read(folder / "costs.json")
    require(info["base"] == trial["base"] == io.BASE and trial["micro_pass"]
            and trial["game"] == "Java 26.4"
            and [g["order"] for g in trial["groups"] if g["valid"]] == ["ABBA", "BAAB"]
            and len(trial["adjacent_hz_gains"]) == 4 and min(trial["adjacent_hz_gains"]) > 0
            and all(trial["metrics"][k]["worst_jitter"] <= .1
                    and not trial["metrics"][k]["extra_edge_pairs"]
                    and not trial["metrics"][k]["outside_capture_edges"] for k in ("A", "B"))
            and trial["header_sha256"] == digest(folder / "timing/header.json")
            and record["timing_sha256"] == digest(folder / "timing/result.json")
            and record["selection_sha256"] == digest(folder / "selection.json")
            and record["classification"] == "PASS" and not record["observations_are_scored"],
            "unverified converter price reference")
    raw = record["sides"]["B"]["observed"]
    hw = bridge.build(record["width"], variant=info["variant"], span=record["span"])
    lanes = record["width"] // 4
    require(lanes and record["width"] == 4 * lanes and raw["all_combinations"]
            and raw["transfers"] and io.sha([[*p, state] for p, state in sorted(hw.blocks.items())])
            == info["boards"]["B"]["voxels_sha256"], "different bridge or missing cases")
    sections = {}
    for name, group, units in (
        ("adc", ("adc_shared", "adc_x", "adc_t"), 2 * lanes),
        ("dac", ("dac_a", "dac_i"), 2 * lanes),
        ("mux", ("mux",), lanes), ("selector", ("selector",), 1),
        ("sample", ("sample",), 2 * lanes), ("commit", ("commit",), 2 * lanes),
    ):
        calls = sum(sum(raw["sections"][k]["calls"]) for k in group)
        sections[name] = dict(blocks=sum(len(hw.sections[k]) for k in group) / units,
                              calls=calls / (units * raw["transfers"]))
    delays = raw["delay"]
    return dict(sections=sections, width=record["width"], lanes=lanes, span=record["span"],
                adc_rt=max(delays[s]["max_rt"] for s in ("bus_x_to_adc_x", "bus_t_to_adc_t")),
                dac_rt=max(delays[s]["max_rt"] for s in ("packed_a", "packed_i")),
                scope="M3 section sensitivity only, no routing or one-cycle timing claim")


def estimate(quantities, reference, depth):
    n = reference["lanes"]
    scale = {k: quantities[k] for k in ("adc", "dac", "mux")}
    scale.update(selector=sum((fan + n - 1) // n for _, fan in quantities["controls"]),
                 sample=scale["dac"], commit=scale["adc"])
    components = reference["sections"]
    aggregate = {metric: round(sum(components[k][metric] * amount for k, amount in scale.items()), 4)
                 for metric in ("blocks", "calls")}
    aggregate["interface_and_mask_rt"] = (reference["adc_rt"] + depth + reference["dac_rt"]
                                           if scale["adc"] else 0)
    return dict(units=scale, sensitivity=aggregate,
                unpriced_inverted_binary_taps=quantities["signed_bits"],
                unpriced="wire, geometry adapter, timing equalization and inversion tap costs")


def _record(path, content, replay):
    payload = json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if replay:
        require(gzip.decompress(path.read_bytes()) == payload, "changed mux extraction witness")
    else:
        with path.open("xb") as stream, gzip.GzipFile(filename="", fileobj=stream,
                                                     mode="wb", mtime=0) as out:
            out.write(payload)
    return sha256(payload).hexdigest()


def _choose(candidates, signatures, account, *, nested):
    """Prefer the largest privately owned footprint. No double-booked interiors."""
    singles = account.single()
    keys = []
    for i, choice in enumerate(candidates):
        estimate_blocks = sum(sum(singles.get(n, {}).values()) for n in choice.removed)
        keys.append((-estimate_blocks, -choice.depth, choice.roots, i))
    chosen, excluded, erased = [], set(), set()
    decisions = []
    for _, _, _, i in sorted(keys):
        group = candidates[i]
        external = set(group.controls)
        external.update(abs(k) for word in group.operands for k in word)
        folded = set(group.removed)
        available = folded - set(group.roots)
        deeper = {cut.root for e in group.words for cut in mux.paths(e)} & available
        if nested and (group.depth < 2 or not deeper):
            decisions.append((i, "NO_PRIVATE_NESTED_STAGE"))
            continue
        if (excluded.intersection(folded) or erased.intersection(group.gates)
                or erased.intersection(external)):
            decisions.append((i, "SHARED_OWNER"))
            continue
        excluded.update((*external, *group.gates))
        erased.update(folded)
        chosen.append(i)
        decisions.append((i, "ACCOUNTED"))
    packed = [(signatures[i], candidates[i].operands) for i in chosen]
    quantities = verify.network(packed)
    protected = {n for i in chosen for n in candidates[i].roots}
    parts = account.exclusive(erased, protected)
    result = dict(count=len(chosen), data_bits=4 * len(chosen), gates=len(erased),
                  depth=max((candidates[i].depth for i in chosen), default=0),
                  private=parts, old_credit=sum(parts.values()), new=quantities,
                  decisions=decisions)
    return result


def _deck(net, account, options, rates, params):
    trials, stats = mux.pack(net, options, depth=params["levels"])
    seen = set()
    for row in options.values():
        for cut in row:
            verify.verify_choice(net, cut)
            seen.add(cut)
    uses = net.uses()
    signatures = [verify.prove(net, island, seen, uses) for island in trials]
    selection, details = {}, {}
    for rule in ("nested", "all"):
        data = _choose(trials, signatures, account, nested=rule == "nested")
        details[rule] = data.pop("decisions")
        data.update(estimate(data["new"], rates, data["depth"]))
        selection[rule] = data
    union = material.loose(account)
    report = dict(inputs=len(net.free), endpoints=len(net.ports), gates=len(net.gates),
                  capture_bits=len(net.capture),
                  write_enable_ports=len({we for _, _, we in net.capture if we is not None}),
                  arcs=sum(len(g.args) for g in net.gates.values()), tables=len(seen),
                  scalar_cases=len(seen) * 8, shapes=stats,
                  all_material=dict(sorted(account.bound.items())), union_credit=union, **selection)
    require(all(a["old_credit"] <= union for a in selection.values()), "charged repeated physical cells")
    proof = dict(cuts=[asdict(c) for c in sorted(seen)], groups=[asdict(g) for g in trials],
                 decisions=details)
    return report, proof


def _lower(blocks, reports):
    catalogue = sum(r["union_credit"] for r in reports.values())
    bounds = dict(bare=blocks, catalogue_union=catalogue, free_catalogue_floor=blocks - catalogue)
    for rule in ("nested", "all"):
        selected = [r[rule] for r in reports.values()]
        old = sum(r["old_credit"] for r in selected)
        masks = sum(r["new"]["minimum_masks"] for r in selected)
        local = sum(r["sensitivity"]["blocks"] for r in selected)
        bounds[rule] = dict(old_credit=old, required_unique_subtractors=masks,
                            fixed_boundary_floor=blocks - old + masks,
                            bridge_section_blocks=local, residual_before_unpriced=round(old - local, 4))
    return bounds


def _electrodes(path):
    """Read only the physical state table preceding the canonical block array."""
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.rstrip() == '  "registers": {':
                break
        else:
            raise ValueError("missing physical register records")
        body = ["{"]
        for line in stream:
            if line.startswith("  },"):
                return tuple(json.loads("".join(body) + "}").values())
            body.append(line)
    raise ValueError("truncated physical state table")


def run(folder, *, project=None, bridge=None, levels=4, budget=80, frontier=5, exhaustive=False):
    folder = Path(folder)
    require((project is None) == (bridge is None), "need both a frozen bare die and admitted bridge")
    replay = project is None
    if not replay:
        _copy(Path(project), Path(bridge), folder)
    source = folder / "die"
    inventory = {p.relative_to(folder).as_posix(): digest(p)
                 for home in (source, folder / "bridge") for p in sorted(home.rglob("*"))
                 if p.is_file()}
    if replay:
        settings = io.read(folder / "settings.json")["search"]
    else:
        settings = (dict(levels=levels, exhaustive=True) if exhaustive
                    else dict(levels=levels, budget=budget, frontier=frontier))
    info = dict(format="minechip/mux-islands-1", search=settings, files=inventory)
    io.freeze(folder / "settings.json", info, replay)
    receipt = io.read(source / "signoff.json")
    require(receipt["lvs"] == "PASS" and receipt["formal"]["status"] == "PROVED",
            "unsigned placement or missing logical proof")
    for name in ("domains.json", "process.json", "program-rom.json"):
        require(receipt["bindings"][name] == digest(source / name), "unbound die inputs")
    domains = io.read(source / "domains.json")
    rates = _prices(folder / "bridge")
    require(all(rates[k] == domains["conversion"][k] for k in ("adc_rt", "dac_rt")),
            "domain constants differ from measured bridge")
    palette = io.read(source / "process.json")["palette"]
    from rededa.pnr.hex_program import contacts

    program = io.read(source / "program-rom.json")
    cells = {tuple(p) for _, _, p in contacts(program)}
    require(cells, "missing programmable array")
    proof, result = {}, {}
    with TemporaryDirectory(prefix="mux-witness-") as temp:
        layout = Path(temp) / "layout.json"
        with gzip.open(source / "layout.json.gz", "rb") as raw, layout.open("xb") as dest:
            shutil.copyfileobj(raw, dest, 1 << 18)
        require(digest(layout) == receipt["bindings"]["layout.json"], "changed physical material")
        route = gzip.decompress((source / "route.json.gz").read_bytes())
        require(sha256(route).hexdigest() == receipt["bindings"]["route.json"], "changed route")
        book = json.loads(route)
        preflight = json.loads(gzip.decompress((source / "report.json.gz").read_bytes()))
        offset = preflight["core"].get("chunk_fit", {}).get("offset", [0, 0])
        electrodes = _electrodes(layout)
        catalogues, decks, choices = {}, {}, {}
        for name, table, key in (("compute", book, "stages"),
                                 ("ingress", book["ingress"], "ingress_stages")):
            deck = decks[name] = mux.extract(table, list(mesh_rescue_budget.rows(layout, key)),
                                             electrodes=electrodes, offset=offset)
            if settings.get("exhaustive"):
                options, attempts = mux.exhaustive(deck.net)
            else:
                options, attempts = mux.discover(deck.net, frontier=settings["frontier"],
                                                 budget=settings["budget"])
            gates = {g for variants in options.values() for op in variants for g in op.gates}
            catalogues[name] = material.catalogue(deck, gates)
            require(not any((x + offset[0], y, z + offset[1]) in cells
                            for x, y, z in catalogues[name]), "MUX cut reaches a program contact")
            choices[name] = options, attempts
            print(name, attempts, "provisional sites", len(catalogues[name]), flush=True)
        blocks, ledgers = material.bind(catalogues, mesh_rescue_budget.rows(layout), offset, palette)
        require(blocks == receipt["blocks"], "wrong bare block population")
        for name, deck in decks.items():
            options, attempts = choices[name]
            row, witness = _deck(deck.net, ledgers[name], options, rates, settings)
            row["search"] = attempts
            proof[name] = _record(folder / (name + "-witness.json.gz"), witness, replay)
            result[name] = row
    bounds = _lower(blocks, result)
    report = dict(format=info["format"], status="ANALYSIS", production=False,
                  baseline=io.BASE, settings=digest(folder / "settings.json"),
                  program_contacts=len(cells), program_positions=io.sha(sorted(cells)),
                  calibration=rates, masks=verify.check_masks(), witnesses=proof, decks=result,
                  lower=bounds, target=350_000,
                  scope="catalogued mesh MUX cones only, original binary terminals and non-mesh placement fixed",
                  unverified=["new geometry", "independent physical LVS and RedProof", "timing", "Java"])
    return io.freeze(folder / "result.json", report, replay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--bridge", type=Path)
    parser.add_argument("--exhaustive", action="store_true",
                        help="enumerate every scalar three-essential-input cut without a search cap")
    for arg, default in (("levels", 4), ("budget", 80), ("frontier", 5)):
        parser.add_argument("--" + arg, type=int, default=default)
    print(run(**vars(parser.parse_args()))["lower"])
