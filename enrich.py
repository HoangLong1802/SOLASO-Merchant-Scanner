import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from convert import HEADERS


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "Merchant_Leads_Grid.xlsx"
OUTPUT = ROOT / "Merchant_Leads_Enriched.xlsx"
ENRICHMENT_CHECKED_AT = "2026-12-07T12:09:56+07:00"

MOBILE_PREFIXES = frozenset(
    {
        "032", "033", "034", "035", "036", "037", "038", "039",
        "052", "056", "058", "059", "070", "076", "077", "078",
        "079", "081", "082", "083", "084", "085", "086", "088",
        "089", "090", "091", "092", "093", "094", "096", "097",
        "098", "099",
    }
)

FACEBOOK_PAGES = {
    "https://www.facebook.com/tadungcoffeehcm": (
        "Tà Đùng Coffee Farm HCM | Ho Chi Minh City",
    ),
    "https://www.facebook.com/solretreatcafe": (
        "Sol Retreat Cafe | Ho Chi Minh City",
    ),
    "https://www.facebook.com/cokernutcafe": (
        "Cokernut Cafe | Ho Chi Minh City",
    ),
}

ENRICHMENT_HEADERS = (
    "enrichment checked at",
    "enrichment source",
    "phone normalization",
    "Zalo verification",
    "website/contact findings",
    "evidence URLs",
)

COVERAGE_FIELDS = (
    "Điện thoại",
    "Loại SĐT",
    "Link Zalo",
    "Website",
    "Email",
    "Hotline / SĐT Website",
    "Công nghệ / CMS",
    "Pixel Quảng cáo & Đo lường",
    "Facebook",
    "Instagram",
    "LinkedIn",
    "TikTok",
    "YouTube",
    "X (Twitter)",
)


def _column_map(headers):
    return {header: index + 1 for index, header in enumerate(headers)}


def _present(value):
    return value is not None and bool(str(value).strip())


def _coverage(records):
    total = len(records)
    return {
        field: {
            "count": sum(_present(record.get(field)) for record in records),
            "total": total,
            "percent": round(
                100 * sum(_present(record.get(field)) for record in records) / total,
                1,
            )
            if total
            else 0.0,
        }
        for field in COVERAGE_FIELDS
    }


def _normalize_vietnamese_phone(value):
    if not _present(value):
        return None

    digits = re.sub(r"\D", "", str(value))
    if digits.startswith("0084"):
        digits = digits[2:]
    if digits.startswith("84"):
        local_number = "0" + digits[2:]
    elif digits.startswith("0"):
        local_number = digits
    else:
        return None

    if len(local_number) == 10 and local_number[:3] in MOBILE_PREFIXES:
        phone_type = "Di động"
    elif local_number.startswith("02") and len(local_number) in {10, 11}:
        phone_type = "Cố định"
    else:
        return None

    return f"+84{local_number[1:]}", phone_type, local_number


def _number(value, integer=False):
    if not _present(value):
        return None
    text = str(value).strip()
    if integer:
        text = text.replace(",", "").replace(" ", "")
    else:
        text = text.replace(",", ".")
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric value: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"Invalid numeric value: {value!r}")
    if integer:
        if number != number.to_integral_value():
            raise ValueError(f"Expected an integer value: {value!r}")
        return int(number)
    return float(number)


def _canonical_url(value):
    return str(value or "").strip().lower().rstrip("/")


def _website_finding(website, business_name):
    canonical = _canonical_url(website)
    if not canonical:
        return "No website or social URL was present in the source."

    page_data = FACEBOOK_PAGES.get(canonical)
    if page_data:
        og_title = page_data[0]
        if business_name.casefold() in og_title.casefold():
            return (
                f"Public Facebook preview metadata title matched the merchant: "
                f"{og_title}. The Facebook link was copied to the Facebook field. "
                "The inspected preview exposed no verified email, hotline, other "
                "social profile, CMS, or Pixel evidence."
            )
        return (
            f"Public Facebook preview title did not clearly match the merchant: "
            f"{og_title}. No fields were inferred from it."
        )

    if "www.thecoffeehouse.com" in canonical:
        return (
            "The existing source URL could not be checked: DNS did not resolve "
            "www.thecoffeehouse.com. No page content, email, hotline, social, CMS, "
            "or Pixel data was inferred."
        )

    return "No public-page evidence was collected for this URL."


def _evidence_urls(record, website):
    urls = []
    for value in (record.get("Liên kết Google Maps"), website):
        url = str(value or "").strip()
        if url and url not in urls:
            urls.append(url)
    return "; ".join(urls)


