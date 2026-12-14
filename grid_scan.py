"""Legacy import alias for src.discovery.grid_scan."""
import sys
from src.discovery import grid_scan as _implementation
sys.modules[__name__] = _implementation
