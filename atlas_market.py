"""Compatibility alias for market.client; implementation lives in the department package."""
import sys
from market import client as _implementation
sys.modules[__name__] = _implementation
