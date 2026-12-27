"""Legacy compatibility entry point; implementation: atlas.strategies.quality."""
import sys
from atlas.strategies import quality as _implementation

sys.modules[__name__] = _implementation
