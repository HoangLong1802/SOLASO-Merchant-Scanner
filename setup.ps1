[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$git = Join-Path $env:ProgramFiles 'Git\cmd\git.exe'
if (!(Get-Command git.exe -ErrorAction SilentlyContinue) -and !(Test-Path -LiteralPath $git)) {
    & winget install --id Git.Git --exact --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { throw "Git installation failed." }
}

$python = & py -3.12 -c "import sys; print(sys.base_prefix + '/python.exe')"
if ($LASTEXITCODE -ne 0 -or !$python -or !(Test-Path -LiteralPath $python)) {
    throw "Install system Python 3.12 x64 and the Python launcher."
}
& $python -m pip install --quiet --disable-pip-version-check -r requirements.txt -c scripts/build/requirements.lock
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
& $python -m pip check
if ($LASTEXITCODE -ne 0) { throw "Dependency verification failed." }

@'
import csv
from pathlib import Path

import app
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
    if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw "The approved Gosom executable requires Windows x64." }
    $uri = 'https://github.com/gosom/google-maps-scraper/releases/download/v1.30.1/google_maps_scraper-1.30.1-windows-amd64.exe'
    $staged = Join-Path $PSScriptRoot "gosom-$PID.download"
    try {
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -UseBasicParsing $uri -OutFile $staged
        if ((Get-FileHash -LiteralPath $staged).Hash -ne '6d99f69cb8d38a35cba7addd5b791fd16585d938ffb8f4fe44c1ec79feb3e773') {
            throw "Gosom SHA-256 mismatch."
        }
        Move-Item -LiteralPath $staged -Destination 'google-maps-scraper.exe'
    } finally {
        if (Test-Path -LiteralPath $staged) { Remove-Item -LiteralPath $staged }
    }
}
& .\google-maps-scraper.exe -version
if ($LASTEXITCODE -ne 0) { throw "Gosom startup check failed." }

Write-Output "Setup complete. Run .\start.ps1."
