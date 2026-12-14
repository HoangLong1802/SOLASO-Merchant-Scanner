[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$name = 'solaso-searxng'
$raw = docker inspect $name --format '{{json .HostConfig.PortBindings}}'
if ($LASTEXITCODE) { throw 'Run setup_searxng.ps1 when Docker Desktop is ready.' }
$bindings = $raw | ConvertFrom-Json
$port = @($bindings.'8080/tcp')
if (@($bindings.PSObject.Properties).Count -ne 1 -or $port.Count -ne 1 -or
    $port[0].HostIp -ne '127.0.0.1' -or $port[0].HostPort -ne '8080') {
    throw 'Expected SearXNG bound only to 127.0.0.1:8080.'
}
$running = docker inspect $name --format '{{.State.Running}}'
if ($LASTEXITCODE) { throw 'Unable to inspect SearXNG state.' }
if ($running -ne 'true') {
    docker start $name
    if ($LASTEXITCODE) { throw 'Could not start SearXNG.' }
}
for ($attempt = 0; $attempt -lt 2; $attempt++) {
    try {
        $response = Invoke-WebRequest 'http://127.0.0.1:8080/healthz' -UseBasicParsing -TimeoutSec 5
        if ($response.StatusCode -eq 200) { return }
    } catch {
        if ($attempt -eq 1) { throw }
    }
    Start-Sleep -Seconds 3
}
throw 'SearXNG did not become ready.'
