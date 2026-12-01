[CmdletBinding()]
param(
    [string]$PortalPath,
    [string]$PortalRef
)

$ErrorActionPreference = "Stop"
$dictionaryPath = Split-Path -Parent $PSScriptRoot
if (-not $PortalPath) {
    $PortalPath = Join-Path (Split-Path -Parent $dictionaryPath) "dataportal"
}

if (-not (Test-Path -LiteralPath $PortalPath)) {
    if (-not $PortalRef) {
        throw "Supply -PortalRef with a compatible published Data Portal branch or tag, or point -PortalPath to a compatible checkout."
    }
    git clone --branch $PortalRef https://github.com/Teakayah/dataportal.git $PortalPath
    if ($LASTEXITCODE -ne 0) { throw "Could not clone Data Portal." }
}

$portalSource = (Resolve-Path -LiteralPath $PortalPath).Path
if (-not (Test-Path -LiteralPath (Join-Path $portalSource "Dockerfile"))) {
    throw "Data Portal Dockerfile not found at $portalSource."
}

$previousPortalSource = $env:PORTAL_SOURCE
try {
    $env:PORTAL_SOURCE = $portalSource
    Write-Host "Data Dictionary source  $dictionaryPath"
    git -C $dictionaryPath log -1 --oneline
    Write-Host "Data Portal source      $portalSource"
    git -C $portalSource log -1 --oneline
    docker compose -f (Join-Path $dictionaryPath "compose.joint-demo.yml") up --build --wait --wait-timeout 300
    if ($LASTEXITCODE -ne 0) { throw "The joint demo failed to start." }
} finally {
    $env:PORTAL_SOURCE = $previousPortalSource
}
