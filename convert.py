import csv
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from openpyxl import load_workbook

from enrichment_queue import _normalize_phone
from excel_format import format_export_workbook


HEADERS = (
    "STT",
    "Tên doanh nghiệp",
    "Danh mục",
    "Địa chỉ",
    "Điện thoại",
    "Loại SĐT",
    "Link Zalo",
    "Website",
    "Email",
    "Trạng thái email",
    "Email khác",
    "Hotline / SĐT Website",
    "Đánh giá",
    "Lượt đánh giá",
    "Liên kết Google Maps",
    "Vĩ độ",
    "Kinh độ",
    "Công nghệ / CMS",
    "Pixel Quảng cáo & Đo lường",
    "Facebook",
    "Instagram",
    "LinkedIn",
    "TikTok",
    "YouTube",
    "X (Twitter)",
    "Lượt quét",
)

SOURCE_FIELDS = {
    "Tên doanh nghiệp": "title",
    "Danh mục": "category",
    "Địa chỉ": "address",
    "Điện thoại": "phone",
    "Website": "website",
    "Email": "emails",
    "Đánh giá": "review_rating",
    "Lượt đánh giá": "review_count",
    "Liên kết Google Maps": "link",
    "Vĩ độ": "latitude",
    "Kinh độ": "longitude",
}

ZALO_STATUS_HEADER = "Zalo verification status"


def export_phone_and_zalo(record):
    phone_values = []
    mobile = None
    for candidate in re.split(r"[;,/\n]+", str(record.get("phone") or "")):
        candidate = candidate.strip()
        if not candidate:
            continue
        number = _normalize_phone(candidate) if re.fullmatch(r"\+?[0-9 .()\-]+", candidate) else None
        phone_values.append(number[2] if number else candidate)
        if number and number[1] == "Di động" and not mobile:
            mobile = number[2]
    generated = f"https://zalo.me/{mobile}" if mobile else None
    phone = "; ".join(dict.fromkeys(phone_values)) or None
    evidence = record.get("_enrichment_evidence") or {}
    if isinstance(evidence, str):
        try:
            evidence = json.loads(evidence)
        except ValueError:
            evidence = {}
    provenance = str(evidence.get("zalo", "")) if isinstance(evidence, dict) else ""
    for field in ("zalo_oa", "zalo"):
        link = str(record.get(field) or "").strip()
        try:
            parts = urlsplit(link)
            usable = (parts.scheme in {"https", "http"} and parts.hostname in
                      {"zalo.me", "www.zalo.me", "oa.zalo.me", "zaloapp.com", "www.zaloapp.com"}
                      and bool(parts.path.strip("/")) and not (parts.username or parts.password))
        except ValueError:
            usable = False
        if usable:
            if field == "zalo" and "generated from" in provenance.casefold():
                break
            inferred = (field == "zalo" and link.rstrip("/") == generated
                        and not provenance.startswith(("https://", "http://")))
            return phone, link, "Unverified" if inferred else None
    return phone, generated, "Unverified" if generated else None


def write_phone_and_zalo(sheet, row, phone, zalo):
    phone_cell = sheet.cell(row, HEADERS.index("Điện thoại") + 1)
    phone_cell.value = phone
    if phone is not None:
        phone_cell.data_type = "s"
    zalo_cell = sheet.cell(row, HEADERS.index("Link Zalo") + 1)
    zalo_cell.value = zalo
    zalo_cell.hyperlink = zalo
    if zalo:
        zalo_cell.style = "Hyperlink"


def read_csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        if reader.fieldnames is None:
            raise ValueError(f"CSV không có dòng tiêu đề: {path.name}")
        if len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError("CSV có tên cột trùng lặp.")

        missing_fields = set(SOURCE_FIELDS.values()) - set(reader.fieldnames)
        if missing_fields:
            raise ValueError(
                "CSV thiếu các cột cần ánh xạ: " + ", ".join(sorted(missing_fields))
            )

        records = []
        for line_number, record in enumerate(reader, start=2):
            if None in record:
                raise ValueError(f"CSV có nhiều giá trị hơn tiêu đề tại dòng {line_number}.")
            records.append(record)
        return records


def convert():
    folder = Path(__file__).resolve().parent
    source_path = folder / "results.csv"
    template_path = folder / "template.xlsx"
    output_path = folder / "Merchant_Leads.xlsx"

    records = read_csv(source_path)
    workbook = load_workbook(template_path)
    if "Leads" not in workbook.sheetnames:
        raise ValueError("Không tìm thấy sheet 'Leads' trong template.xlsx.")

    sheet = workbook["Leads"]
    actual_headers = tuple(cell.value for cell in sheet[1])
    if actual_headers != HEADERS:
        raise ValueError("Tiêu đề hoặc thứ tự 26 cột trong template.xlsx không khớp.")

    for row in sheet.iter_rows(
        min_row=2, max_row=sheet.max_row, min_col=1, max_col=len(HEADERS)
    ):
        for cell in row:
            cell.value = None
            cell.hyperlink = None

    for row_number, record in enumerate(records, start=2):
        sheet.cell(row=row_number, column=1, value=row_number - 1)
        for column_number, header in enumerate(HEADERS[1:], start=2):
            source_field = SOURCE_FIELDS.get(header)
            value = record.get(source_field) if source_field else None
            cell = sheet.cell(row=row_number, column=column_number)
            cell.value = value or None
            cell.number_format = "@"
        phone, zalo, status = export_phone_and_zalo(record)
        write_phone_and_zalo(sheet, row_number, phone, zalo)
        if status:
            verification = workbook["Verification"] if "Verification" in workbook else workbook.create_sheet("Verification")
            headers = [cell.value for cell in verification[1]]
            column = headers.index(ZALO_STATUS_HEADER) + 1 if ZALO_STATUS_HEADER in headers else (
                1 if headers == [None] else len(headers) + 1
            )
            verification.cell(1, column, ZALO_STATUS_HEADER)
            verification.cell(row_number, column, status)

    format_export_workbook(workbook)
    workbook.save(output_path)
    print(f"Created {output_path.name} with {len(records)} data rows.")


if __name__ == "__main__":
    convert()
