$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'SOLASO Merchant Scanner.exe'
if (!(Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'SOLASO launcher was not found.' }
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'SOLASO Merchant Scanner.lnk'))
$link.TargetPath = $exe
$link.Arguments = ''
$link.WorkingDirectory = $PSScriptRoot
$link.Description = 'SOLASO Merchant Scanner'
$link.IconLocation = "$exe,0"
$link.Save()
