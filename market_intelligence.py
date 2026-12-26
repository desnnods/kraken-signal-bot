"""Legacy compatibility entry point; implementation: atlas.intelligence.news."""
import sys
from atlas.intelligence import news as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
