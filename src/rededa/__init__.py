"""MineChip • a Java redstone logic compiler.

Implementations live in five packages. Explicit historical names resolve lazily
to the canonical module object so old plug-ins and patches share current state.
"""

from importlib import import_module
from importlib.util import spec_from_loader
import sys


_GROUPS = {
    "frontend": (
        "arrayinfer hierarchy logic macro_rtl meminfer memrtl native_hdl native_macro "
        "native_macro_infer reference_rtl reference_rtl_bits reference_rtl_native "
        "reference_rtl_parse reference_rtl_syntax reference_rtl_values rominfer rtl "
        "slang_arrayinfer slang_macro"
    ),
    "synth": (
        "abcmap assembly constraints fabric feedback legacy optimize packing refine "
        "registers rv32_assembler rv32_profile selection sequential snake_profile toolchain "
        "weave wordcells"
    ),
    "pnr": (
        "activity_route breakout checkpoint chunk_fit clocktree composter_adc composter_rom "
        "composter_socket dense die dualport forest htree laneplan layout legalize macrogen "
        "multiport native_refine negotiated open_program panel_distribution panel_stage "
        "patterns phase_reduce pixel_panel program_bus program_cut program_patch program_rom "
        "rom sat_route schedule signal_strength sram sram_bind track_constraints track_split "
        "voxel wallgrid"
    ),
    "verify": (
        "bankaudit check clock_preflight clockaudit closure coverage evidence_audit formal "
        "gold lvs macrocheck padcheck phase_check phase_proof program_readback qualify "
        "redproof redproof_solver retention rtl_proof socket_proof"
    ),
    "export": (
        "anvil camera_plan catalog cellbook delivery emission inspector litematic "
        "macro_export macro_view masterbook photo runtime showcase skin structure_nbt studio "
        "world"
    ),
}
_MODULES = {
    name: f"{__name__}.{group}.{name}" for group, names in _GROUPS.items() for name in names.split()
}


class _LegacyModules:
    """Search only the legacy portion of this package's own import path."""

    def find_spec(self, fullname, target=None):
        package, _, name = fullname.rpartition(".")
        if package == __name__ and name in _MODULES:
            return spec_from_loader(fullname, self)
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        sys.modules[name] = import_module(_MODULES[name.rsplit(".", 1)[1]])

    def get_code(self, fullname):
        # Support older python -m rededa.<command> invocations as well.
        dest = _MODULES[fullname.rsplit(".", 1)[1]]
        return compile(
            f"from runpy import run_module\nrun_module({dest!r}, run_name='__main__', alter_sys=True)",
            f"<{fullname}>",
            "exec",
        )


# Give normal subpackages priority. Do not install a process-wide import hook.
_alias_path = __path__[0] + "/.legacy"
sys.path_importer_cache[_alias_path] = _LegacyModules()
__path__.append(_alias_path)


def __getattr__(name):
    if name in _MODULES:
        return import_module(f".{name}", __name__)
    raise AttributeError(name)


def build(paths, **options):
    """Compile, prove and export local RTL. Use offline=False for a Java world."""
    from .synth.weave import build as compile_and_verify

    return compile_and_verify(paths, **options)
