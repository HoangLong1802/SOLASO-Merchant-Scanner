"""Legacy import alias for src.recovery.recovery."""
import sys
from src.recovery import recovery as _implementation
sys.modules[__name__] = _implementation
