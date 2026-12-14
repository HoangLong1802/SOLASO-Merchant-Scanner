# SOLASO recovery verification

## Runtime

### Windows portable — 2026-12-12

- Build Windows x64 bằng `Build_SOLASO.bat`. Python 3.12.10, Streamlit 1.68.0, SQLite 3.49.1 và 43 phụ thuộc đã khóa. Xác minh SHA-256 của 5.463 tệp. Data, Exports, Logs và Backups của gói phát hành rỗng.
- 90 test offline đạt. Chạy bản sao nguyên tệp từ thư mục ngoài gói trên cổng 8517. Lệnh start lặp giữ cùng PID. Dừng mềm, sao lưu bốn SQLite, gắn workspace mẫu, restart ra PID mới và cổng bảo trì đều đạt. Bản thử đầu dừng runtime nhưng Uvicorn còn mở. Bản phát hành dừng HTTP server và đã qua kiểm thử lại.
- Agent API mở Discovery, Deep Search, Khôi phục và Quản lý dữ liệu. Fixture kiểm tra SQLite integrity, replay, Recovery Queue, Deep Search Queue và checkpoint legacy lẫn theo tháng. Discovery hoàn thành một ô từ cache, lưu thêm một merchant fixture. Gosom help mã 0. Excel có 26 cột Axio, Arial 11 và số điện thoại giữ số 0 đầu.
- SearXNG container sẵn có trả HTTP 200 trên 127.0.0.1:8080. Chưa chạy Gosom live hoặc đo kết quả tìm kiếm từ engine. Production đọc kiểm tra có 4.999 merchant. Giữ 22 phiên legacy.

### Kiểm chứng trước khi đóng gói

- Before recovery, the browser rendered the old listener's Python executable from `.venv`, with the project-local `grid_scan.py`. That process predated the edited scanner modules. The temporary probe caused Streamlit to reload, so its sampled class already accepted `reserve` and `pressure`; the exact pre-reload failing binding was not captured.
- Regression reproduced the cited TypeError using the previous method signature. The real scheduling path now identifies a stale binding before launching Gosom. The healthy binding still enforces CPU, pressure and the RAM reserve.
- Verified stale listener rejection, guarded restart, system Python runtime, health on port 8501, and current listener reuse. Browser rendered the default HCMC map at zoom 11 with no Streamlit exception.

## Functional checks

- Streamlit Start dispatched one real Gosom adaptive cell in a temporary run. One query completed, retained one in-polygon merchant, committed it into temporary SQLite, and generated the portable CSV.
- 59 unit tests passed. Coverage includes adaptive subdivision, checkpoint reopening, source and scheduler lease protection, pause, failure-before-completion, global deduplication, research contact evidence, exact Axio columns and Arial Excel formatting.
- Cached Phú Nhuận district, Đức Nhuận ward and Phan Xích Long street resolved. Historical inner-city, full historical city and expanded city polygons measured about 494, 2,033 and 6,695 km² respectively. The full historical scope is derived from the existing cached boundaries.
- No citywide scan, live Deep Search revalidation or new street-source benchmark was performed. The installed local OSM POI index remains unavailable.

## Adaptive engine

Existing calibration on the i9-14900K processed 120,000 points with identical results in 36.65/30.53/25.58 ms median for 1/2/4 workers. SQLite inserted 5,000 fixture merchants in 0.160 s. One 16 MiB flushed write measured 1,737.4 MiB/s. The isolated engine smoke measured 14.03 s, 2.219 CPU s, 731 MiB peak Gosom-tree RSS and zero errors for one query. A nine-cell checkpoint reopened in 10.66 ms. Automatic mode uses the hardware-matched four-worker ceiling, downscales for small batches and pressure, and reserves 12 GiB plus launch headroom.
# Deep Search 2.0 verification

