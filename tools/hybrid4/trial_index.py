"""Derive the replay plan for a public compile from chronological receipts.

Given a campaign directory, include all host attempts in order. A later
take cannot hide an earlier clean measurement. This is an indexer, not
an authorization to publish or to run an unmeasured experiment.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import evidence_kit, lab_io as io
from .chip_lab_board import safe


class Index:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.trials = []
        self.links = {}
        self.supplements = []
        self.project_inputs = []

    def name(self, p):
        return p.resolve().relative_to(self.root).as_posix()

    def add(self, label, mode, folder, *, expect=None, **extra):
        name = self.name(folder)
        filename = evidence_kit.RECEIPTS[mode]
        data = io.read(folder / filename)
        status = data["status"] if mode not in ("views", "cold", "pins") else "PASS"
        require(expect is None or expect == status, "receipt and enumeration disagree")
        require(all(x["name"] != label and x["relative"] != name for x in self.trials),
                "reused trial path or label")
        self.trials.append(dict(name=label, protocol=mode, relative=name, status=status, **extra))
        return label

    def releases(self, root, prefix):
        folder = root / "java"
        record = io.read(folder / "releases.json")
        require(set(record) == {"bare", "packaged"}, "incomplete public release pair")
        self.supplements.append(self.name(folder / "releases.json"))
        selected = {}
        for key, takes in record.items():
            require(takes and [t["status"] for t in takes] ==
                    ["INVALID"] * (len(takes) - 1) + ["CLOSED"], "release selection was reordered")
            require({d.name for d in folder.glob(key + "-*")} == {t["name"] for t in takes},
                    "surplus or omitted Java release")
            for idx, take in enumerate(takes, start=1):
                path = safe(folder, take["name"])
                require(path.name == f"{key}-{idx:03d}"
                        and digest(path / "result.json") == take["digest"], "altered release row")
                label = self.add(prefix + "-" + path.name, "release", path, expect=take["status"])
            selected["package" if key == "packaged" else key] = label
        return selected

    def identities(self, root, compile_path, selection, prefix, role):
        accepted = safe(compile_path, io.read(compile_path / "compile.json")["accepted"]) / "die"
        entry, = selection["design"]["entry"]
        main = "evidence/" + self.name(accepted)
        bound = {}
        for label in ("rename", "hash" if role == "full" else None):
            if not label:
                continue
            attempts = sorted(root.glob(label + "-*"))
            require(attempts, "no public identity trial")
            for i, p in enumerate(attempts, 1):
                require(p.name == f"{label}-{i:02d}", "missing identity attempt")
                if i < len(attempts):
                    from tools.quiet_host import clean_record
                    require(not clean_record(io.read(p / "host.json")) and not (p / "identity.json").exists(),
                            "discarded a valid metamorphic trial")
                    self.project_inputs.append(self.name(p))
            result = self.add(prefix + "-" + label, "identity", attempts[-1], expect="PASS",
                              original=main, entry=entry)
            bound["identity" if label == "rename" else "hash_seed"] = result
        return bound

    def campaign(self, path, role):
        require(role in ("family", "medium", "full"), "unknown trial family")
        root = safe(self.root, path)
        closed = root / "compile"
        selection = io.read(closed / "selection.json")
        prefix = selection["design"]["family"]
        require(prefix not in self.links, "cannot select two results for one family")
        bound = dict(role=role, cold=self.add(prefix + "-compile", "cold", closed))
        bound.update(self.releases(root, prefix))
        if role != "family":
            bound.update(self.identities(root, closed, selection, prefix, role))
            for label in ("bare", "packaged"):
                k = "blind_bare" if label == "bare" else "blind_package"
                bound[k] = self.add(prefix + "-blind-" + label, "blind", root / ("blind-" + label))
            for name in ("reference", "packaging", "finished"):
                if name == "finished" and not (root / name).exists():
                    continue
                bound[name] = self.add(prefix + "-" + name,
                                       "packaging" if name == "packaging" else "reference",
                                       root / name)
        if role == "full" or (role == "medium" and (root / "views").is_dir()):
            bound["views"] = self.add(prefix + "-views", "views", root / "views")
        if (root / "guide").is_dir():
            bound["pins"] = self.add(prefix + "-pins", "pins", root / "guide")
        from . import joint_receipt
        records = {
            item["name"]: dict(path="evidence/" + item["relative"], protocol=item["protocol"],
                               sha256=digest(safe(self.root, item["relative"])
                                             / evidence_kit.RECEIPTS[item["protocol"]]))
            for item in self.trials
        }
        result = joint_receipt.check(self.root, records, bound, source_prefix="evidence")
        self.links[prefix] = dict(bindings=bound, status=result["status"])
        return result

    def export(self):
        return dict(trials=self.trials, links=self.links, supplements=self.supplements,
                    project_inputs=self.project_inputs)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--campaign", action="append", nargs=2, metavar=("ROLE", "DIR"), required=True)
    o = parser.parse_args(argv)
    index = Index(o.root)
    for role, path in o.campaign:
        print(index.campaign(path, role), flush=True)
    io.freeze(o.output, index.export(), False)


if __name__ == "__main__":
    main()
