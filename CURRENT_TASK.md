# SOLASO Desktop 1.1.0 — 2026-12-12

- Build Windows GUI tại dist/SOLASO-Merchant-Scanner-Desktop, 366,97 MiB. PyWebView 6.2.1, WebView2, Python 3.12.10. Điểm vào scripts/build/desktop.py, launcher.py và launcher.cs. Cập nhật build, shortcut và start.ps1 -Desktop.
- Mở production qua shortcut Windows. WebView2 hiển thị 5.129 merchant tại lúc kiểm tra. Gắn server PID 43612 qua workspace, executable, PID và thời điểm tạo. Giữ phiên Gosom người dùng đang chạy. Đóng Desktop gắn ngoài để server tiếp tục; fixture do Desktop sở hữu đã qua close/restart và giải phóng cổng.
- Native resize, minimize/restore, ngăn trùng cửa sổ, lưu kích thước, upload CSV/XLSX, Save As Excel, HTML, ZIP recovery và mở thư mục phiên đều đạt. Windows Shell xác nhận NotifyIcon đăng ký. Chưa xác minh thông báo pop-up, F11 hoặc pause bằng tray trong lượt live. 90 test hồi quy đạt.
- Smoke fixture một ô cache, một merchant, không gọi nguồn ngoài. Production đang chạy nên không khởi tạo thêm lượt Gosom. Ảnh runtime/desktop-test/SOLASO-Desktop.png. Khi phiên cũ đã rảnh, dừng gói cũ an toàn rồi mở lại Desktop để nó tự quản lý server.

## 2026-12-14 — Đồng bộ GitHub
Giữ mã Desktop, Discovery, Deep Search, Community, Recovery, dữ liệu và đường dẫn trong cùng kho. setup.ps1 và update.ps1 dùng Python hệ thống 3.12 cùng khóa build. RESTORE_WINDOWS.md mô tả cài đặt, Gosom, OCR và Docker. scripts/maintenance/offline_backup.py thêm snapshot/restore có cổng bảo trì và SHA-256. Tăng phạm vi .gitignore, ẩn đường dẫn hồ sơ Windows trong báo cáo.
Đạt kiểm thử fixture sao lưu, từ chối worker, sai hash, ghi đè và pip dry-run. Cổng production chặn vì Gosom và Streamlit đang chạy. Chưa có bản sao production. Tiếp theo chạy save sau khi máy rảnh, kiểm tra phục hồi trên máy mới.
