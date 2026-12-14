# GoogleMapsScanner

SOLASO uses this project to discover 1,000 new F&B merchants per week across restaurant sizes, cafés, milk tea, street food and other F&B. Retain merchants with missing contact details. Enrich public business phone, Zalo, website and email. Deep Research targets 100 merchants per day and covers public contacts, franchise, partnerships, hiring and recent activity. Do not infer private numbers or unsupported contact roles. Respect source access and data usage restrictions.

## Environment

- Workspace: `D:\SOLASO-Merchant-Scanner`. Python 3.12 and local Streamlit at `http://127.0.0.1:8501`.
- Gosom v1.30.1, commit `a53d66610a04`, as reported in the handoff.
- Intel Core i9-14900K, 24 cores, 32 threads, 64 GB RAM. See MACHINE_PROFILE.md. Keep concurrency at 1 pending geographic validation.
- No paid API or runtime LLM dependency for scanning.

## Implementation status

- The Streamlit workflow draws a rectangular region and schedules SQLite grid cells sequentially. Checkpoint save, reload and completed-cell recovery paths exist, along with inactivity handling and memory gating.
- Gosom receives each scheduling cell's center and zoom via `-geo` and `-zoom`. Python collection filters against the selected target rectangle, excludes missing or out-of-region coordinates, and deduplicates. Collection allows missing phone and website.
- Maximum Coverage is enabled in the UI and removes internal total cell and merchant limits in that mode. Map display caps and Gosom search depth still apply to their respective operations.
- The workbook has a 26-column Leads contract plus Verification. A public-website enrichment queue and an enrichment script exist. Deep Research throughput and the weekly acquisition target remain unverified.
- The highest-priority gap is verifying geographic retention through the Gosom-to-export pipeline. Source inspection confirms the Python region filter but cannot establish which candidates Gosom writes to CSV.
