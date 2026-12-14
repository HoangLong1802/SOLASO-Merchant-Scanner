#!/usr/bin/env python3

"""
Test script to verify the AutoPerformanceManager.allow_next_cell() fix.
This reproduces the exact call pattern from app.py:2269-2277
"""

import time
from grid_scan import AutoPerformanceManager

def test_exact_call_pattern():
    """Reproduce the exact call pattern that was failing"""

    # Mock resources as they would be in app.py
    resources = {
        "total_ram": 16 * 1024**3,
        "available_ram": 8 * 1024**3,
        "cpu": 45.0
    }

    mode = "Automatic"
    scan = {"performance_mode": mode}

    # Mock the workload_pressure function (simplified)
    def workload_pressure(mode, resources):
        return ""

    # This is the exact pattern from app.py line 2269-2277
    resource_state = {}
    launch_reserve = min(resources["total_ram"] // 2, 1024**3 + 1024**3)  # Simplified

    print("Testing call with parameters:")
    print(f"  total_ram: {resources['total_ram']}")
    print(f"  available_ram: {resources['available_ram']}")
    print(f"  state: {resource_state}")
    print(f"  now: {time.monotonic()}")
    print(f"  cpu_percent: {resources['cpu']}")
    print(f"  reserve: {launch_reserve}")
    print(f"  pressure: {workload_pressure(mode, resources)}")

    try:
        result = AutoPerformanceManager.allow_next_cell(
            resources["total_ram"],
            resources["available_ram"],
            resource_state,
            time.monotonic(),
            cpu_percent=resources["cpu"],
            reserve=launch_reserve,
            pressure=workload_pressure(mode, resources),
        )
        print(f"SUCCESS: Function returned {result}")
        print(f"State after call: {resource_state}")
        return True
    except TypeError as e:
        print(f"FAILED with TypeError: {e}")
        return False

if __name__ == "__main__":
    print("Running regression test for AutoPerformanceManager.allow_next_cell() fix...")
    success = test_exact_call_pattern()
    if success:
        print("\n✓ Test passed - the bug appears to be fixed")
    else:
        print("\n✗ Test failed - the bug still exists")
