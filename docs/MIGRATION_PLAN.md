# Kế hoạch di chuyển SOLASO

## Trạng thái hiện tại

Kiểm kê ngày 11-12-2026 xác định Gosom PID 9408, phiên `merchant_grid_g4tu99ka` và Streamlit PID 41856. Đợt này chỉ lập danh mục. Tệp nguồn, cơ sở dữ liệu, WAL, phiên, khóa và dịch vụ giữ nguyên vị trí. Manifest thực tế nằm trong `data/migration/inventory_20261211.json`.

Tạo snapshot kiểm kê mới bằng Python 3.12. Chọn tên đầu ra mới trong `data/migration` để giữ lịch sử.

```powershell
py -3.12 scripts/maintenance/migration_inventory.py --output data/migration/inventory_next.json
```

## Vị trí đích và tương thích

| Hiện tại | Đích đề xuất và điều kiện chuyển |
| --- | --- |
| Module Python ở root | `src/discovery`, `src/deep_search`, `src/community`, `src/recovery`, `src/database`, `src/location`, `src/export`, `src/ui`, `src/core`. Giữ wrapper cho import cũ đến khi chạy qua startup và test. |
| `app.py`, `start.ps1`, `requirements.txt`, `AGENTS.md`, `README.md`, `.gitignore` | Giữ tại root. |
| SQLite ở root và `data/merchants.db` | `data/database/`. Giữ cơ sở dữ liệu đang tồn tại làm nguồn mặc định cho tới khi đã xác minh bản sao. Báo lỗi nếu cả đường dẫn mới và legacy đều mất. |
| `merchant_grid_*` | Job mới ở `data/sessions/YYYY-MM/YYYYMMDD_HHMMSS_CITY_AREA_CATEGORY/`. Chốt ID bất biến riêng trong manifest. Phiên cũ chỉ chuyển sang `archive/legacy/` hoặc `archive/completed_sessions/` sau đối soát đường dẫn và kết quả. |
| CSV/XLSX ở root | `data/imports/`, `exports/master/`, `exports/discovery/`, `exports/deep_search/`, `exports/recovery/`, `exports/reports/`. Bản lưu dùng ngày, ID phiên và tên riêng. |
| SQLite session, tệp Gosom, lỗi và báo cáo | Giữ chung trong thư mục phiên để bảo toàn quan hệ. `data/raw/`, `data/recovery/`, `data/master/` và `data/cache/` dùng cho dữ liệu dùng chung khi có người gọi cụ thể. |
| Gosom, template, Tesseract | `services/gosom/` và `assets/templates/`. Giữ mặc định Tesseract đã cài trên Windows cùng mô hình `data/ocr/tessdata` trong đợt đầu. |
| SearXNG, runtime, script và tài liệu | Giữ bind mount `services/searxng/`. Tách script phụ sang `scripts/startup/`, `scripts/setup/`, `scripts/maintenance/`. Dùng `config/`, `docs/`, `tests/`, `logs/`, `runtime/` theo chức năng. |

## Tiếp tục trong cửa sổ bảo trì

