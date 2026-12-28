"""MineChip • a Java redstone logic compiler."""


def build(paths, **options):
    """Compile, prove and qualify local RTL. Use offline=True to skip Java."""
    from .weave import build as compile_and_verify

    return compile_and_verify(paths, **options)
