[CmdletBinding()]
param(
    [string]$PortalPath,
    [string]$PortalRef = "feat/common-platform",
    [string]$PlatformCommonPath,
    [string]$PlatformCommonRef = "feat/common-platform"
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

if (-not $PlatformCommonPath) {
    $PlatformCommonPath = Join-Path (Split-Path -Parent $dictionaryPath) "data-platform-common"
}
if (-not (Test-Path -LiteralPath $PlatformCommonPath)) {
    git clone --branch $PlatformCommonRef https://github.com/Teakayah/data-platform-common.git $PlatformCommonPath
    if ($LASTEXITCODE -ne 0) { throw "Could not clone the shared platform source." }
}
$commonSource = (Resolve-Path -LiteralPath $PlatformCommonPath).Path
if (-not (Test-Path -LiteralPath (Join-Path $commonSource "packages/platform-core/pyproject.toml"))) {
    throw "The shared platform source was not found at $commonSource."
}

$portalSource = (Resolve-Path -LiteralPath $PortalPath).Path
if (-not (Test-Path -LiteralPath (Join-Path $portalSource "Dockerfile"))) {
    throw "Data Portal Dockerfile not found at $portalSource."
}

$previousPortalSource = $env:PORTAL_SOURCE
$previousCommonSource = $env:PLATFORM_COMMON_SOURCE
try {
    $env:PORTAL_SOURCE = $portalSource
    $env:PLATFORM_COMMON_SOURCE = $commonSource
    Write-Host "Data Dictionary source  $dictionaryPath"
    git -C $dictionaryPath log -1 --oneline
    Write-Host "Data Portal source      $portalSource"
    git -C $portalSource log -1 --oneline
    docker compose -f (Join-Path $dictionaryPath "compose.joint-demo.yml") up --build --wait --wait-timeout 600
    if ($LASTEXITCODE -ne 0) { throw "The joint demo failed to start." }
} finally {
    $env:PORTAL_SOURCE = $previousPortalSource
    $env:PLATFORM_COMMON_SOURCE = $previousCommonSource
}
