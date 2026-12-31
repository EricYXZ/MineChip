"""Replay the complete admission set and regenerate the physical crossing prices."""

from __future__ import annotations

import argparse
from hashlib import file_digest
from pathlib import Path
import xml.etree.ElementTree as ET

from rededa.synth import hybrid_domains as domains
from tools.weave3_micro.meter import require
from . import lab_io as io, m1, m2, m2_rom, m3

# These are independent experiments, not alternative seeds to select from.
ADMISSIONS = (
    ("alu-8", "M1/v3-01/8", m1, "PASS"),
    ("alu-32", "M1/v3-01/32", m1, "PASS"),
    ("ram", "M2/v10-1r-32-01", m2, "PASS"),
    ("rf-prior", "M2/v7-2r-32-01", m2, "REDESIGN"),
    ("rf", "M2/v9-2r-32-01", m2, "PASS"),
    ("rom", "M2/rom-32-02", m2_rom, "PASS"),
    ("bridge", "M3/v5-32-s96-01", m3, "PASS"),
)


def _sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def handoff(root):
    record = io.read(root / "stage0.json")
    suite = ET.parse(root / "stage0-pytest-01.xml").getroot()
    if suite.tag == "testsuites":
        suite, = suite.findall("testsuite")
    metadata = {k: suite.get(k) for k in record["pytest"]}
    require(record["baseline"] == io.BASE and record["relay_ci"] == "PASS"
            and record["merge"] == "fast-forward" and record["volumes"] == 211
            and record["verdicts"] == dict(A1="REJECT", A2="REJECT", A3="REJECT",
                                           B1="REJECT", B2="REJECT", B3="DEFER")
            and metadata == record["pytest"] and metadata["errors"] == metadata["failures"] == "0"
            and int(metadata["tests"]) == len(suite.findall("testcase")) > 0,
            "wrong handoff or baseline regression record")
    for name, digest in record["files"].items():
        require(name == Path(name).name and _sha(root / "logs" / name) == digest,
                f"changed baseline log {name}")
    return dict(base=io.BASE, relay=record["relay"], tests=metadata, record=_sha(root / "stage0.json"))


def calibrate(path, rom):
    """Recover coefficients from individual device-region counters and measured GT."""
    costs = io.read(path)
    require(costs["format"] == "minechip/bridge-costs-1" and costs["classification"] == "PASS"
            and costs["base"] == io.BASE and costs["observations_are_scored"] is False,
            "not the qualified calibration")
    side = costs["sides"]["B"]
    obs = side["observed"]
    delay = obs["delay"]
    lanes = side["physical"]["data_tracks"]
    transfers = obs["transfers"]
    require(lanes == domains.LANES and transfers == domains.TRANSFERS
            and obs["all_combinations"] and not obs["extra_analog_edges"]
            and not obs["extra_register_edges"], "insufficient voltage coverage")
    def calls(*sections):
        return sum(sum(obs["sections"][region]["calls"]) for region in sections) / (lanes * transfers)

    dac = calls("dac_a", "dac_i")
    adc = calls("adc_shared", "adc_x", "adc_t")
    dac_rt = max(delay["packed_" + label]["max_gt"] for label in "ai") / 2
    adc_rt = max(delay["bus_" + label + "_to_adc_" + label]["max_gt"] for label in "xt") / 2
    require((dac, adc, dac_rt, adc_rt) == (domains.DAC_CALLS, domains.ADC_CALLS,
            domains.DAC_RT, domains.ADC_RT), "partitioning coefficients differ from bridge traces")
    for field, pair in (("calls_per_cycle", domains.ROM_CALLS), ("blocks", domains.ROM_BLOCKS),
                        ("end_to_end_rt", domains.ROM_LATENCY)):
        require(tuple(rom[k][field] for k in "AB") == pair, f"uncalibrated ROM field {field}")
    return dict(bridge_sha256=_sha(path), lanes=lanes, transfers=transfers, pack_calls=dac,
                unpack_calls=adc, pack_rt=dac_rt, unpack_rt=adc_rt)


def replay(root):
    root = Path(root)
    baseline = handoff(root)
    rows = {}
    for name, rel, module, expected in ADMISSIONS:
        folder = root / rel
        result = module.execute(folder, "replay")
        require(result["classification"] == expected and result["base"] == io.BASE,
                f"unexpected admission result {name}")
        metrics = result["metrics"]
        if expected == "PASS":
            require(all(result["gates"].values()) and len(result["pairs"]) == 4
                    and min(result["pairs"]) > 0
                    and all(x["worst_jitter"] <= 0.10 for x in metrics.values())
                    and result["hz_gain"] > max(x["worst_jitter"] for x in metrics.values()),
                    f"unqualified or unstable result {name}")
        rows[name] = dict(trial=rel, status=expected, metrics=metrics, pairs=result["pairs"],
                          gates=result["gates"], result_sha256=_sha(folder / "result.json"))
    calibration = calibrate(root / rows["bridge"]["trial"] / "costs.json", rows["rom"]["metrics"])
    return dict(format="minechip/stage1-replay-1", baseline=baseline, components=rows,
                calibration=calibration, qualified=sum(v["status"] == "PASS" for v in rows.values()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args(argv)
    result = replay(args.root)
    if args.receipt:
        io.freeze(args.receipt, result, args.receipt.exists())
    print("PASS", result["qualified"], "independent component pairs and one rejected prototype")


if __name__ == "__main__":
    main()
