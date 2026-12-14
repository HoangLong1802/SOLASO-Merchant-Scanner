# SOLASO Merchant Scanner

Giải nén vào thư mục Windows x64 có quyền ghi. Nhấp đúp `SOLASO Merchant Scanner.exe`
để mở cửa sổ desktop. Gắn workspace production theo hướng dẫn bên dưới.
Với gói mới dùng dữ liệu thử, mở EXE với tham số `init` trước. Dùng tham số
`menu` để mở các công cụ vận hành hoặc `stop` để dừng khi các tác vụ đã hoàn tất.
Chạy `create_shortcut.ps1` để tạo lối tắt. Nhật ký launcher và Streamlit nằm trong `Logs`.
Windows cần Edge WebView2 Evergreen Runtime. Nếu thiếu, cài từ trang Microsoft
https://developer.microsoft.com/microsoft-edge/webview2/#download-section.
Khi đang xử lý, nút đóng cho phép tiếp tục trong khay hoặc yêu cầu tạm dừng
Discovery sau ô hiện tại và chờ các tác vụ khác hoàn tất. Menu khay có mở lại,
toàn màn hình, thư mục xuất, logs, sao lưu và Trung tâm khôi phục.
Python và thư viện có sẵn. SearXNG là dịch vụ Docker riêng, dùng container
`solaso-searxng` đã được cấu hình tại `127.0.0.1:8080`. Chọn **4** để kiểm tra
hoặc khởi động dịch vụ hiện có.

## Gắn dữ liệu production

1. Dừng Streamlit cũ, các job, worker và kiểm tra cổng bảo trì của dự án.
   Sao lưu SQLite bằng công cụ cutover và xác minh checksum tệp gốc.
2. Đặt `workspace` trong `Settings/config.json` thành đường dẫn tuyệt đối
   của checkout đã cutover (ví dụ `"D:\\SOLASO-Merchant-Scanner"`).
   Launcher dùng đúng các database trong `data/migration/active_paths.json`.
   Giữ nguyên checkout gốc, checkpoint và raw CSV để các tham chiếu tuyệt đối
   tiếp tục hoạt động. Recovery, dữ liệu đầu vào và các phiên vẫn thuộc workspace.
   Các export cũ vẫn mở ở vị trí gốc. Bản xuất mới vào `Exports` của gói.
3. Kiểm tra số bản ghi và các phiên trong Data Manager. Chỉ vận hành một ứng dụng
   trên workspace production. Giữ nguyên thư mục nguồn trong suốt quá trình sử dụng.
   Nếu chuyển máy, thực hiện đối soát tham chiếu checkpoint và raw file trong
   cửa sổ bảo trì trước khi mở. Không tự đổi các đường dẫn tuyệt đối hàng loạt.

Nếu bản portable cũ đang chạy một phiên, có thể thêm
`existing_server_bundle` với đường dẫn tuyệt đối của gói cũ và dùng cùng
cổng, cùng workspace. Desktop xác minh tiến trình rồi mở server đó trong cửa sổ.
Các nút điều khiển lượt quét đang chạy vẫn thuộc phiên giao diện đã khởi tạo nó.
Khi server cũ đã dừng, Desktop tự khởi động server đi kèm ở lần mở tiếp theo.

## Cập nhật và quay lui

Build phiên bản mới bằng `Build_SOLASO.bat -Name SOLASO-Merchant-Scanner-vNext`.
Sau khi dừng launcher và hoàn tất sao lưu, giữ bản System và launcher cũ,
chuyển System và EXE của bản mới vào cùng thư mục gói. Giữ Data, Settings,
Exports, Backups và Logs tại chỗ. Để quay lui runtime, dừng ứng dụng và khôi
phục System và launcher cũ nếu chúng tương thích với schema hiện tại.
Giữ database hiện tại để bảo toàn các giao dịch đã ghi.
