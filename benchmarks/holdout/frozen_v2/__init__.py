"""Read-only inputs to the historical holdout. Never import from production.

The three mapper files here have exactly the SHA-256 values pinned by
frozen.json. The interface shims use the unmodified logic and fabric modules
checked by that same manifest and the score weights checked by the runner.
"""

from rededa import fabric as fabric
