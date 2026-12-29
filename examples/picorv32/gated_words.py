"""Test the actual CPU write-enable cut with voxel-extracted, single-word DFFE tiles."""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from rededa import redproof
from rededa.pnr import clustered, gated_word, near_bank_lvs, near_rom
from rededa.synth import cluster_logic, storage_cut, word_gate

from . import firmware, simulate


def experiment(out):
    g = near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP, adder="auto")
    cut = storage_cut.split(g, toggle_count=6)
    core = storage_cut.map_partition(cut, cover="native")
    # Scheduling adds isolated buffer contacts. Compare both raw covers before this step.
    before = len(core.gates)
    plan = clustered.schedule(core)
    words = list(word_gate.detect(cut.main, plan))
    counts = Counter(len(w.names) for w in words)
    tiles = {}
    cells = {}
    for width in sorted(counts):
        master = gated_word.GatedWord(width)
        extracted, result = near_bank_lvs._probe(master)
        interface = near_bank_lvs._measure(master, extracted, result)
        cts = result.stats["cts"]
        if (
            cts["skew_rt"]
            or cts["sinks"] != width
            or result.stats["max_dust"]
            or len(cts["bank_pulses"]) != 1
        ):
            raise ValueError("invalid gated word timing")
        tiles[width] = result.graph
        cells[width] = dict(
            instances=counts[width],
            blocks=len(master.blocks),
            size=master.size,
            clock_rt=cts["insertion_rt"],
            skew_rt=cts["skew_rt"],
            width_rt=interface["width_rt"],
            setup_rt=interface["inputs"]["we"]["setup_rt"],
        )
    if not words:
        raise ValueError("no shared CPU write-enable group")
    graph, after = word_gate.stitch(cut.main, words, tiles)
    reference = cluster_logic._reference(cut.main)
    proof = redproof.prove(reference, graph, out / "proof", top="gated_compute", lemmas=True)
    expected = len(cut.main.state_bits) + len(cut.main.outputs)
    if proof["status"] != "PROVED" or proof["checked_bits"] != expected:
        raise ValueError("gated register cut not proved")
    verified = redproof.replay(reference, graph, out / "proof", top="gated_compute")
    binding = json.dumps([asdict(w) for w in words], separators=(",", ":")).encode()
    (out / "groups.json").write_bytes(binding)
    return dict(
        scope="compute_cut_with_extracted_word_tiles",
        state_bits=len(core.state),
        shared_enables=len(set(w.enable for w in words)),
        tiles=cells,
        groups=len(words),
        groups_sha256=sha256(binding).hexdigest(),
        proof={
            k: verified[k]
            for k in (
                "reference_sha256",
                "miter_sha256",
                "physical_graph_sha256",
                "evidence_sha256",
                "resolution_steps",
            )
        },
        gated_bits=sum(len(w.names) for w in words),
        before_gates=before,
        after_gates=after,
        checked_bits=proof["checked_bits"],
        status=proof["status"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--check", type=Path, help="require the recorded cut, tile data and proof")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    report = experiment(args.out)
    summary = json.dumps(report, indent=2)
    (args.out / "summary.json").write_bytes((summary + "\n").encode())
    if args.check and json.loads(summary) != json.loads(args.check.read_bytes()):
        raise ValueError("published gated-word evidence differs")
    print(summary)


if __name__ == "__main__":
    main()
