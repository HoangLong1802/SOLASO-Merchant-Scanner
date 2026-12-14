"""Legacy import alias for src.export.excel_format."""
import sys
from src.export import excel_format as _implementation
sys.modules[__name__] = _implementation
