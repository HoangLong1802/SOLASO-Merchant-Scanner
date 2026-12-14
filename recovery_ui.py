"""Legacy import alias for src.recovery.recovery_ui."""
import sys
from src.recovery import recovery_ui as _implementation
sys.modules[__name__] = _implementation
