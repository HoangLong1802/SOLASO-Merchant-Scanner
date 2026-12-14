"""Legacy import alias for src.deep_search.merchant_research_ui."""
import sys
from src.deep_search import merchant_research_ui as _implementation
sys.modules[__name__] = _implementation
