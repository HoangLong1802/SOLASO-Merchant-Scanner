"""Legacy import alias for src.location.location_selector."""
import sys
from src.location import location_selector as _implementation
sys.modules[__name__] = _implementation
