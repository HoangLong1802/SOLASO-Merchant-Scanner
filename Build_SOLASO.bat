@echo off
if "%~1"=="" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build\build.ps1" -Name SOLASO-Merchant-Scanner-Desktop
    exit /b
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build\build.ps1" %*
exit /b %errorlevel%
