"""Legacy import alias for src.discovery.scan_history."""
import sys
from src.discovery import scan_history as _implementation
sys.modules[__name__] = _implementation
