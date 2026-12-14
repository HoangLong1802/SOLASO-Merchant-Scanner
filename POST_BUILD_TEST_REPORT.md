# Kiểm thử live SOLASO sau build — 2026-12-12

## Discovery production

- Chạy launcher từ dist, gắn workspace production qua cổng bảo trì. Lượt live dùng mã Scanner và Gosom trong gói portable, điều khiển bằng harness Python đóng gói cùng workspace. Launcher production đã được khởi động lại bằng gói chứa báo cáo mới, PID 12300 tại http://127.0.0.1:8501. Lệnh mở lần hai giữ nguyên PID.
- Phiên: 20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18. Nguyễn Huệ – Đồng Khởi, Quận 1 lịch sử, TP.HCM. Biên (nam, tây, bắc, đông) 10.7718, 106.7002, 10.7770, 106.7058. Một từ khóa “cà phê”, một ô, depth 1, 20,39 giây. Thử 1 ô, hoàn tất 1 ô. Hàng đợi xác nhận ô done; trường exit_code không được lưu trong bản ghi cuối.
- 16 dòng thô. 5 dòng trong vùng được kiểm lại từ tọa độ: 3 merchant mới, 0 cập nhật, 2 trùng. 11 ngoài vùng, 0 không hợp lệ, 0 chờ recovery, 0 chưa đối soát. CSV gốc đạt SHA-256 ghi trong sổ. Không phát sinh CSV partial riêng trong lượt live.
- SQLite production: 4.999 → 5.002 merchant, 12.969 → 12.974 sự kiện. Giữ toàn bộ 4.999 ID cũ. 4/4 DB production và 4/4 backup đạt integrity_check. Excel phiên đọc được, 5 dòng, đúng 26 cột Axio và Arial 11. 22 thư mục lịch sử ở root, không có phiên mới tại root.

## Kiểm thử lỗi, Recovery Center và checkpoint

| Kịch bản | Kết quả thực tế |
|---|---|
| Gosom gián đoạn và CSV partial | Mô phỏng trạng thái worker lỗi trên fixture và giữ nguyên CSV có dòng cuối bị cắt. Lỗi scan lưu theo ô. UI đặt lịch lại một ô lỗi, ô đã xong giữ nguyên. Không ngắt Gosom production để tạo lỗi. |
| CSV sai và mất tọa độ | Tạo mục parse/validate. Byte gốc giữ nguyên. Lệnh Đọc lại tệp gốc tăng số lần thử đúng mục parse. Dòng sai tiếp tục hiển thị chưa xử lý vì dữ liệu gốc chưa đủ điều kiện. |
| SQLite write failure | Tiêm sqlite3.OperationalError trên fixture. UI Thử lại ghi SQLite ghi một merchant; mở lại vẫn có đúng một merchant và mục ở trạng thái recovered. |
| Excel khóa thật trên Windows | Giữ file đích mở làm ghi thay thế trả PermissionError. File cũ còn nguyên. UI Thử lại xuất Excel lưu workbook đọc được và đánh dấu recovered. |
| Khởi động lại khi còn recovery | Dừng và mở launcher fixture, đối chiếu mục scheduled, recovered và pending. UI lọc theo loại lỗi và trạng thái recovered. Xác minh bộ tạo tải ZIP chứa CSV lỗi và HTML; nút mở thư mục chạy thành công. Không xác minh thao tác lưu tệp từ hộp thoại trình duyệt. |
| Pause/Resume và checkpoint lịch sử | Phiên thử giữ 1 ô done và 1 ô pending qua pause/reopen. Bản sao checkpoint merchant_grid__b2pfttv mở lại: 84 done giữ nguyên, 1 running cũ về pending (12.803 → 12.804). Không chạy các ô lịch sử. |
| Hồi quy | 90/90 test đạt. |

## Deep Search

- Thử 3 merchant từ phiên live trên SQLite nghiên cứu riêng, không đụng hàng đợi production. SearXNG tại 127.0.0.1:8080 trả health 200. Có 13 yêu cầu, 5 truy vấn có kết quả, 4 không có kết quả. Bộ đếm phát hiện ứng viên URL là 14, chưa xác nhận 14 URL duy nhất.
- Một merchant hoàn tất, hai lỗi nguồn. 27,39 giây. Có 6 dòng bằng chứng website/Facebook/social từ trang chính và trang /contact của Lacàph; website gốc đã có. Chưa xác nhận nguồn độc lập mới hoặc liên hệ mới. Không tính số Maps. Báo cáo nguồn ghi 3 mục blocked, 14 paused và 2 evidence. Mở lại hàng đợi fixture và thử lệnh retry đưa đúng 2 job lỗi về pending, giữ 1 job done, không gọi lại nguồn.

## Vị trí tệp đã kiểm tra

Các tệp sau đã tồn tại, mở đọc được và có kích thước được đo. Các CSV lỗi chỉ có tiêu đề ở phiên production thành công. Artifact fixture có dữ liệu lỗi nằm ở thư mục TEMP Windows ghi trong bảng. Hai launcher dùng chung một DB production. Thư mục Logs chứa stdout/stderr của ứng dụng; launcher không tạo nhật ký riêng, metadata PID nằm trong Settings. Gói cập nhật ghi các export mới dưới Exports của gói mới; các bản xuất lượt live vẫn ở gói đầu.