1. Kiểm tra lại tiến trình Gosom, Streamlit và các tiến trình enrichment. Đối chiếu khóa scheduler, nguồn và research. Chờ job hoàn tất hoặc người vận hành dừng an toàn. Khi quyền sở hữu hoặc trạng thái ghi chưa rõ, giữ nguyên tệp.
2. Chụp manifest mới. Dùng `sqlite3.Connection.backup()` với kết nối nguồn hiện hữu để lưu bản sao nhất quán tại `backups/database/`, gồm từng DB phiên cần chuyển. So sánh `PRAGMA integrity_check`, số dòng theo bảng, ID merchant, FK và trạng thái checkpoint, recovery và enrichment. Lưu checksum bản sao cùng metadata tại `backups/migration/`. Giữ SQLite gốc và WAL tại chỗ. Bản sao do SQLite tạo đã hợp nhất trạng thái giao dịch nhìn thấy từ nguồn.
3. Thêm trình phân giải đường dẫn từ vị trí module hoặc cấu hình phiên. Ưu tiên bản đích đã được xác minh qua manifest. Dùng legacy khi bản đích chưa được kích hoạt. Cấm constructor SQLite tự tạo đường dẫn mới trong chế độ migration. Kiểm tra các tham chiếu trong `app.py`, `recovery_ui.py`, `recovery.py`, `scan_history.py`, `merchant_store.py`, `start.ps1` và `setup.ps1`.
4. Chỉ sau khi đường dẫn tương thích, thí điểm một phiên không hoạt động. So sánh cây tệp, SHA-256, dữ liệu SQLite và số dòng. Rebasing phải kiểm tra `run_dir`, `queue_path`, đường dẫn output, metadata lệnh, CSV, recovery và lịch sử bộ nhớ truy vấn. Nếu chưa xác định được một tham chiếu, giữ nguyên cả phiên.
5. Kiểm thử trên bản sao cô lập. Bao gồm startup Python 3.12, Gosom bằng kiểm tra CLI hoặc fixture nhỏ, adaptive grid, worker, Resume checkpoint cũ, ghi SQLite, retry, Axio, location, Deep Search và Community. Kiểm tra SearXNG qua health cục bộ và giữ nguyên cooldown upstream đang có. Xác minh export đủ hàng, đúng 26 cột, Arial 11.
6. Chuyển từng nhóm, ghi trạng thái manifest rồi mới chuyển nhóm sau. Đối soát thử R063C073 khi phiên nhả khóa. Chỉ tạo mục khôi phục cho dòng chưa có sự kiện và giữ file gốc. Tài liệu chưa rõ trạng thái để lại chờ duyệt. Bổ sung Data Manager khi đường dẫn mới và legacy đã được xác minh, dùng điều khiển Discovery và Recovery hiện có.

## Rollback

Tạm dừng các writer bằng điều khiển hiện hữu. Nếu đích đã nhận dữ liệu mới, chụp SQLite backup nhất quán và manifest của đích trước. Quay cấu hình đường dẫn về nguồn còn nguyên, khôi phục wrapper hoặc entry point của đúng nhóm vừa chuyển và xác minh health, SQLite cùng checkpoint. Đối chiếu dữ liệu phát sinh ở đích bằng provenance và khóa sự kiện, sau đó mới tiếp tục ghi. Giữ cả hai bản để truy vết. Không dùng reset, clean hay ghi đè cơ sở dữ liệu đang hoạt động.


## Lệnh tiếp tục sau khi các phiên đã dừng an toàn

```powershell
py -3.12 scripts/maintenance/cutover.py stage --batch pilot-20261211 --session merchant_grid__b2pfttv --execute
```

Bỏ `--execute` hoặc dùng `--dry-run` để chỉ xem kế hoạch. Công cụ từ chối nếu thấy worker, listener Streamlit hoặc khóa đang giữ. Khi đủ điều kiện, công cụ làm mới số đếm và fingerprint trong giao dịch SQLite, tạo backup nhất quán, rồi dựng bản sao thí điểm. Tệp gốc và runtime vẫn ở vị trí cũ trong bước này. Bản sao chứa checkpoint gốc để tiếp tục công đoạn rebase và kiểm thử, chưa dùng để Resume.

Tùy chọn `backup` thực hiện riêng bước backup. `rollback --batch <tên-lô> --execute` chỉ đổi trạng thái trình phân giải thử nghiệm nếu đã kích hoạt và các DB cũ/mới còn đồng nhất. Nếu có ghi mới tại đích, công cụ giữ nguyên và yêu cầu đối soát trước. Dữ liệu ứng viên là `data/migration/recovery_candidates_20261211.json`. Chỉ đăng ký trong Recovery Center khi phiên đã nhả khóa và checksum nguồn còn khớp.

## Cutover đã thực hiện

Bản đang chạy dùng `data/migration/active_paths.json`. DB gốc được giữ lại và đã có dữ liệu recovery tại thời điểm sao lưu sang DB mới. Không dùng backup trước recovery để ghi đè DB mới. Khi rollback, dừng writer rồi chạy dry-run. Công cụ kiểm tra khác biệt giữa SQLite đích và nguồn. Nếu đã có giao dịch mới, giữ cả hai bản, chụp backup mới nhất của đích và đối soát giao dịch phát sinh trước khi chuyển marker. Các bản lưu lịch sử chỉ để đối chiếu; Resume tiếp tục dùng checkpoint gốc cho 22 phiên cũ.
