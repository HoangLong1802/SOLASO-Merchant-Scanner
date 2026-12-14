[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$endpoint = 'http://127.0.0.1:8080'
$osType = docker info --format '{{.OSType}}'
if ($LASTEXITCODE -or $osType -ne 'linux') { throw 'Start Docker Desktop in Linux container mode.' }
$name = 'solaso-searxng'
$existing = docker ps -a --filter 'name=^/solaso-searxng$' --format '{{.Names}}'
if ($LASTEXITCODE) { throw 'Unable to inspect Docker containers.' }
if ($existing -ne $name) {
    if (Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue) {
        throw 'Port 8080 is already occupied.'
    }
    $config = Join-Path $PSScriptRoot 'services\searxng'
    New-Item -ItemType Directory -Path $config -Force | Out-Null
    $settings = Join-Path $config 'settings.yml'
    if (!(Test-Path -LiteralPath $settings)) {
        $bytes = New-Object byte[] 48
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
        $secret = [Convert]::ToBase64String($bytes)
        @"
use_default_settings:
  engines:
    keep_only: [duckduckgo]
server:
  secret_key: "$secret"
search:
  formats: [html, json]
"@ | Set-Content -LiteralPath $settings -Encoding Ascii
    }
    docker create --name $name --restart unless-stopped -p 127.0.0.1:8080:8080 --mount "type=bind,source=$config,target=/etc/searxng" --mount "type=volume,source=solaso-searxng-cache,target=/var/cache/searxng" docker.io/searxng/searxng:latest
    if ($LASTEXITCODE) { throw 'Could not create SearXNG.' }
}
& (Join-Path $PSScriptRoot 'start_searxng.ps1')
& (Join-Path $PSScriptRoot 'check_searxng.ps1')
$env:SOLASO_SEARXNG_URL = $endpoint
[Environment]::SetEnvironmentVariable('SOLASO_SEARXNG_URL', $endpoint, 'User')
New-Item -ItemType Directory -Path (Join-Path $PSScriptRoot 'data') -Force | Out-Null
Set-Content -LiteralPath (Join-Path $PSScriptRoot 'data\searxng_endpoint.txt') -Value $endpoint -Encoding Ascii
