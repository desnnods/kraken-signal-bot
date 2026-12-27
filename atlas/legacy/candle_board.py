"""Legacy compatibility entry point; implementation: atlas.intelligence.candles."""
import sys
from atlas.intelligence import candles as _implementation

sys.modules[__name__] = _implementation
