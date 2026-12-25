"""Compatibility alias for core.indicators; implementation lives in the department package."""
import sys
from core import indicators as _implementation
sys.modules[__name__] = _implementation
