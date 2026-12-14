"""Legacy import alias for src.discovery.adaptive_grid."""
import sys
from src.discovery import adaptive_grid as _implementation
sys.modules[__name__] = _implementation