- Scanner baseline passed 6 resource/checkpoint tests and 4 merchant-store tests. Streamlit health remained healthy. Seven Deep Search regression tests passed, covering official-first short circuit, warm cache, pause/resume, hotline review, and bounded follow-up of a linked official Facebook page. AppTest verified all three modes and the four controls.
- Production selection used 7 restaurants, 7 cafés and 6 same-name/different-address candidates as a branch cohort. Three had an eligible direct website. The live fetch phase was blocked by the active Gosom Discovery worker on the shared source turn. SearXNG was absent. Live identity accuracy, contact yield, branch matching, and role error rates remain unmeasured.
- Controlled offline run used 20 synthetic pages. It completed 19 jobs and rejected one mismatched brand. It recorded 6 A-level owner contacts, 11 partnership contacts, 16 business phones, 0 verified Zalo, and 46/46 evidence rows with source, retrieval metadata and scope identifiers. Reviewed the 17 qualifying role rows against fixture truth and found zero incorrect roles or A-level branch assignments. The run took 0.432 s wall, 9.4 ms average job, 0.219 CPU seconds for the fixture run plus replay, and 138.36 MiB peak RSS. Warm replay hit 20/20 cached extractions with zero fetches.
- Fixture workbook preserves 26 Axio columns, Arial 11, evidence, contacts, verification and benchmark sheets. The fixture results are regression evidence and do not represent real merchant yield. Browser and OCR were not exercised. The benchmark files are ignored by Git.
# Multi-cell P0 verification

- Audited saved command metadata and persisted queue counters for R001C002 without reading historical logs. The command used 52 keywords, `-geo 10.6999564,106.5991448`, `-zoom 16`, `-depth 2`, and `-c 1`. Its cell bounds were 10.696755, 106.597913 to 10.703158, 106.600377. No bbox constraint or explicit HCMC term was recorded. The first 20 CSV rows were valid lat/lon, with latitudes 10.688883–10.799549. The source returned 935 rows, zero inside bbox, 113 outside the target, 822 inside target before deduplication and 820 retained. Geographic bias was not a proven restriction or coverage guarantee.
- Local end-to-end replay processed eight cached cells with 2,400 rows through the real scheduler and SQLite writer. All modes retained the same 1,680 unique in-area rows and had 25% duplicates among 2,240 in-area inputs. All had zero outside exports and zero network queries. Median wall times for 1/2/4 workers were 0.4209/0.3670/0.3583 s, median CPU 0.2500/0.2188/0.2656 s and peak RSS 142.10/142.43/142.83 MiB. Two workers had the lowest worst run, 0.3682 s versus 0.4554 and 0.4099 s. Automatic selected two based on at least 5% incremental median improvement and no worse observed worst run.
- 43 targeted tests passed (32 grid queue, 6 resource/checkpoint, 5 adaptive planner). Tests covered independent overlapping cache preparation, durable commits, invalid coordinates and clipped polygons, and one-second CPU sampling. Whole-cell Gosom coverage and concurrent live requests remain unverified. An existing Gosom process prevented a new source benchmark; it was not interrupted.

## P0 — Discovery và Deep Search độc lập, 2026-12-10

| Kiểm tra bằng Python 3.12 | Kết quả |
| --- | --- |
| Deep Search, điều khiển độc lập, SQLite và provider | 9/9 |
| Discovery, gồm khởi chạy Gosom mô phỏng khi Deep Search giữ khóa | 32/32 |
| Tài nguyên, checkpoint và tạm dừng Deep Search | 6/6 |
| Kho doanh nghiệp | 4/4 |
| Streamlit Agent API trên server cô lập | Đạt, thấy điều khiển tiếng Việt, số đang xử lý và cảnh báo thiếu provider |

Discovery mô phỏng giữ khóa nguồn trong khi Deep Search chuyển doanh nghiệp sang running. Stop Deep Search đưa doanh nghiệp về pending trong khi cell vẫn running. Khi Discovery mô phỏng được dừng, Deep Search hoàn tất doanh nghiệp đang xử lý. Mở lại các hàng đợi giữ được trạng thái và tiếp tục cell. Kiểm tra toàn vẹn SQLite đạt trên checkpoint lưới, dữ liệu research và kho merchant. Nạp cùng merchant từ Discovery và Research giữ một bản ghi trong kho.

