"""Legacy import alias for src.database.merchant_database_ui."""
import sys
from src.database import merchant_database_ui as _implementation
sys.modules[__name__] = _implementation
