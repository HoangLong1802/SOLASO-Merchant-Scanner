[CmdletBinding()]
param([string]$Query = 'Vietnam')
$ErrorActionPreference = 'Stop'
$encoded = [Uri]::EscapeDataString($Query)
$result = Invoke-RestMethod "http://127.0.0.1:8080/search?q=$encoded&format=json" -TimeoutSec 12
if (!$result.PSObject.Properties['results']) { throw 'SearXNG JSON search format is unavailable.' }
$engines = @($result.results | ForEach-Object { $_.engines } | Sort-Object -Unique)
$unavailable = @($result.unresponsive_engines | ForEach-Object { $_ -join ': ' })
[pscustomobject]@{ Provider = 'SearXNG'; Results = @($result.results).Count; Engines = $engines; Unavailable = $unavailable }
if (!$engines.Count) { Write-Warning 'No engine returned results for this query.' }