SearXNG mô phỏng qua HTTP loopback xử lý 4 yêu cầu gồm health check, hai truy vấn tìm hai chi nhánh và một phản hồi 429. Hai chi nhánh hoàn tất và lưu URL bằng chứng riêng. Truy vấn lặp dùng cache. Kiểm tra lại qua kết nối SQLite mới giữ cooldown, với tổng yêu cầu HTTP vẫn là 4. Chưa kiểm tra engine thực do máy thiếu Docker/WSL và endpoint chưa cấu hình.

Đã kiểm tra cú pháp start.ps1 và git diff --check. Phiên production không được khởi động lại hoặc gửi lệnh dừng trong tác vụ.

## Deep Search 3.0 — 2026-12-10

Audit trước sửa: Maximum Research thử website đầu vào trước, chỉ gọi SearXNG khi cạn ứng viên, tối đa 5 truy vấn chung và 8 trang. Facebook và Zalo chỉ có đường đi từ bằng chứng trên website; Threads, Instagram và TikTok chưa có luồng tải từ ứng viên tìm kiếm. Báo cáo cũ không có mẫu số tải theo nền tảng. `contact_metrics` đã loại số tương đương trong hồ sơ nhập, nhưng không luôn truy được nguồn gốc Google Maps của bản ghi kho. Bản mới hiển thị số đầu vào theo đúng nghĩa đó.

| Chỉ số | Hiện trạng trước sửa | Deep Search 3.0 |
| --- | ---: | ---: |
| Hồ sơ thật cùng mẫu, cơ sở nghiên cứu cô lập | 20 | 20 |
| Thời gian tổng / trung bình mỗi hồ sơ | 40,98 / 2,05 giây | 31,88 / 1,60 giây |
| Truy vấn SearXNG thành công / URL ứng viên mới | 0 / 0 | 0 / 0 |
| URL có bằng chứng đã xác minh | 4 | 4 |
| Điện thoại chính thức mới | 0 | 0 |
| Liên hệ chủ/quản lý đã xác minh | 0 | 0 |
| Liên hệ đối tác/nhượng quyền đã xác minh | 0 | 0 |
| Liên hệ trùng / tổng liên hệ xác minh | 0 / 0 | 0 / 0 |
| Sai doanh nghiệp hoặc chi nhánh trong liên hệ được xác minh | Không có liên hệ để đánh giá | Không có liên hệ để đánh giá |
| Lỗi ghi nhận / lần chặn | 26 / 3 | 8 / 4 |

Bản mới ghi website tải thành công 5/10 (4 có bằng chứng, 1 thiếu bằng chứng), Facebook 0/1 và Instagram 0/1 vì bị chặn. Các nền tảng còn lại chưa có lần tải trong mẫu. Bản cũ thiếu dữ liệu để tính tỷ lệ tải theo nền tảng. Không có liên hệ quyết định đạt chuẩn để duyệt thủ công. Probe xác nhận Google CSE bị SearXNG treo vì quá nhiều yêu cầu. DuckDuckGo giữ cooldown từ CAPTCHA đã ghi nhận. Số lỗi và thời gian phản ánh luồng xử lý khi nguồn bị hạn chế, chưa đo được cải thiện về hiệu suất hoặc tỷ lệ tìm liên hệ.

Python 3.12: Deep Search 12/12, Local Database 4/4, Enrichment 8/8. Ca tích hợp mô phỏng chứng minh Maximum Research vẫn thử nguồn độc lập khi website đã có số đầu vào, ghi được bốn loại nguồn, không xuất số tuyển dụng và số từ trang Instagram chưa xác minh. Agent API xác nhận bộ chọn nguồn và bảng bằng chứng. Không cài thêm OCR hoặc trình duyệt. OCR cần Tesseract có sẵn và chỉ tạo mục đối chiếu thủ công. Nguồn registry, tuyển dụng, tin tức và hợp tác bên thứ ba cần danh sách host đã được phép.

## Khôi phục khả dụng nguồn Deep Search — 2026-12-10

