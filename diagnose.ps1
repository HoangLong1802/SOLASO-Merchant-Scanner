[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, OSArchitecture, TotalVisibleMemorySize, FreePhysicalMemory | Format-List
Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors | Format-List
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { & nvidia-smi --query-gpu=name,memory.total --format=csv,noheader }
Get-PSDrive (Get-Item .).PSDrive.Name | Select-Object Name, Free | Format-List
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3.12 --version
    & py -3.12 -m pip check
    @'
import sqlite3
from pathlib import Path

for path in Path.cwd().glob("*.sqlite*"):
    if path.suffix not in {".sqlite", ".sqlite3"}:
        continue
    try:
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            tables = db.execute("SELECT count(*) FROM sqlite_schema WHERE type='table'").fetchone()[0]
            print(f"{path.name}: {tables} tables")
    except sqlite3.Error as error:
        print(f"{path.name}: {error}")
'@ | & py -3.12 -
} else { Write-Warning 'Python 3.12 launcher missing.' }
if (Test-Path 'google-maps-scraper.exe') { & .\google-maps-scraper.exe -version }
else { Write-Warning 'Gosom executable missing.' }
$latestError = Get-ChildItem -LiteralPath 'logs' -Filter 'streamlit-8501*.stderr.log' -File -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($latestError) { Get-Content -LiteralPath $latestError.FullName -Tail 12 }
