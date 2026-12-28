"""MineChip • a Java redstone logic compiler."""


def build(paths, **options):
    """Compile, prove and export local RTL. Use offline=False for a Java world."""
    from .weave import build as compile_and_verify

    return compile_and_verify(paths, **options)
