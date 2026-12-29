"""Read-only inputs to the historical holdout. Never import from production.

Four mapper files retain their byte-exact hashes in frozen.json. The interface
shims use the logic and synth modules checked by that same manifest.
"""

from rededa import synth as synth

from . import fabric as fabric
