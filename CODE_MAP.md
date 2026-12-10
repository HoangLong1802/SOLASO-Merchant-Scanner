# Code map

| File | Entry points and responsibilities |
| --- | --- |
| `app.py` | `main`, `_render_map`, `_grid_start_blockers` handle region selection and scan startup. |
| `app.py` | `start_grid_scan`, `_launch_next_cell`, `_complete_grid_cell` manage sequential Gosom jobs. `_save_checkpoint`, `_load_grid_checkpoint`, `_recover_finished_checkpoint_cell` handle persistence and recovery. |
| `app.py` | `_collect_cell_results`, `_refresh_valid_count`, `filter_records`, `_persist_grid_results` take cell CSV rows through region filtering, deduplication and persistence. `_grid_log_line_metrics` tracks cell and target bounds independently. |
| `app.py` | `build_workbook`, `_select_export_records` handle workbook export. `_render_enrichment_panel` and `_run_enrichment_worker` connect the UI to enrichment. |
| `grid_scan.py` | `bounds_from_feature`, `make_grid`, `GridLayout`, `point_in_bounds`, `GridQueue`, `AutoPerformanceManager` cover geometry, lazy cell generation, SQLite scheduling and RAM gating. |
| `convert.py` | `convert` validates the 26-column template and converts CSV input. |
| `enrichment_queue.py`, `enrich.py` | `EnrichmentQueue`, `PublicWebsiteFetcher`, `enrich_record` implement queued public-website enrichment. `enrich` is the separate enrichment entry point. |
| `tests/test_grid_queue.py`, `tests/test_enrichment_queue.py` | Existing offline grid and enrichment tests. Grid cases include scheduling-cell versus target-region retention, in-region export, resume, inactivity and Maximum Coverage. |