def enrich():
    if not SOURCE.is_file():
        raise FileNotFoundError(f"Input workbook not found: {SOURCE.name}")

    workbook = load_workbook(SOURCE)
    if "Leads" not in workbook.sheetnames:
        raise ValueError("Input workbook has no Leads sheet.")

    leads = workbook["Leads"]
    headers = tuple(cell.value for cell in leads[1])
    if headers != HEADERS:
        raise ValueError("Input workbook does not match the 26-column Axio schema.")

    columns = _column_map(headers)
    records = []
    for row_number in range(2, leads.max_row + 1):
        values = {
            header: leads.cell(row_number, column).value
            for header, column in columns.items()
        }
        if _present(values.get("Tên doanh nghiệp")):
            records.append((row_number, values))

    verification = (
        workbook["Verification"]
        if "Verification" in workbook.sheetnames
        else workbook.create_sheet("Verification")
    )
    verification_headers = [
        verification.cell(1, column).value
        for column in range(1, verification.max_column + 1)
    ]
    while verification_headers and verification_headers[-1] is None:
        verification_headers.pop()
    required_ids = ("Place ID", "CID", "Data ID")
    for header in required_ids:
        if header not in verification_headers:
            raise ValueError(f"Verification sheet is missing {header!r}.")
    data_rows = [
        row
        for row in range(2, verification.max_row + 1)
        if _present(verification.cell(row, 1).value)
    ]
    if len(data_rows) != len(records):
        raise ValueError("Lead and Verification rows do not align.")

    before = _coverage([record for _, record in records])
    checked_at = ENRICHMENT_CHECKED_AT
    for header in ENRICHMENT_HEADERS:
        if header not in verification_headers:
            verification_headers.append(header)
            verification.cell(1, len(verification_headers), header)
    verification_columns = _column_map(verification_headers)

    for record_index, (lead_row, record) in enumerate(records):
        verification_row = data_rows[record_index]
        raw_phone = record.get("Điện thoại")
        phone_result = _normalize_vietnamese_phone(raw_phone)
        phone_cell = leads.cell(lead_row, columns["Điện thoại"])
        phone_type_cell = leads.cell(lead_row, columns["Loại SĐT"])
        zalo_cell = leads.cell(lead_row, columns["Link Zalo"])

        if phone_result:
            normalized_phone, phone_type, local_number = phone_result
            phone_cell.value = normalized_phone
            phone_cell.number_format = "@"
            phone_type_cell.value = phone_type
            if phone_type == "Di động" and not _present(zalo_cell.value):
                zalo_cell.value = f"https://zalo.me/{local_number}"
                zalo_cell.number_format = "@"
            phone_finding = (
                f"Normalized to {normalized_phone}; classified as {phone_type} "
                "from Vietnamese numbering prefixes. No carrier or subscriber "
                "lookup was performed."
            )
        elif _present(raw_phone):
            phone_cell.number_format = "@"
            phone_type_cell.value = None
            phone_finding = (
                "Source phone was retained as text but could not be safely "
                "normalized or classified."
            )
        else:
            phone_finding = "No phone was present in the source; none was inferred."

        if _present(zalo_cell.value):
            if phone_result and phone_result[1] == "Di động" and zalo_cell.value.startswith(
                "https://zalo.me/"
            ):
                zalo_finding = (
                    "Potential Zalo link generated from the source mobile number; "
                    "unverified and not checked against a Zalo account."
                )
            else:
                zalo_finding = "Existing source link retained; not independently verified."
        else:
            zalo_finding = "No mobile source number was available; no link was generated."

        website = record.get("Website")
        canonical_website = _canonical_url(website)
        if canonical_website in FACEBOOK_PAGES:
            facebook_cell = leads.cell(lead_row, columns["Facebook"])
            if not _present(facebook_cell.value):
                facebook_cell.value = str(website).strip()
                facebook_cell.number_format = "@"

        website_finding = _website_finding(
            website, str(record.get("Tên doanh nghiệp") or "")
        )
        evidence_urls = _evidence_urls(record, website)
        enrichment_values = {
            "enrichment checked at": checked_at,
            "enrichment source": (
                "Existing Google Maps fields and bounded public-page metadata "
                "inspection; no paid API or AI."
            ),
            "phone normalization": phone_finding,
            "Zalo verification": zalo_finding,
            "website/contact findings": website_finding,
            "evidence URLs": evidence_urls,
        }
        for header, value in enrichment_values.items():
            cell = verification.cell(
                verification_row, verification_columns[header], value
            )
            cell.number_format = "@"

    for header in ("Place ID", "CID", "Data ID"):
        column = verification_columns[header]
        for row in data_rows:
            cell = verification.cell(row, column)
            if cell.value is not None:
                cell.value = str(cell.value)
            cell.number_format = "@"

    numeric_columns = {
        "Đánh giá": (False, "0.00"),
        "Lượt đánh giá": (True, "0"),
        "Vĩ độ": (False, "0.000000"),
        "Kinh độ": (False, "0.000000"),
    }
    for row_number, _ in records:
        for header, (is_integer, number_format) in numeric_columns.items():
            cell = leads.cell(row_number, columns[header])
            cell.value = _number(cell.value, integer=is_integer)
            cell.number_format = number_format
        for header in ("Điện thoại", "Link Zalo"):
            cell = leads.cell(row_number, columns[header])
            if cell.value is not None:
                cell.value = str(cell.value)
            cell.number_format = "@"

    for cell in verification[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
    for column in range(1, len(verification_headers) + 1):
        header = verification.cell(1, column).value
        content_width = max(
            (
                len(str(verification.cell(row, column).value or ""))
                for row in range(1, len(data_rows) + 2)
            ),
            default=len(str(header or "")),
        )
        verification.column_dimensions[get_column_letter(column)].width = min(
            max(content_width + 2, 14), 60
        )
    verification.freeze_panes = "A2"
    verification.auto_filter.ref = (
        f"A1:{get_column_letter(len(verification_headers))}"
        f"{len(data_rows) + 1}"
    )

    after_records = [
        {
            header: leads.cell(row_number, columns[header]).value
            for header in headers
        }
        for row_number, _ in records
    ]
    after = _coverage(after_records)
    workbook.save(OUTPUT)
    return {
        "rows": len(records),
        "checked_at": checked_at,
        "before": before,
        "after": after,
        "output": str(OUTPUT),
    }


if __name__ == "__main__":
    print(json.dumps(enrich(), ensure_ascii=True, indent=2))