- Cấu hình SearXNG có hai engine web tổng quát đang bật. Google CSE có trạng thái treo do quá nhiều yêu cầu, DuckDuckGo từng trả CAPTCHA. Giữ cooldown của hai nguồn, không gọi lại khi đang chờ. Probe riêng với hai engine tin tức đã bật: Reuters lỗi HTTP trong 0,39 giây. Wikinews trả JSON hợp lệ nhưng 0 kết quả trong 0,62 giây. Chưa xác nhận engine nào trả URL doanh nghiệp hữu ích trong lần này.
- Bộ tải thật đọc được website, Yellow Pages, trang chủ cổng đăng ký, tuyển dụng Highlands, trang Hồng Trà Ngô Gia và tin Highlands. Đây là kiểm tra tải trang công khai, riêng mẫu danh bạ và đăng ký mới kiểm tra trang chủ. Trang nhượng quyền ToCoToCo timeout. Facebook bị robots từ chối. Bài VnExpress gặp CAPTCHA. Không đổi cách truy cập sau khi nguồn từ chối.
- Lặp đúng nhóm 20 hồ sơ trên SQLite nghiên cứu cô lập. 64,67 giây. 0 HTTP tìm kiếm, 0 truy vấn trùng phát ra mạng, 0 kết quả hữu ích và 0 URL mới từ engine. Tải 6/14 lần thử (website 5/10, nhượng quyền 1/2, Facebook 0/1, Instagram 0/1) và bỏ qua 13 URL nguồn tạm dừng. Giữ 4 URL bằng chứng, 0 số kinh doanh mới, 0 liên hệ chủ/quản lý/hợp tác, 0 ảnh phù hợp trong mẫu. Không có liên hệ mới để đo gán sai chi nhánh. 9 lỗi ghi nhận, 4 lượt chặn. Đây là phép đo đường tải trực tiếp khi engine bị hạn chế, không so sánh hiệu năng tìm kiếm.
- Tesseract 5.4.0.20240606 đã cài qua WinGet và xác minh hash gói. Test OCR thực với `vie+eng`: tiếng Việt 35/36 ký tự, tiếng Anh 47/47, ảnh song ngữ 40/41, ảnh menu 21/28. Exact character accuracy tính bằng 1 trừ khoảng cách Levenshtein chia độ dài chuẩn, chuẩn hóa NFC, khoảng trắng và chữ hoa/thường. 94,1% trên cả bốn ảnh, 98,4% trên ba ảnh liên hệ. Quyết định đưa vào diện đối chiếu đúng 4/4. OCR không chép số thô vào bằng chứng.
- Python 3.12: 14 Deep Search, 4 Local Database, 8 Enrichment đạt. Test mới chứng minh truy vấn rỗng khác giới hạn, bỏ trùng trong kế hoạch, dùng cache còn hạn khi engine bị CAPTCHA và không gọi upstream trong cooldown. `git diff --check` đạt ngoài cảnh báo chuẩn hóa CRLF.

## Community Intelligence — 2026-12-11

- Nhập có phép và BD review trong SQLite. Phân quyền liên hệ độc lập với mức xác minh. Kiểm thử nhập trùng, hai chi nhánh, sai địa chỉ, tuyển dụng và thu hồi quyền. Tệp BD chỉ chứa liên hệ S/A/B có quyền còn hiệu lực. Giữ Axio 26 cột Arial 11.
- Mẫu 20 hồ sơ, 61,75 giây: tải 5/13 trang, 3 URL bằng chứng khớp danh tính khi đối chiếu lại, 0 URL mới, 0 vai trò rõ được chấp nhận, 0 liên hệ mới hoặc hợp tác. Google CSE báo quá nhiều yêu cầu ở probe. DuckDuckGo được giữ trong cooldown. Không có quyền API Meta được cấu hình. Không có ca liên hệ thật để duyệt hoặc đo gán sai vai trò. Fixture BD chạy lưu, cấp và thu hồi quyền.
- OCR thực 122/124 ký tự trên ba ảnh liên hệ, phân luồng đúng 4/4 fixture. 29 kiểm thử đạt, Agent API và Streamlit AppTest cô lập đạt. Không restart production.

## Khôi phục checkpoint Gosom — 2026-12-11

