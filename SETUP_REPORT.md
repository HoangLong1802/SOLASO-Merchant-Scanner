# Windows migration report

## Checkout and runtime

- Active directory is `D:\SOLASO-Merchant-Scanner`. A fast-forward pull confirmed that local main and origin/main matched at `164fe7590303dcc1268aa21dbf320e4c7d76cc36`.
- Reused Git 2.56.1.windows.2 and Python 3.12.10. The virtual environment contains pip 26.3, Streamlit 1.68.0, Streamlit-Folium 0.28.1, Folium 0.20.0, Openpyxl 3.1.5, Pandas 3.1.2, Requests 2.34.2 and Psutil 7.2.2. Dependency validation passed.
- Verified the official Gosom x64 v1.30.1 SHA-256 and tag commit `a53d66610a04`. Gosom provisioned the matching Chromium 1248, headless shell, FFmpeg and Winldd in the existing per-user Playwright location. No Gosom or Playwright Chromium processes remained after the run.
- Start using the desktop shortcut or run `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\start.ps1`. Local URL is http://127.0.0.1:8501. The process-level execution policy leaves the computer's policy settings unchanged.
- PowerShell parsing passed for all four scripts. Setup, repeated startup, browser launch and diagnostics ran successfully. The update script correctly refused the current dirty working tree. The fast-forward pull was verified before local migration edits.

## Verification

| Area | Result |
| --- | --- |
| Live Streamlit | Edge rendered the app heading, embedded Leaflet map and zero Streamlit exception elements. The health endpoint returned `ok`. |
| Offline regression | 39 tests passed, covering grid scheduling and recovery, stop/resume, deduplication, resource gating, research persistence and workbook export. |
| Live Discovery | One query, one worker, one candidate. Gosom exited successfully. The application persistence path retained the candidate within the test region and removed a duplicate. |
| Live Deep Search | One merchant completed using a supplied official website. Reopening the SQLite database returned the completed job and 12 website and public social evidence records, including Facebook. SearXNG was unconfigured. Live discovery of a previously unknown official website, email, phone and Zalo remains unverified. |
| Excel | Live Discovery generated 26 Axio columns and the Verification sheet. Deep Search exported live evidence to Research_Evidence, Business_Contacts, Research_Summary and Benchmark. The automated tests exercised phone type and potential Zalo classification. |
| SQLite and OSM | The live enrichment database has eight queue, evidence and cache tables. The query-history schema and OSM SQLite R*Tree passed with temporary databases. Live Overpass returned HTTP 502, then non-JSON from a second endpoint. This checkout's importer accepts bounded JSON snapshots. The Geofabrik Vietnam PBF was therefore outside the supported import path. |

## Prior data to restore

All paths below are relative to the active checkout. Copy existing data only when the source is available, and keep a backup of any destination data during restoration.

| Current path | Migration status |
| --- | --- |
| `results.csv`, `template.xlsx` | Setup generated a header-only CSV and a minimal 26-column template. The prior records and original template were absent. |
| `grid_scan_latest.csv`, `merchant_grid_*\checkpoint.json`, `merchant_grid_*\cells.sqlite3` | Prior output and run directories were absent. Preserve each full run directory when restoring checkpoints. |
| `enrichment.sqlite3`, `scan_history.sqlite3` | Prior databases were absent. The app initialized the enrichment schema. Query history was tested in temporary storage. |
| `local_osm.sqlite3` or its bounded JSON snapshot | Prior index and snapshot were absent. The app enables local queries when the index is present. |

Gosom remains at one worker. See MACHINE_PROFILE.md for measured RAM thresholds and CPU recovery settings. The small live run validates one location. Area-wide coverage, live stop/resume and throughput remain unverified.

The follow-up check confirmed GitHub main at the same commit, a healthy server and no broken dependencies. A targeted workbook test confirmed Vietnamese text, +84 normalization, a text-formatted leading zero, mobile and landline classification, preservation of an explicitly supplied hotline and a clickable generated Zalo link marked Unverified. Automatic hotline classification was not verified.
