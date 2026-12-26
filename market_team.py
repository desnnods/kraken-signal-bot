"""Legacy compatibility entry point; implementation: atlas.learning.coordination."""
import sys
from atlas.learning import coordination as _implementation

if __name__ == "__main__":
    _implementation.run()
else:
    sys.modules[__name__] = _implementation
