"""Export the first ten Leads rows with manually reviewed public evidence."""

import argparse
import re
from itertools import islice
from pathlib import Path

from openpyxl import Workbook, load_workbook

from enrichment_queue import _normalize_phone


REVIEWED = {}
FIELDS = ("Website", "Email", "Facebook", "Zalo OA", "Zalo business hotline")


def sample(path):
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = workbook["Leads"].values
        headers = next(rows)
        required = {"Tên doanh nghiệp", "Địa chỉ", "Điện thoại", "Liên kết Google Maps"}
        if not required.issubset(headers):
            raise ValueError("Leads does not have the required Axio columns.")
        merchants = [dict(zip(headers, row)) for row in islice(rows, 10)]
    finally:
        workbook.close()
    if len(merchants) < 10:
        raise ValueError("Leads must contain at least ten merchants.")
    return merchants


def phone_details(value):
    classes = {"Di động": "Mobile", "Cố định": "Landline"}
    phones = {}
    for candidate in re.split(r"[,;/\n]+", str(value or "")):
        normalized = _normalize_phone(candidate)
        if normalized:
            phones[normalized[0]] = classes[normalized[1]]
    return "; ".join(phones), "; ".join(phones.values())


def export(source, output):
    if source.resolve() == output.resolve():
        raise ValueError("Choose a separate output workbook.")
    merchants = sample(source)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Quick Enrichment"
    sheet.append([
        "Source row", "Merchant", "Address", "Original phone", "Normalized phone",
        "Phone type", "Phone source URL", "Phone status",
        *(column for field in FIELDS for column in (field, f"{field} source URL", f"{field} status")),
    ])
    for index, merchant in enumerate(merchants, 2):
        name = merchant["Tên doanh nghiệp"]
        address = merchant["Địa chỉ"]
        raw_phone = merchant["Điện thoại"]
        number, phone_type = phone_details(raw_phone)
        status = "Format validated from listing" if number else (
            "Unrecognized source format" if raw_phone else "Missing"
        )
        evidence = next(
            (fields for (label, branch), fields in REVIEWED.items()
             if label == name and str(address or "").startswith(branch + ",")),
            {},
        )
        sheet.append([
            index, name, address, raw_phone, number, phone_type,
            merchant["Liên kết Google Maps"] if raw_phone else None, status,
            *(value for field in FIELDS
              for value in evidence.get(field, (None, None, "No verified value found"))),
        ])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    workbook.save(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, default=Path("quick_enrichment_poc.xlsx"))
    args = parser.parse_args()
    export(args.source, args.output)


if __name__ == "__main__":
    main()
