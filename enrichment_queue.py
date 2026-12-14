"""Legacy import alias for src.deep_search.enrichment_queue."""
import sys
from src.deep_search import enrichment_queue as _implementation
sys.modules[__name__] = _implementation
