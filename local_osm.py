"""Legacy import alias for src.discovery.local_osm."""
import sys
from src.discovery import local_osm as _implementation
sys.modules[__name__] = _implementation
