# Code map

| File | Entry points and responsibilities |
| --- | --- |
| `app.py` | `main`, `_render_map`, `_grid_start_blockers` handle region selection and scan startup. |
| `app.py` | `start_grid_scan`, `_launch_next_cell`, `_complete_grid_cell` manage sequential Gosom jobs. `_save_checkpoint`, `_load_grid_checkpoint`, `_recover_finished_checkpoint_cell` handle persistence and recovery. |
| `start.ps1`, `scan_resources.py` | System Python launch, idle-only restart, resource calibration, local geometry workers and source leases. `app._launch_next_cell` checks the active resource-manager signature. |
| `location_search.py`, `location_selector.py` | Cached boundary lookup and selector scope. All historical HCMC is derived from the cached inner city and historical rural districts. |
| `app.py` | `_collect_cell_results`, `_refresh_valid_count`, `filter_records`, `_persist_grid_results` take cell CSV rows through region filtering, deduplication and persistence. `_grid_log_line_metrics` tracks cell and target bounds independently. |
| `app.py` | `build_workbook`, `_select_export_records` handle workbook export. `_render_enrichment_panel` and `_run_enrichment_worker` connect the UI to enrichment. |
| `grid_scan.py` | `bounds_from_feature`, `make_grid`, `GridLayout`, `point_in_bounds`, `GridQueue`, `AutoPerformanceManager` cover geometry, lazy cell generation, SQLite scheduling and RAM gating. |
| `convert.py` | `convert` validates the 26-column template and converts CSV input. |
| `enrichment_queue.py`, `enrich.py` | `EnrichmentQueue`, `PublicWebsiteFetcher`, `enrich_record` implement queued public-website enrichment. `enrich` is the separate enrichment entry point. |
| `tests/test_grid_queue.py`, `tests/test_enrichment_queue.py` | Existing offline grid and enrichment tests. Grid cases include scheduling-cell versus target-region retention, in-region export, resume, inactivity and Maximum Coverage. |
| `merchant_research.py`, `merchant_research_ui.py` | Deep Search queue, provider access, candidate evaluation, evidence and workbook export. |
| `local_osm.py`, `osm_discovery_test.py` | Bounded Overpass JSON export/import and local SQLite R*Tree query. |
| `setup.ps1`, `start.ps1`, `update.ps1`, `diagnose.ps1` | Windows provisioning, Streamlit startup, guarded Git updates and local diagnostics. |
| `scripts/maintenance/migration_inventory.py` | Read-only migration inventory, session classification and SQLite count snapshots. Writes a new JSON manifest under ignored `data/migration/`. |
| `docs/MIGRATION_PLAN.md` | Kế hoạch lưu trữ, xác minh và quay lui tại cửa sổ bảo trì. |
| `scripts/maintenance/cutover.py` và `project_paths.py` | Cổng bảo trì, sao lưu SQLite, staging, rollback và phân giải workspace. |
| `src/` và wrapper tại root | 19 module đã chuyển theo chức năng. App và startup vẫn ở root. |
| `src/ui/data_manager.py` | Bảng Quản lý dữ liệu, chọn checkpoint hoặc phiên recovery, vị trí bản lưu, tải báo cáo và Excel. |
| `data/migration/active_paths.json` | Ánh xạ đang dùng cho SQLite, Gosom, template, đầu vào và bản lưu lịch sử. Phiên mới ở data/sessions/YYYY-MM. Checkpoint legacy tiếp tục trỏ tới nguồn cũ. |
| `Build_SOLASO.bat`, `scripts/build/` | Build portable Windows x64, danh sách tệp cho phép, Python và phụ thuộc đã khóa, launcher, checksum và hướng dẫn gắn dữ liệu. |
| `dev/benchmarks/`, `dev/diagnostics/`, `tests/` | PoC, chẩn đoán phát triển và kiểm thử offline. Chạy công cụ đã chuyển bằng `py -3.12 -m dev.benchmarks.quick_enrichment_poc` hoặc `py -3.12 -m dev.diagnostics.simple_test` từ root. |
