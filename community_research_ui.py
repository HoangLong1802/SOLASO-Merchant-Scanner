"""Legacy import alias for src.community.community_research_ui."""
import sys
from src.community import community_research_ui as _implementation
sys.modules[__name__] = _implementation
