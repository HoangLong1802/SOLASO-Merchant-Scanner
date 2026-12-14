"""Legacy import alias for src.core.scan_resources."""
import sys
from src.core import scan_resources as _implementation
sys.modules[__name__] = _implementation
