#!/usr/bin/env python3

# Simple test to verify the fix works
import sys
import importlib

# Clear any cached modules
modules_to_remove = [k for k in sys.modules.keys() if 'grid_scan' in k or 'app' in k]
for mod in modules_to_remove:
    del sys.modules[mod]

try:
    from grid_scan import AutoPerformanceManager
    import time

    print("Testing exact call from app.py line 2269-2277")

    result = AutoPerformanceManager.allow_next_cell(
        16 * 1024**3,
        8 * 1024**3,
        {},
        time.monotonic(),
        cpu_percent=50.0,
        reserve=1024**3,
        pressure=''
    )

    print("SUCCESS: Function call completed without error")
    print(f"Result: {result}")

except Exception as e:
    print(f"ERROR: {type(e).__name__}: {e}")
    import traceback
    traceback.print_exc()
