# SearXNG cục bộ cho Deep Search

Dùng Docker Desktop ở chế độ Linux containers. Từ thư mục dự án chạy:

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ./setup_searxng.ps1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ./start_searxng.ps1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ./check_searxng.ps1
```

Setup dùng lại container `solaso-searxng` nếu đã có. Khi tạo mới, script dùng image chính thức, sinh khóa ngẫu nhiên và bật JSON. Container chỉ publish trên `127.0.0.1:8080`. Tệp `services/searxng/settings.yml` và `data/searxng_endpoint.txt` được Git bỏ qua. Giữ quyền truy cập cục bộ cho hai thư mục này.

Deep Search chấp nhận `http://127.0.0.1:8080` hoặc `http://127.0.0.1:8080/search`. Ứng dụng ưu tiên biến môi trường `SOLASO_SEARXNG_URL`, sau đó dùng cấu hình endpoint cục bộ. Endpoint bên ngoài yêu cầu HTTPS công khai và quyền sử dụng. Chọn **Kiểm tra SearXNG** để kiểm tra truy vấn JSON và xem engine phản hồi.

Ứng dụng lưu cache trong SQLite, chờ theo host và chỉ thử lại một lần cho timeout hoặc HTTP 502/504. HTTP 401, 403, 429 và 503 áp dụng cooldown có lưu trên đĩa và tuân theo Retry-After. CAPTCHA và lỗi upstream được hiển thị. URL ứng viên trong giao diện cần đối chiếu với bằng chứng trước khi xác minh liên hệ. Engine trả kết quả trống vẫn có thể được báo là kết nối được ở mức container.

[Tài liệu triển khai chính thức](https://docs.searxng.org/admin/installation-docker.html) · [Tài liệu Search API](https://docs.searxng.org/dev/search_api.html)
