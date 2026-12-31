"""Verify a placement/route witness without running its placement or routing algorithm.

Read each accepted exchange as an explicit permutation of the frozen slots.
Independently rebuild the arrival bound, capture spreads and unchanged logic.
For unfinished routes, check all branch directions and resolve every contested
contact back to its users. A rejected physical run remains a rejected run.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from tools.weave3_micro.meter import digest

from . import lab_io as io, mesh_local_probe as probe
from .mesh_cluster_screen import evidence, read_pair
from .mesh_cut import require
from .mesh_cut_request import Archive
from .mesh_rescue import Geometry, excess


def _cost(slots, heights, a, b):
    ra, x, z, _, _ = slots[a]
    rb, _, _, u, v = slots[b]
    require(rb > ra, "non-advancing wire after exchange")
    horizontal = (abs(x - u) + abs(z - v)) // 2
    return rb - ra, horizontal, horizontal + (heights[2 * rb - 1] - heights[2 * ra]) // 2


def _arrival(net, slots):
    values = dict.fromkeys(net.free, 0)
    for b, gate in net.gates.items():
        values[b] = 1 + int(gate.inv) + max(
            values[a] + _cost(slots, net.heights, a, b)[2] for a in gate.args)
    ports = {p: values[p] for p in net.ports}
    groups = defaultdict(set)
    for _, d, we in net.capture:
        if we is None:
            groups[False, d].add(d)
        else:
            require(slots[d][0] == slots[we][0], "changed capture phase")
            groups[True, we].update((d, we))
    widths = {k: max(ports[p] for p in members) - min(ports[p] for p in members)
              for k, members in groups.items()}
    return ports, widths


def _journal(archive, config, entries):
    net = archive.net
    slots = {n: (net.rank[n], *net.positions[n]) for n in net.rank}
    incidence = defaultdict(set)
    for b, gate in net.gates.items():
        for a in gate.args:
            incidence[a].add((a, b))
            incidence[b].add((a, b))
    original = slots.copy()
    eta, skew = _arrival(net, original)
    mobile = set(net.gates) - set(net.ports)
    accepted = 0
    for pairs, status, price in entries:
        if status not in ("RETIME", "EXCHANGE"):
            require(status in {"BACKWARD", "PHASE", "LATE_PORT", "CAPTURE_SPREAD", "PEAK",
                               "DENSITY", "DIRECT_XZ", "DIRECT_RT", "TREE", "SHORT_ARM"},
                    "unknown rejection status")
            continue
        touched = {n for pair in pairs for n in pair}
        require(1 <= len(pairs) <= 2 and len(touched) == 2 * len(pairs)
                and touched <= mobile and price < 0, "invalid committed movement")
        moved = False
        arms = set().union(*(incidence[k] for k in touched))
        previous = {arc: _cost(slots, net.heights, *arc) for arc in arms}
        for a, b in pairs:
            delta = abs(slots[a][0] - slots[b][0])
            require(net.gates[a].inv == net.gates[b].inv and delta % 2 == 0
                    and delta <= config["rank_radius"], "invalid slot phase or polarity")
            moved |= bool(delta)
            slots[a], slots[b] = slots[b], slots[a]
        require(moved == (status == "RETIME"), "unreported rank movement")
        fresh = {arc: _cost(slots, net.heights, *arc) for arc in arms}
        if config.get("guard"):
            for arc, (span, flat, direct) in previous.items():
                updated, dist, actual = fresh[arc]
                require(span != 1 or updated == 1, "removed one-rank contact")
                if span == 1 or updated == 1:
                    require(dist <= flat and actual <= direct, "short contact lengthened")
            for field in (1, 2):
                require(sum(q[field] for q in fresh.values())
                        <= sum(q[field] for q in previous.values()), "direct length regression")
            require(sum(q[1] for q in fresh.values() if q[0] == 1)
                    <= sum(q[1] for q in previous.values() if q[0] == 1), "shallow demand rose")
        accepted += 1
    final, spread = _arrival(net, slots)
    require(all(final[p] <= eta[p] for p in eta) and all(spread[k] <= skew[k] for k in skew),
            "late transfer or wider write aperture")
    require(Counter(slots.values()) == Counter(original.values()), "new or missing slot")
    changed = {n for n, value in slots.items() if value != original[n]}
    return slots, changed, dict(
        committed=accepted, attempts=len(entries), changed=len(changed), terminals=len(final),
        captures=len(net.capture), capture_groups=len(skew), worst=max(final.values()),
        aggregate=sum(final.values()), spread=sum(spread.values()))


def _compare(archive, current, slots, order):
    require(sorted(order) == sorted(slots) and len(order) == len(current.net.rank),
            "non-bijective physical correspondence")
    require((current.shelves, current.obstacles, current.grid, current.depth,
             current.rounds, current.seed)
            == (archive.shelves, archive.obstacles, archive.grid, archive.depth,
                archive.rounds, archive.seed), "changed solve budget or physical frame")
    require(current.prices == tuple(archive.prices[n - 1] for n in order if archive.prices),
            "different switching price")
    free, pins = set(archive.net.free), set(archive.net.ports)
    decoded = current.net
    for index, expected in enumerate(order, 1):
        require((decoded.rank[index], *decoded.positions[index]) == slots[expected],
                "serialized placement differs from transaction ledger")
        require((index in decoded.free, index in decoded.ports) == (expected in free, expected in pins),
                "floating or missing signal boundary")
        if expected in free:
            continue
        got, want = decoded.gates[index], archive.net.gates[expected]
        require(got.inv == want.inv and tuple(order[k - 1] for k in got.args) == want.args,
                "altered driver polarity or ordered gate inputs")


def _contested(board, order, changed):
    conflicts = []
    for p, owners in sorted(board.disputes.items()):
        touched, participants = False, []
        for net in sorted(owners):
            for i in board.users(p, net):
                a = order[board.source[i] - 1]
                b = order[-board.sink[i] - 1]
                start, stop = board.ends[i]
                tag = next(code for cell, code, _ in board.material(i, board.paths[i]) if cell == p)
                participants.append(dict(arc=i, source=a, sink=b, diode=tag < 0,
                                         ranks=(stop // board.area - start // board.area + 1) // 2))
                touched |= bool(changed.intersection((a, b)))
        conflicts.append(dict(point=board.point(p), touches_moved=touched,
                              participants=participants))
    return conflicts


def run(source, screen, routed, folder, *, replay=False):
    source, screen, routed, folder = map(Path, (source, screen, routed, folder))
    require(all(not folder.resolve().is_relative_to(p.resolve()) for p in (source, screen, routed)),
            "audit overlaps an input")
    pair = read_pair(source)
    config = io.read(screen / "settings.json")
    preparation = io.read(screen / "result.json")
    contract = io.read(routed / "settings.json")
    actual = io.read(routed / "result.json")
    require(config["proof"] == digest(source / "receipt.json")
            and config["source_hashes"] == evidence(source, io.read(source / "receipt.json"))
            and preparation["settings"] == digest(screen / "settings.json")
            and contract["screen"] == digest(screen / "result.json")
            and actual["settings"] == digest(routed / "settings.json"), "broken evidence chain")
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    results = {}
    for name, archive in pair.items():
        ledger, sequence = screen / f"{name}-journal.json", screen / f"{name}-order.json"
        request, solution = screen / (name + ".mesh"), routed / name
        row, seen = preparation["observations"][name], actual["observations"][name]
        require(row["journal"] == digest(ledger) and row["slots"] == digest(sequence)
                and row["source"] == digest(source / (name + ".mesh"))
                and row == io.read(screen / f"{name}-screen.json")
                and row["request"] == digest(request) == contract["sources"][name]
                and seen["native"] == digest(solution / "solve.json"), "altered physical evidence")
        slots, changed, metrics = _journal(archive, config["config"], io.read(ledger))
        require(metrics["committed"] == row["accepted"] and metrics["changed"] == row["changed_slot"]
                and metrics["attempts"] == row["attempts"] <= config["config"]["trials"]
                and metrics["aggregate"] == row["after"]["endpoint_sum"]
                and metrics["spread"] == row["after"]["group_spread_sum"],
                "placement receipt disagrees with independent accounting")
        order = io.read(sequence)
        code = request.read_bytes()
        require(not probe._split(code)[1], "native request contained prior paths")
        _compare(archive, Archive.decode(code), slots, order)
        record = io.read(solution / "solve.json")
        probe._archived(solution, record, "diagnostic", "progress.txt.gz")
        output = probe._archived(solution, record, "response", "paths.txt.gz")
        require(record["code"] == 0 and not record["timeout"], "missing complete solve")
        board = Geometry(code, output)
        disputes = _contested(board, order, changed)
        require(contract["grid"] == list(archive.grid) and contract["seed"] == archive.seed
                and contract["rounds"] == archive.rounds
                and board.rounds == seen["rounds"] <= archive.rounds
                and excess(board.disputes) == seen.get("collisions", 0)
                and bool(disputes) == (seen["status"] == "REJECT"), "invalid routing decision")
        io.freeze(folder / f"{name}-contacts.json", disputes, replay)
        metrics.update(cells=len(board.cells), arcs=len(board.paths), rounds=board.rounds,
                       collisions=excess(board.disputes), disputed_voxels=len(disputes),
                       at_moved_endpoints=sum(c["touches_moved"] for c in disputes),
                       contacts=digest(folder / f"{name}-contacts.json"))
        del board
        results[name] = metrics
        print(name, metrics, flush=True)
    if any(v["collisions"] for v in results.values()):
        require(actual["status"] == "REJECT" and not actual["both_routed"],
                "promoted an unresolved physical graph")
    return io.freeze(folder / "result.json", dict(
        format="minechip/placement-slot-audit-1", audited=digest(routed / "result.json"),
        decision=actual["status"], observations=results), replay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("source", "screen", "routed", "folder"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--replay", action="store_true")
    run(**vars(parser.parse_args()))
