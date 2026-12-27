"""Legacy compatibility entry point; implementation: atlas.execution.paper."""
import sys
from atlas.execution import paper as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
