# Machine profile

Measured on December 10, 2026 in the Windows checkout at `D:\SOLASO-Merchant-Scanner`.

| Component | Detected |
| --- | --- |
| Windows | Windows 11 Home 25H2, x64, build 26200.9457 |
| CPU | Intel Core i9-14900K, 24 physical cores, 32 logical processors |
| RAM | 64 GB installed, 63.8 GiB visible to Windows, 38.9 GiB available at initial checkout verification |
| GPU | NVIDIA GeForce RTX 3060, 12,288 MiB VRAM reported by NVIDIA |
| Free disk | D: 883.9 GiB, C: 392.7 GiB during setup |
| Network | Private GitHub pull, GitHub release download and Python package installation succeeded |
| Existing tools | Git 2.56.1.windows.2, Python 3.12.10, pip 25.0.1, winget 1.30.320, Microsoft Edge 158.0.4370.61 |

Gosom uses one external worker. The adaptive engine reserves 12 GiB on this host and requires additional RAM headroom and a stable 60-second recovery window before reopening the gate.

## Adaptive resource calibration

- Detected i9-14900K, 24 physical/32 logical cores, 63.8 GiB visible RAM, Windows x64. Calibration snapshot had 39.4 GiB available and about 883.3 GiB free on D. Reserve 12 GiB for this host, plus headroom before reopening the resource gate.
- Automatic calibrated local filtering ceiling is 4 workers. Eco caps at 1, Balanced at 2, Performance at 4. Small batches, resource pressure or high write latency lower the working count. External Gosom concurrency remains 1.
- The 120,000-point calibration measured median 36.65/30.53/25.58 ms for 1/2/4 workers with identical accepted rows. Single-writer SQLite inserted 5,000 fixture merchants in 0.160 s. A short 16 MiB flushed write on D measured 1,737.4 MiB/s. Results are specific to this workload and machine.
- `data/scan_calibration.json` holds the measured profile, keyed by detected CPU/core/RAM configuration.

Recovery on December 10, 2026 replaced the old virtual-environment Streamlit session on port 8501 with system Python 3.12. A browser smoke test confirmed HCMC at zoom 11. The local calibration still selects four workers for large geometry batches and the live scanner still uses one Gosom worker.
