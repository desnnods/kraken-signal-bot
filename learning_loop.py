"""Legacy compatibility entry point; implementation: atlas.learning.feedback."""
import sys
from atlas.learning import feedback as _implementation

if __name__ == "__main__":
    _implementation.run()
else:
    sys.modules[__name__] = _implementation
