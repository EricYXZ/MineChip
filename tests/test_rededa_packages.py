"""The migration preserves historical module identity and optional dependencies."""

import importlib
import os
from pathlib import Path
import subprocess
import sys

import rededa


def test_only_package_entry_points_remain_and_aliases_do_not_duplicate_state():
    root = Path(rededa.__file__).parent
    assert {p.name for p in root.glob("*.py")} == {"__init__.py", "__main__.py"}
    assert {"weave", "lvs", "redproof", "inspector", "layout"} <= rededa._MODULES.keys()
    assert rededa._MODULES.keys().isdisjoint({"legacy", "sequential", "world"})
    importlib.invalidate_caches()
    for name, qualified in rededa._MODULES.items():
        canonical = importlib.import_module(qualified)
        assert canonical is importlib.import_module("rededa." + name)
        assert canonical is getattr(rededa, name)
        assert canonical.__spec__.name == qualified
        assert (
            Path(canonical.__file__).relative_to(root).as_posix()
            == qualified.split(".", 1)[1].replace(".", "/") + ".py"
        )


def test_legacy_import_first_from_a_clean_interpreter(tmp_path):
    code = """import sys,rededa
assert 'pyslang' not in sys.modules and 'z3' not in sys.modules
import rededa.weave, rededa.rtl, rededa.lvs, rededa.export.skin, rededa.skin
from rededa.synth import weave
from rededa.frontend import rtl
from rededa.verify import lvs
assert (weave,rtl,lvs)==(rededa.weave,rededa.rtl,rededa.lvs)
assert rededa.skin is rededa.export.skin
assert 'pyslang' not in sys.modules and 'z3' not in sys.modules
"""
    env = dict(os.environ, PYTHONPATH=str(Path(rededa.__file__).parents[1]))
    subprocess.run([sys.executable, "-s", "-c", code], env=env, cwd=tmp_path, check=True)
