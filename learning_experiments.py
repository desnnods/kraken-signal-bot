"""Legacy compatibility entry point; implementation: atlas.learning.experiments."""
import sys
from atlas.learning import experiments as _implementation

sys.modules[__name__] = _implementation
