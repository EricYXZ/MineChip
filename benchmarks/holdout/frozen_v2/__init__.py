"""Read-only inputs to the historical holdout. Never import from production.

The .snapshot files retain the original mapper and experiment runner for
digest validation only. They are never loaded as Python modules. The frozen
cover uses the active native truth-table primitives.
"""

from rededa import synth as synth

from . import fabric as fabric