- Kiểm tra chỉ đọc checkpoint merchant_grid__b2pfttv: PID 22712 đã biến mất, R063C073 là ô duy nhất còn running, 84 ô done và 12.803 pending. Mã cũ chặn Resume theo tên tiến trình trước khi kiểm tra quyền sở hữu checkpoint.
- 42 kiểm thử scanner đạt. Fixture xác nhận Windows restart, PID tái sử dụng, executable trùng tên ở đường dẫn khác, worker thuộc phiên khác, hai worker hợp lệ cùng phiên và bảo toàn ô done. Không thực hiện Resume production hay chạy toàn bộ hàng đợi.

## P0 — Toàn vẹn dữ liệu, đối soát và retry — 2026-12-11

Audit mã: bộ đọc CSV một phần cũ dừng khi gặp dòng sai độ rộng, lần xuất Excel cũ ghi trực tiếp theo tên đích và lỗi xuất không có hàng đợi lâu dài. SQLite merchant có mã sự kiện theo lô, chỉ số bản ghi, và nội dung chuẩn hóa theo schema, được tái sử dụng khi retry.

| Tệp nguồn kiểm tra chỉ đọc | Sự kiện mới | Sự kiện trùng | Chưa thấy sự kiện |
| --- | ---: | ---: | ---: |
| R056C069.csv | 14 | 62 | 0 |
| R063C074.csv | 16 | 57 | 0 |
| R063C075.csv | 10 | 61 | 0 |
| R063C073.csv | 0 | 0 | 76 |

Phiên merchant_grid__b2pfttv có 85 tệp CSV theo ô. Kiểm tra bốn tệp là kiểm tra mẫu, không suy rộng sang các tệp còn lại hoặc các phiên khác. 76 dòng là dòng hợp lệ trong vùng và thiếu mã sự kiện tương ứng, chưa kết luận đó là 76 merchant chưa tồn tại. Khi đăng ký, Windows trả PermissionError cho scheduler.lock. Không sửa tệp gốc, không nhập lại, không lấy quyền sở hữu phiên.

Python 3.12: 5 recovery dữ liệu, 32 grid queue, 4 Gosom recovery, 6 scan resources và 4 merchant store đạt. Streamlit AppTest hiển thị Recovery Center từ SQLite cô lập. Fixture bao gồm CSV một phần có dòng hỏng, lỗi SQLite, retry lặp, tạo lại hàng đợi từ đĩa, thay thế Excel bị khóa, kiểm tra workbook hỏng, chỉ đặt lịch ô được chọn, và chặn COMPLETED_VERIFIED nếu Excel thiếu hoặc bị sửa. Các lỗi Windows restart và PID stale được mô phỏng, không can thiệp production. Không có benchmark thông lượng được thực hiện.

## Chuẩn bị tái cấu trúc và vòng đời dữ liệu — 2026-12-11

- Hai lần kiểm kê chỉ đọc; manifest cuối `data/migration/inventory_20261211_paths.json` có 120 mục, 55 SHA-256 tệp mã/tài liệu. Kết quả 22 phiên gồm 1 đang chạy, 5 gián đoạn hoặc có dấu checkpoint cũ, 16 chưa đủ bằng chứng. Không đánh dấu phiên hoàn tất đã đối soát khi thiếu manifest xác minh. Không duyệt nội dung log hay di chuyển tệp.
- SQLite merchants tăng từ 3.362 lên 3.436 trong lúc Gosom PID 9408 còn hoạt động. Các số đếm là hai thời điểm đang ghi, không phải so sánh migration. Snapshot cuối có 13.744 alias, 9.810 observation, 21 scan. Enrichment 400 research job, 0 evidence, 0 review. Scan history 153 completed_queries. local_osm.sqlite3 không có.
- Audit hàng R063C073 tìm lại 76 dòng hợp lệ trong vùng chưa có sự kiện tương ứng. Chưa đăng ký tác vụ sản xuất và chưa reimport. Các phiên còn lại chỉ được phân loại ở mức metadata.
- 7 assertion fixture đạt với phiên active, stale, đã xác minh, DB thiếu không bị tạo, đọc DB không đổi byte và đích export master. Compile Python 3.12 đạt. Health 8501 và 8080 đạt. Chưa có cutover để kiểm tra lại startup, Gosom, Deep Search, xuất tệp hoặc toàn vẹn SQLite sau di chuyển.

