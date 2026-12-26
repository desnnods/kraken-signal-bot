"""Legacy compatibility entry point; implementation: atlas.strategies.confluence."""
import sys
from atlas.strategies import confluence as _implementation

sys.modules[__name__] = _implementation
