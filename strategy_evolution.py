"""Legacy compatibility entry point; implementation: atlas.learning.evolution."""
import sys
from atlas.learning import evolution as _implementation

if __name__ == "__main__":
    raise SystemExit(_implementation.main())
else:
    sys.modules[__name__] = _implementation
