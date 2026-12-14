"""Legacy import alias for src.location.location_search."""
import sys
from src.location import location_search as _implementation
sys.modules[__name__] = _implementation
