[CmdletBinding()]
param([ValidatePattern('^SOLASO-Merchant-Scanner(?:-[A-Za-z0-9.-]+)?$')]
      [string]$Name = 'SOLASO-Merchant-Scanner')

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$dist = Join-Path $root 'dist'
New-Item -ItemType Directory -Path $dist -Force | Out-Null
$target = Join-Path $dist $Name
if (Test-Path -LiteralPath $target) { throw 'Distribution exists. Build a new version with -Name.' }
$stage = Join-Path $dist ('.build-' + [guid]::NewGuid().ToString('N'))
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
if (!(Test-Path -LiteralPath $compiler)) { throw 'The Windows .NET Framework compiler is required on the build machine.' }
$log = Join-Path $dist ((Split-Path $stage -Leaf) + '.log')
Start-Transcript -Path $log | Out-Null
try {
    & py -3.12 (Join-Path $PSScriptRoot 'bundle.py') $root $stage
    if ($LASTEXITCODE) { throw 'Portable Python build failed.' }
    $exe = Join-Path $stage 'SOLASO Merchant Scanner.exe'
    $icon = Join-Path $root 'assets/desktop/solaso.ico'
    & $compiler /nologo /target:winexe /platform:x64 /codepage:65001 /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "/win32icon:$icon" "/out:$exe" (Join-Path $PSScriptRoot 'launcher.cs')
    if ($LASTEXITCODE) { throw 'Launcher compilation failed.' }
    $python = Join-Path $stage 'System/Python/python.exe'
    & $python -B -c 'import app,streamlit,sqlite3; print(streamlit.__version__, sqlite3.sqlite_version)'
    if ($LASTEXITCODE) { throw 'Portable runtime verification failed.' }
    & py -3.12 (Join-Path $PSScriptRoot 'bundle.py') --checksum $stage
    if ($LASTEXITCODE) { throw 'Checksum generation failed.' }
    if (Test-Path -LiteralPath $target) { throw 'Destination appeared during build.' }
    Rename-Item -LiteralPath $stage -NewName $Name
    Write-Output $target
} finally {
    Stop-Transcript | Out-Null
}
