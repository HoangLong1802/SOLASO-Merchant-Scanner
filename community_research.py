"""Legacy import alias for src.community.community_research."""
import sys
from src.community import community_research as _implementation
sys.modules[__name__] = _implementation
