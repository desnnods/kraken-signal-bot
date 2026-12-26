"""Legacy compatibility entry point; implementation: atlas.learning.adapters."""
import sys
from atlas.learning import adapters as _implementation

sys.modules[__name__] = _implementation
