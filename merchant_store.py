"""Legacy import alias for src.database.merchant_store."""
import sys
from src.database import merchant_store as _implementation
sys.modules[__name__] = _implementation
