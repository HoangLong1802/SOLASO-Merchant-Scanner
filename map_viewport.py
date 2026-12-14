"""Legacy import alias for src.location.map_viewport."""
import sys
from src.location import map_viewport as _implementation
sys.modules[__name__] = _implementation
