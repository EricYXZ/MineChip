"""Build the native SERV version with 128 independent lamp outputs.

Use python -m examples.falling.build8 --out build/ember/board8
Add --baseline to measure the same CPU without activity and return tuning.
"""

from .build import main

if __name__ == "__main__":
    main(wide=True)
