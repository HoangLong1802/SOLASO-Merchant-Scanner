"""Legacy import alias for src.location.location_geometry."""
import sys
from src.location import location_geometry as _implementation
sys.modules[__name__] = _implementation