## Chuẩn bị an toàn và đối soát trước cutover — 2026-12-11

- Dùng lại manifest kiểm kê 161 CSV. Đối soát thành công 160 tệp. Một tệp bị bỏ qua vì thuộc worker đang ghi. Kết quả dòng: 5.945 trùng, 3.088 mới đã có sự kiện, 493 ngoài vùng và 1.107 thiếu sự kiện. Kiểm tra danh tính trên chính snapshot SQLite phân 1.107 dòng thành 521 khớp merchant hiện có và 586 chưa khớp. Đây là số dòng, không phải số merchant duy nhất. SQLite trong snapshot có 3.780 merchant và 10.326 sự kiện.
- R063C073 giữ 76 dòng gồm 65 khớp merchant và 11 chưa khớp. Tệp gốc được sao nguyên byte sang thư mục local ignored theo SHA-256. Manifest lưu session, đường dẫn, dòng, batch, checksum và kết quả đối chiếu ID. Không ghi database hàng đợi production.
- 16 phiên chưa phân loại trước đây có checkpoint running và không thấy Gosom khớp phiên. Kiểm tra năm phiên gián đoạn cũ xác nhận PID 22712, 28644, 38868 và 27740 không còn tồn tại. Phiên oxrmlii2 có trạng thái stopped và không ghi PID. Tệp gốc vẫn được giữ.
- 5 kiểm thử Python 3.12 đạt: phân giải đường dẫn, chặn khi giả lập worker hoạt động, backup WAL và dựng bản sao lặp lại, chặn rollback khi DB khác nhau, và đối soát SQLite chỉ đọc. Dry-run production thành công. PID 9408 vẫn hoạt động với executable đúng checkout, giờ tạo 12:32:43. Chưa chạy integrity check và backup trên SQLite production, chưa cutover.

## Điều kiện đối soát tệp cuối — 2026-12-11

Đọc lại manifest để xác định R001C036.csv của merchant_grid_g4tu99ka là tệp duy nhất chưa đối soát. Kiểm tra PID 9408 còn tồn tại với đúng executable và thời điểm tạo. Điều kiện dừng an toàn chưa đạt, chưa đối soát tệp cuối hoặc chạy kiểm thử dữ liệu mới.

## Đối soát thử trước cutover — 2026-12-11

Thử 1.107 tham chiếu ứng viên trên bản sao SQLite được tạo từ kết nối nguồn chỉ đọc. Kiểm tra lại chính tham chiếu nguồn, SHA-256, tọa độ trong vùng và dữ liệu định danh, không chạy lại cuộc kiểm kê 160 CSV. Bản sao trước/sau có 4.313/4.502 merchant, 11.112/12.219 sự kiện. 521 dòng khớp merchant hiện có. Nhóm 586 chưa khớp tạo 189 merchant duy nhất và 397 dòng trùng. Toàn bộ ID cũ được giữ. SQLite integrity_check đạt. Replay 1.107 dòng không đổi số merchant hay sự kiện. Các con số này chỉ áp dụng cho snapshot thử.

Rà 20 checkpoint nghi gián đoạn, bốn PID lưu đã biến mất, 16 không có PID đã lưu. Báo cáo lưu active cell, checkpoint_at và đếm ô trạng thái lấy trực tiếp từ SQLite. Chưa sửa 20 checkpoint và không đánh dấu ô chưa xong là done. PID 9408 vẫn ghi R001C036.csv, nên dừng trước đăng ký recovery, sửa checkpoint, staging và cutover.

63/63 kiểm thử đạt: Grid Queue 32, Gosom Recovery 4, Merchant Research 14, Data Recovery 5, Community 3 và Migration Preparation 5. Đã kiểm tra các fixture checkpoint, cache workers, recovery và Axio. Không tuyên bố xác minh runtime sau cutover.