| Đường dẫn tuyệt đối | Byte |
|---|---:|
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\bao_cao_phien.html` | 6834 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\cells.sqlite3` | 16384 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\checkpoint.json` | 2851 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\collected.csv` | 263 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\failed_cells.csv` | 553 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\failed_exports.csv` | 1036 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\failed_queries.csv` | 138 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\failed_records.csv` | 1352 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\incomplete_records.csv` | 553 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\queries.txt` | 18 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\R001C002.csv` | 229 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\recovered_records.csv` | 569 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\recovery.sqlite3` | 45056 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\recovery_manifest.json` | 6947 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\retry_queue.csv` | 1751 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\scan_config.json` | 362 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\scheduler.lock` | 0 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\session_manifest.json` | 281 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\verified_download.zip` | 6105 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\data\sessions\2026-12\20261212_105423_HCMC_custom_fixture-recovery_8ef2b417f3e0\verified_merchants.xlsx` | 6888 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\merchant_grid__b2pfttv\cells.sqlite3` | 11436032 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\merchant_grid__b2pfttv\checkpoint.json` | 308399 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Data\merchant_grid__b2pfttv\scheduler.lock` | 0 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Logs\solaso-04438306affc4c06839449c74f16685d.log` | 173 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Logs\solaso-30b6c271844c43f3939c0732bce7131e.log` | 173 |
| `%USERPROFILE%\AppData\Local\Temp\solaso-live-fixture-2c3d7a4abc6b4febad0828f76024e312\Logs\solaso-905c7d35d3b54ded91d3226399f063f1.log` | 173 |
| `D:\SOLASO-Merchant-Scanner\data\database\enrichment.sqlite3` | 655360 |
| `D:\SOLASO-Merchant-Scanner\data\database\location_cache.sqlite3` | 3600384 |
| `D:\SOLASO-Merchant-Scanner\data\database\merchants.db` | 16551936 |
| `D:\SOLASO-Merchant-Scanner\data\database\scan_history.sqlite3` | 1458176 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\bao_cao_phien.html` | 4581 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\cells.sqlite3` | 16384 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\checkpoint.json` | 14720 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\collected.csv` | 268989 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\failed_cells.csv` | 138 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\failed_exports.csv` | 138 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\failed_queries.csv` | 138 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\failed_records.csv` | 138 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\incomplete_records.csv` | 138 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\queries.txt` | 10 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\R001C001.command.json` | 1020 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\R001C001.csv` | 268768 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\R001C001.log` | 9690 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\recovered_records.csv` | 138 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\recovery.sqlite3` | 45056 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\recovery_manifest.json` | 5396 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\retry_queue.csv` | 138 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\scan_config.json` | 349 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\scheduler.lock` | 0 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\session_manifest.json` | 379 |
| `D:\SOLASO-Merchant-Scanner\data\sessions\2026-12\20261212_105105_HCMC_Nguyen-Hue-ong-Khoi-Q-1-lich-su_ca-phe_484cb49fcf18\verified_merchants.xlsx` | 9232 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\enrichment.sqlite3` | 655360 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\enrichment.sqlite3-shm` | 32768 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\enrichment.sqlite3-wal` | 0 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\location_cache.sqlite3` | 3600384 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\merchants.db` | 16539648 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\merchants.db-shm` | 32768 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\merchants.db-wal` | 0 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Backups\20261212-105040-131513\scan_history.sqlite3` | 1454080 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Exports\deep_search\business_contacts.csv` | 47 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Exports\deep_search\research_results.csv` | 336464 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Exports\discovery\grid_scan_latest.csv` | 85243 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Exports\master\merchants_master.csv` | 4548702 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Exports\master\scan_history.csv` | 1166515 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Logs\solaso-d88dc6c429c04b54aef9c4e35d180f67.log` | 173 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\Settings\config.json` | 120 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner\SOLASO Merchant Scanner.exe` | 4608 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner-post-build\Logs\solaso-629c026f630746ac8eb4e4aa2d9589e6.log` | 158 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner-post-build\Settings\config.json` | 120 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner-post-build\Settings\server.json` | 185 |
| `D:\SOLASO-Merchant-Scanner\dist\SOLASO-Merchant-Scanner-post-build\SOLASO Merchant Scanner.exe` | 4608 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\deep-search-result.json` | 21118 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\discovery-result.json` | 1826 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\final-verification.json` | 506 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\fixture-path.txt` | 85 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\live_scan.py` | 1668 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\recovery_actions.py` | 2644 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\recovery_fixture.py` | 4396 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\recovery_followup.py` | 1546 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\regression.txt` | 396 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\research.py` | 1674 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\research-fixture.sqlite3` | 176128 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\research-fixture.sqlite3.research.lock` | 0 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\research-fixture.sqlite3-shm` | 32768 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\research-fixture.sqlite3-wal` | 0 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\research-retry-fixture.sqlite3` | 176128 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\restart_and_checkpoint.py` | 1998 |
| `D:\SOLASO-Merchant-Scanner\runtime\post-build-live\verify_production.py` | 3579 |
