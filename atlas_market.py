"""Legacy compatibility entry point; implementation: atlas.intelligence.market_data."""
import sys
from atlas.intelligence import market_data as _implementation

sys.modules[__name__] = _implementation
