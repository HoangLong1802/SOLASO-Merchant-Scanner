# Windows migration handoff

- Install Git and Python 3.12. Clone the private repository and run `setup.ps1`, then `start.ps1`.
- Setup creates a virtual environment and installs the minimal dependencies in `requirements.txt`. It creates a blank Axio template and a header-only `results.csv` when those files are absent.
- For online Discovery, obtain the same approved Windows Gosom build separately and place it in the checkout as `google-maps-scraper.exe`. Migrate permitted local merchant data separately if needed. Never commit it.
- The migration keeps the scanner, Deep Search, export code and tests. The tracked Quick Enrichment POC has an empty reviewed-contact fixture. The original reviewed fixture stays in the original checkout.
- Scanner recovery previously passed a one-cell offline replay. Live validation remains pending once Gosom is idle and RAM is available.
- Migration verification covers PowerShell syntax, staged content and the remote commit. No scanner or Deep Search tests run during migration.
