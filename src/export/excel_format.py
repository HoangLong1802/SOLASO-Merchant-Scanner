"""Shared presentation for exported workbooks."""

import math
import re
from urllib.parse import urlsplit

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet


BODY = Font(name="Arial", size=11)
HEADER = Font(name="Arial", size=11, bold=True, color="FFFFFFFF")
LINK = Font(name="Arial", size=11, color="FF0563C1", underline="single")
HEADER_FILL = PatternFill("solid", fgColor="FF1F4E78")
ALIGNMENT = Alignment(vertical="center", wrap_text=True)
PHONE_FIELDS = {"điện thoại", "hotline / sđt website", "phone", "business phone", "hotline"}
LINK_FIELDS = {"link zalo", "zalo", "zalo_oa", "facebook", "website", "source_url"}


def _link_target(value, field):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if any(character.isspace() for character in text):
        return None
    if "://" not in text:
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        hostname = parts.hostname
        if parts.scheme not in {"http", "https"} or not hostname or parts.username or parts.password:
            return None
    except ValueError:
        return None
    if "." not in hostname or not re.fullmatch(r"[\w.-]+", hostname):
        return None
    if field in {"link zalo", "zalo", "zalo_oa"} and not (
        hostname == "zalo.me" or hostname.endswith(".zalo.me") or hostname == "zaloapp.com"
        or hostname.endswith(".zaloapp.com")
    ):
        return None
    if field == "facebook" and not (
        hostname in {"facebook.com", "fb.com", "fb.me"} or hostname.endswith((".facebook.com", ".fb.com"))
    ):
        return None
    return text


def format_export_workbook(workbook):
    for sheet in workbook.worksheets:
        if not isinstance(sheet, Worksheet):
            continue
        headers = [str(cell.value or "").strip().casefold() for cell in sheet[1]]
        discriminator = headers.index("field") if "field" in headers and "value" in headers else None
        widths = [10] * len(headers)
        last_row = 1
        for row in sheet.iter_rows():
            first_row = row[0].row == 1
            if any(cell.value is not None for cell in row):
                last_row = row[0].row
            value_field = str(row[discriminator].value or "").strip().casefold() if discriminator is not None else ""
            wrapped_lines = 1
            for index, cell in enumerate(row):
                field = value_field if headers[index] == "value" and discriminator is not None else headers[index]
                cell.font = HEADER if first_row else BODY
                cell.alignment = ALIGNMENT
                if first_row:
                    cell.fill = HEADER_FILL
                elif field in PHONE_FIELDS:
                    cell.number_format = "@"
                    if cell.value is not None and cell.data_type != "f":
                        cell.value = str(cell.value)
                        cell.data_type = "s"
                elif field in LINK_FIELDS and not cell.hyperlink:
                    if target := _link_target(cell.value, field):
                        cell.hyperlink = target
                if not first_row and cell.hyperlink:
                    cell.font = LINK
                if cell.value is not None:
                    lengths = [len(line) for line in str(cell.value).splitlines()] or [0]
                    widths[index] = min(48, max(widths[index], max(lengths) + 3))
                    wrapped_lines = max(wrapped_lines, sum(max(1, math.ceil(length / 44)) for length in lengths))
            if wrapped_lines > 1:
                height = sheet.row_dimensions[row[0].row].height or 15
                sheet.row_dimensions[row[0].row].height = max(height, min(120, 15 * wrapped_lines))
        for index, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        if any(headers):
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last_row}"
