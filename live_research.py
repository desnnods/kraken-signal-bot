"""Legacy compatibility entry point; implementation: atlas.strategies.discovery."""
import sys
from atlas.strategies import discovery as _implementation

if __name__ == "__main__":
    _implementation.run()
else:
    sys.modules[__name__] = _implementation
