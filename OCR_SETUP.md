# OCR tiếng Việt và tiếng Anh trên Windows

Quy trình đã được thử với Tesseract 5.4.0.20240606, Windows và Python 3.12. Chạy từ thư mục SOLASO.

```powershell
winget install --id UB-Mannheim.TesseractOCR --exact --source winget --version 5.4.0.20240606 --silent --accept-source-agreements --accept-package-agreements
$models = Join-Path $PWD 'data/ocr/tessdata'
New-Item -ItemType Directory -Force -Path $models | Out-Null
foreach ($lang in 'vie','eng') {
    $target = Join-Path $models "$lang.traineddata"
    if (!(Test-Path -LiteralPath $target)) {
        curl.exe -fsS --max-time 30 "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/65727574dfcd264acbb0c3e07860e4e9e9b22185/$lang.traineddata" --output "$target.download"
        if ($LASTEXITCODE) { throw "Không tải được mô hình $lang" }
        Move-Item -LiteralPath "$target.download" -Destination $target
    }
}
& "$env:ProgramFiles/Tesseract-OCR/tesseract.exe" --list-langs --tessdata-dir $models
```

Danh sách phải có `vie` và `eng`. Nếu cài ở vị trí khác, dùng `SOLASO_TESSERACT_EXE` và, khi cần, `SOLASO_TESSDATA_DIR`. Thư mục dữ liệu OCR cục bộ được Git bỏ qua.

Trong Deep Search, chọn OCR ảnh doanh nghiệp. Chỉ ảnh công khai trên cùng host của website chính thức, có nhãn liên hệ hoặc hợp tác, được đưa vào OCR. Tesseract dùng `vie+eng`. Ảnh được kiểm tra robots và giới hạn dung lượng. Kết quả OCR tạo mục kiểm tra thủ công, không lưu văn bản thô hay tự động đưa số điện thoại vào outreach.

[Tài liệu cài Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) · [Mô hình tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast/tree/4.1.0)
