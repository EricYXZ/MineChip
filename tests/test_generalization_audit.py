"""Run the production-tree audit in the repository's ordinary pytest gate."""

import pytest

from tools.audit_generality import audit, scan


def test_production_compiler_has_no_design_dispatch():
    assert audit() > 0


@pytest.mark.parametrize("code", [
    'if layout["top"] == "future_core": pass',
    'if "special" == top.casefold(): pass',
    'if opts.get("top") not in ("widget", "other"): pass',
    'if path.stem == "renamed": pass',
    'if path.name.lower() == "firmware.sv": pass',
    'if signal.startswith(("payload.", "ctrl.")): pass',
    'if instance.module == "unique_unit": pass',
    'if pin["name"] == "p0": pass',
    'names = {"new_example": 1}\nvalue = names.get(top)',
    'ALLOWED = {"alpha", "beta"}\nif top in ALLOWED: pass',
    'match module_name:\n    case "private": pass',
    'grid = (97, 95, 12)',
    'candidates = [(97, 95, 12), (95, 89, 10)]',
    'some_list = [(157, 151, 28)]',
    'label = "pico_board"',
])
def test_audit_rejects_known_and_unseen_specializations(code):
    assert scan("candidate.py", code)


def test_generic_metadata_and_legal_geometry_are_allowed():
    assert not scan("candidate.py", '''
if request["top"] != recipe["top"]:
    raise ValueError("top mismatch")
if pin["kind"] == "clock":
    phase = 1
if path.suffix == ".sv":
    grid = (width, depth, columns)
''')
    assert scan("probe.java", 'if (name.equals("vex_flash8")) {}')

@pytest.mark.parametrize(("file", "code"), [
    ("branch.py", 'for key in graph.outputs:\n    if key == "hidden_bus": pass'),
    ("probe.java", 'if (top.equals("other_thing")) return;'),
    ("selector.html", 'if (layout.top === "special") { render(); }'),
    ("mapper.cpp", 'if (instance_name == "custom") return;'),
    ("frame.ts", "const grids = [[120, 109, 21], [121, 110, 22]];"),
])
def test_loop_and_non_python_specializations_are_caught(file, code):
    assert scan(file, code)
