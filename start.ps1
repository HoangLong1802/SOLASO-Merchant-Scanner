[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8501,
    [switch]$NoBrowser,
    [switch]$Restart,
    [switch]$Desktop
)

$ErrorActionPreference = "Stop"
if ($Desktop) {
    $desktopExe = Join-Path $PSScriptRoot 'dist/SOLASO-Merchant-Scanner-Desktop/SOLASO Merchant Scanner.exe'
    if (!(Test-Path -LiteralPath $desktopExe -PathType Leaf)) { throw 'Build the desktop distribution first.' }
    Start-Process -FilePath $desktopExe -WorkingDirectory (Split-Path -Parent $desktopExe)
    return
}
Set-Location -LiteralPath $PSScriptRoot
$url = "http://127.0.0.1:$Port"
$logs = Join-Path $PSScriptRoot 'logs'
$pidFile = Join-Path $logs "streamlit-$Port.pid"
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    if (!(Test-Path -LiteralPath $pidFile)) { throw "Port $Port is already occupied." }
    $serverId = Get-Content -LiteralPath $pidFile -TotalCount 1
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$serverId"
    $appPath = Join-Path $PSScriptRoot 'app.py'
    if ($serverId -notin $listener.OwningProcess -or !$owner.CommandLine -or !$owner.CommandLine.Contains($appPath)) {
        throw "Port $Port is occupied by another process."
    }
    $runtimeFiles = 'grid_scan.py', 'scan_resources.py', 'merchant_research.py', 'merchant_research_ui.py'
    $stale = Get-Item -LiteralPath $runtimeFiles | Where-Object { $_.LastWriteTime -gt $owner.CreationDate }
    if ($stale -and !$Restart) {
        throw "The active Streamlit worker predates the scanner runtime. Run .\start.ps1 -Restart when idle."
    }
    if ($Restart) {
        if (Get-Process google-maps-scraper -ErrorAction SilentlyContinue) { throw 'Gosom is active. Restart cancelled.' }
        $lockFiles = @(Get-ChildItem -Path 'merchant_grid_*\scheduler.lock' -File -ErrorAction SilentlyContinue)
        $lockFiles += @(Get-ChildItem -Path 'data\sessions\*\*\scheduler.lock' -File -ErrorAction SilentlyContinue)
        foreach ($lockPath in 'data\source_worker.lock', 'enrichment.sqlite3.research.lock', 'data\database\enrichment.sqlite3.research.lock') {
            if (Test-Path -LiteralPath $lockPath) { $lockFiles += Get-Item -LiteralPath $lockPath }
        }
        $heldLocks = @()
        try {
            foreach ($lock in $lockFiles) {
                $handle = [System.IO.File]::Open($lock.FullName, 'Open', 'ReadWrite', 'ReadWrite')
                $heldLocks += $handle
                $handle.Lock(0, 1)
            }
            if (Get-Process google-maps-scraper -ErrorAction SilentlyContinue) { throw 'Gosom is active. Restart cancelled.' }
            $liveOwner = Get-CimInstance Win32_Process -Filter "ProcessId=$serverId"
            if ($liveOwner.CreationDate -ne $owner.CreationDate -or $liveOwner.CommandLine -ne $owner.CommandLine) {
                throw 'Listener ownership changed. Restart cancelled.'
            }
            Stop-Process -Id $serverId -ErrorAction Stop
            Wait-Process -Id $serverId -Timeout 10 -ErrorAction SilentlyContinue
            if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
                throw "Port $Port did not become available."
            }
            $listener = $null
        } finally {
            foreach ($handle in $heldLocks) { $handle.Dispose() }
        }
    }
}
if (!$listener) {
    $python = & py -3.12 -c "import sys; print(sys.executable)"
    if ($LASTEXITCODE -ne 0 -or !$python) { throw "Python 3.12 is required (py -3.12)." }
    & $python -c "import streamlit, streamlit_folium, shapely, pyproj, openpyxl, psutil"
    if ($LASTEXITCODE -ne 0) { throw "Install dependencies with: py -3.12 -m pip install -r requirements.txt" }
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $appPath = Join-Path $PSScriptRoot 'app.py'
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $stderr = Join-Path $logs "streamlit-$Port-$stamp.stderr.log"
    $server = Start-Process -FilePath $python -ArgumentList "-m streamlit run `"$appPath`" --server.address 127.0.0.1 --server.port $Port --server.headless true --browser.gatherUsageStats false" -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logs "streamlit-$Port-$stamp.stdout.log") -RedirectStandardError $stderr -PassThru
    $ready = $false
    for ($attempt = 0; $attempt -lt 30 -and !$server.HasExited; $attempt++) {
        try {
            $ready = (Invoke-WebRequest -UseBasicParsing "$url/_stcore/health" -TimeoutSec 2).Content -eq 'ok'
            if ($ready) { break }
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) { throw "Streamlit failed to start. See $stderr." }
    (Get-NetTCPConnection -LocalPort $Port -State Listen | Select-Object -First 1 -ExpandProperty OwningProcess) | Set-Content -LiteralPath $pidFile -Encoding ascii
}
Write-Output $url
if (!$NoBrowser) { Start-Process $url }
