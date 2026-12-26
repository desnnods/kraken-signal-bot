"""Legacy compatibility entry point; implementation: atlas.legacy_storage."""
import sys
from atlas import legacy_storage as _implementation

if __name__ == "__main__":
    _implementation.verify_research(_implementation.Path(sys.argv[1]))
else:
    sys.modules[__name__] = _implementation
