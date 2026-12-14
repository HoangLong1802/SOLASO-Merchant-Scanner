# Khôi phục SOLASO trên Windows x64

Dùng PowerShell, tài khoản được cấp quyền kho riêng và ổ D. Cài Git, Python hệ thống 3.12 x64 kèm py launcher và WebView2 Evergreen cho Desktop. Mở lại PowerShell sau cài đặt.

~~~powershell
winget install --id Git.Git -e
winget install --id Python.Python.3.12 -e
winget install --id Microsoft.EdgeWebView2Runtime -e
~~~

## Máy cũ

Chỉ chạy sau khi mọi tác vụ hoàn tất và ứng dụng, listener đã đóng. Không mở lại trong lúc sao lưu. Không dùng thư mục đích đã tồn tại.

~~~powershell
Set-Location D:\SOLASO-Merchant-Scanner
py -3.12 -m scripts.maintenance.offline_backup save D:\SOLASO-Offline-Backup
~~~

Chỉ chuyển bản hoàn tất có manifest.json và payload qua ổ mã hóa. Giữ nguyên bản gốc. Phạm vi gồm data, phiên merchant_grid_*, các DB gốc và WAL, hàng đợi, checkpoint, thư mục xuất và archive trong checkout. Workspace portable riêng, đường dẫn tùy chỉnh bên ngoài và dịch vụ Docker cần xử lý riêng. Không đưa bản sao vào Git.

## Máy mới

Clone vào thư mục mới để giữ liên kết checkpoint tuyệt đối. Không mở ứng dụng trước khi khôi phục.

~~~powershell
git clone --branch main https://github.com/HoangLong1802/SOLASO-Merchant-Scanner.git D:\SOLASO-Merchant-Scanner
Set-Location D:\SOLASO-Merchant-Scanner
py -3.12 -V
py -3.12 -m pip install -r requirements.txt -c scripts/build/requirements.lock
~~~

Nếu chỉ phát triển với dữ liệu trống, bỏ qua lệnh tiếp theo. Khi có bản sao đáng tin cậy, đặt tại D:\SOLASO-Offline-Backup và chạy trước setup. Công cụ kiểm tra SHA-256, từ chối ghi đè và giữ cấu trúc DB, phiên, recovery và active_paths.json. Nếu lỗi, giữ nguyên bản sao và dừng khôi phục.

~~~powershell
py -3.12 -m scripts.maintenance.offline_backup restore D:\SOLASO-Offline-Backup
~~~

## Cài đặt và chạy

Setup tạo mẫu còn thiếu, cài phụ thuộc theo khóa Desktop, tải Gosom v1.30.1 x64 khi thiếu và kiểm tra SHA-256 bản tải. Giữ concurrency 1. Kiểm tra DB và checkpoint trong Recovery Center trước khi tiếp tục bất kỳ phiên nào.

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -Desktop
~~~

Cho giao diện web, dùng start.ps1 không có -Desktop trong một phiên riêng khi ứng dụng đã đóng.

## Dịch vụ tùy chọn

~~~powershell
winget install --id Docker.DockerDesktop -e
winget install --id UB-Mannheim.TesseractOCR -e
~~~

Bật WSL2 và Docker Desktop với Linux containers, chờ engine chạy. Cấu hình mẫu trong setup_searxng.ps1 tạo khóa cục bộ mới và chỉ bind localhost. Không chép khóa từ máy cũ.

~~~powershell
docker info
powershell -ExecutionPolicy Bypass -File .\setup_searxng.ps1
powershell -ExecutionPolicy Bypass -File .\check_searxng.ps1
~~~

Làm theo OCR_SETUP.md để cài và xác nhận mô hình vie, eng trong data/ocr/tessdata.

## Build EXE

Cần .NET Framework x64 có csc.exe, WebView2 và Python 3.12 x64 đúng khóa. Chạy trên máy rảnh.

~~~powershell
.\Build_SOLASO.bat
~~~

Nếu đã có bản trước, dùng .\Build_SOLASO.bat -Name SOLASO-Merchant-Scanner-vNext. Xem scripts/build/HUONG_DAN.md để liên kết workspace và checkpoint. Không đưa dist vào Git.
