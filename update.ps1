[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$git = (Get-Command git.exe -ErrorAction SilentlyContinue).Source
if (!$git) { $git = Join-Path $env:ProgramFiles 'Git\cmd\git.exe' }
if (!(Test-Path -LiteralPath $git)) { throw 'Git for Windows is required.' }
$branch = & $git branch --show-current
if ($LASTEXITCODE -ne 0 -or $branch -ne 'main') { throw 'Updates require the main branch.' }
$changes = & $git status --porcelain
if ($LASTEXITCODE -ne 0 -or $changes) { throw 'Working tree must be clean before updating.' }
$before = & $git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve HEAD.' }
& $git pull --ff-only origin main
if ($LASTEXITCODE -ne 0) { throw 'Fast-forward update failed.' }
$dependencies = & $git diff --name-only $before HEAD -- requirements.txt scripts/build/requirements.lock
if ($LASTEXITCODE -ne 0) { throw 'Cannot compare dependency manifests.' }
if ($dependencies -or !(Test-Path 'google-maps-scraper.exe')) { & .\setup.ps1 }
