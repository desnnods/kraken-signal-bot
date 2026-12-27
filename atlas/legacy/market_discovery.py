"""Legacy compatibility entry point; implementation: atlas.intelligence.discovery."""
import sys
from atlas.intelligence import discovery as _implementation

if __name__ == "__main__":
    _implementation.run_discovery()
else:
    sys.modules[__name__] = _implementation