## Cổng thực thi migration — 2026-12-11

Cổng assert_idle trả lỗi Production workers still present. Gosom PID 9408 được nhận diện lại theo executable và thời điểm tạo, phiên merchant_grid_g4tu99ka. Streamlit PID 41856 vẫn nghe cổng 8501. Cutover dừng trước bước ghi. Không chạy lại audit hay bộ 63 test cũ. Không có kết quả production sau migration.

## Mở cửa sổ bảo trì — 2026-12-11

Thử vào maintenance_window bằng Python 3.12. Cổng dừng trước khi lấy khóa vì vẫn phát hiện Gosom PID 9408 thuộc merchant_grid_g4tu99ka. Listener Streamlit 8501/8502 đã dừng. Không chạy lại audit hay fixture và không có giao dịch migration production.

## Cutover production — 2026-12-11

- Gosom PID 9408 nhận Ctrl+C trong console chỉ gồm cây worker đã xác minh, ghi nhận shutdown rồi thoát mã 1. Streamlit cũ đã dừng. Cổng bảo trì qua. R001C036 có 1.623 new đã ghi, 1.030 duplicate, 93 ngoài vùng và 176 pending. Không đánh dấu ô hoàn tất.
- Backup SQLite dùng API backup và đối chiếu fingerprint nhất quán. Pilot có 258 tệp kiểm tra SHA-256, SQLite và checkpoint. Hàng đợi recovery ghi production 1.283 sự kiện gồm 288 ID merchant mới, 995 trùng. Trước/sau: 4.711/4.999 merchant và 11.686/12.969 sự kiện. Lặp lại: 1.283 replay, không thêm dữ liệu. Giữ toàn bộ ID cũ. Backup checkpoint trước khi chuyển 21 trạng thái sang interrupted. Không sửa dữ liệu ô đang chạy hoặc đã hoàn tất.
- Giải đường dẫn đang dùng cho merchants, enrichment, history và location trỏ data/database. Cả bốn integrity_check OK. Giữ DB trước cutover để đối chiếu. 19 module đặt trong src, wrapper root giữ import cũ. Archive 22 phiên, 630 tệp, giữ các phiên gốc làm đích Resume. Các phiên mới được phân theo tháng. Export 6 tệp legacy và 48 tệp snapshot recovery. Tệp master mới có 4.999 dòng, chính xác 26 cột Axio và Arial 11.
- Startup Streamlit 8501 bằng Python312, PID 39984. Health Streamlit và SearXNG đạt. Gosom tại đường dẫn mới trả v1.30.1. 72 test đạt trên Python 3.12, thêm AppTest Data Manager với 22 phiên và smoke tạo rồi mở lại checkpoint dưới data/sessions trên fixture. Không quét toàn vùng hoặc làm mới benchmark tìm nguồn.


## Cutover SOLASO đã kích hoạt — 2026-12-11

- Gosom PID 9408 thoát sau Ctrl+C có xác minh console, mã thoát 1. Cổng bảo trì qua. R001C036 có 2.922 dòng, 176 thiếu sự kiện. Giữ ô gián đoạn. Pilot kiểm tra 258 tệp và backup SQLite nhất quán.
- Recovery production: 4.711 → 4.999 merchant, 11.686 → 12.969 sự kiện. Thêm 288 merchant duy nhất, 995 dòng trùng có provenance. Lặp lại 1.283 dòng không ghi thêm. Giữ toàn bộ ID cũ. Chuyển 21 checkpoint sang interrupted, gồm phiên mới dừng. Không đổi trạng thái ô hoàn tất hoặc dang dở trong SQLite.
- `active_paths.json` kích hoạt bốn DB tại `data/database/`. Chuyển 19 module vào `src/` với wrapper, lưu 630 tệp của 22 phiên vào `archive/legacy/current/`. Giữ nguyên đường dẫn Resume legacy. Phiên mới dưới `data/sessions/YYYY-MM/`. Data Manager và Recovery Center hoạt động. Mirror 48 tệp báo cáo. Export master 4.999 dòng, đủ 26 cột Axio, Arial 11.
- Streamlit PID 39984 dùng Python 3.12 trên 8501, SearXNG health đạt. Bốn DB đạt integrity_check. 72 test đạt, Data Manager thấy 22 phiên, fixture phiên mới mở lại checkpoint thành công. Không chạy scan diện rộng hoặc gọi thêm nguồn tìm kiếm thực. Bước tiếp theo: tiếp tục từng checkpoint qua Discovery khi người vận hành chọn.

