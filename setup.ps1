[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw "Install Python 3.12 with the Windows Python launcher first."
}

if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
    & py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.12 virtual environment creation failed." }
}

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

@'
import csv
from pathlib import Path

from openpyxl import Workbook

from convert import HEADERS, SOURCE_FIELDS

result = Path("results.csv")
if not result.exists():
    with result.open("x", newline="", encoding="utf-8-sig") as file:
        csv.writer(file).writerow(dict.fromkeys(SOURCE_FIELDS.values()))

template = Path("template.xlsx")
if not template.exists():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Leads"
    sheet.append(HEADERS)
    sheet.freeze_panes = "A2"
    with template.open("xb") as file:
        workbook.save(file)
'@ | & $python -B -
if ($LASTEXITCODE -ne 0) { throw "Local startup file creation failed." }

if (-not (Test-Path -LiteralPath "google-maps-scraper.exe")) {
    Write-Warning "Copy your approved compatible Gosom executable here as google-maps-scraper.exe to enable online grid scanning."
}

Write-Output "Setup complete. Run .\start.ps1."
