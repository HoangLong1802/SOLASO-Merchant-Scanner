"""Legacy import alias for src.deep_search.merchant_research."""
import sys
from src.deep_search import merchant_research as _implementation
sys.modules[__name__] = _implementation