## Kiểm thử live sau build — 2026-12-12

Xem POST_BUILD_TEST_REPORT.md để biết số liệu Discovery, kiểm thử lỗi, Deep Search, toàn vẹn và danh sách đường dẫn đã xác minh.

## Launcher 1.0.1 — 2026-12-12

- Tái hiện EXE cũ không tham số: stdout hiện menu, stdin rỗng làm EOFError, mã 1. Không phải lỗi dependency, cổng hay database.
- EXE mới cold start với cwd khác, mở qua Windows Shell và giữ PID 43612 khi mở lại. Cốc Cốc có kết nối tới 8501. Edge headed chạy qua từng tab Discovery, Deep Search (Community Intelligence), Local Database (5.002 merchant), Data Manager và Recovery Center, không thấy exception.
- Fixture xung đột cổng bị từ chối. Fixture SearXNG không kết nối vẫn trả health 200. Fixture thiếu Python hiển thị dialog lỗi tiếng Việt với nút Mở nhật ký, Thử lại và Đóng; đóng dialog trả mã 1 và nhật ký chứa ngoại lệ. 90 regression đạt.
- Phiên live Quận 3: 20261212_111827_HCMC_Vo-Van-Tan-Nguyen-Thi-Minh-Khai-Q-3-_tiem-banh_595a85fa4de9; 1/1 ô, 17,45 giây, 16 dòng ngoài vùng, 0 chưa đối soát. Checksum CSV khớp, Excel có 26 cột và chỉ có hàng tiêu đề, SQLite production giữ 5.002 merchant và 12.974 sự kiện.
- Log startup: dist/SOLASO-Merchant-Scanner-post-build/Logs/launcher-20261212-111939-091-43388.log. Log Streamlit: solaso-122b572ce8294c12b18e54f7dbe5c449.log. SHA-256 gói production đạt.

## SOLASO Desktop 1.1.0 — 2026-12-12

- Build 384.794.736 byte (366,97 MiB) gồm tài nguyên phát hành và manifest checksum. Xác minh 5.634 hash. Bản thực thi tại dist/SOLASO-Merchant-Scanner-Desktop. Shortcut %USERPROFILE%\Desktop\SOLASO Merchant Scanner.lnk mở đúng EXE và dùng trường Arguments rỗng.
- WebView2 hiển thị 5.129 merchant production lúc kiểm tra. Discovery, Deep Search, Community Intelligence, Local Database, Data Manager và Recovery Center mở trong cửa sổ Desktop. Không có cổng DevTools lắng nghe sau kiểm thử.
- Fixture xác minh resize 1.050 × 740, minimize, restore, lưu kích thước, singleton, khởi động lại và giải phóng cổng khi thoát. Native Save As ghi Excel Axio 26 cột Arial 11, HTML và ZIP recovery. Upload CSV/XLSX và nút mở thư mục recovery hoạt động. SearXNG fixture offline, ứng dụng vẫn mở. Windows Shell xác nhận NotifyIcon đăng ký. Chưa kiểm chứng pop-up, F11 hoặc pause từ tray trong phiên live.
- Smoke Discovery cache một ô, một dòng. Workspace production dùng server PID 43612 để giữ phiên Gosom đang chạy. Giữ nguyên dữ liệu, checkpoint và export cũ. 90 test hồi quy đạt.
- Ảnh native: runtime/desktop-test/SOLASO-Desktop.png. Log mở shortcut: dist/SOLASO-Merchant-Scanner-Desktop/Logs/launcher-20261212-113532-360-42080.log. Xuất mới khi Desktop sở hữu server nằm trong Exports của gói Desktop; Recovery của phiên mới nằm trong data/sessions của workspace.
