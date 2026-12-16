<#
.SYNOPSIS
    Package B2UE Bridge (Blender + UE5) and ChildActorRefreshTools (UE5 C++) into clean Release ZIP archives.
.EXAMPLE
    .\scripts\package.ps1
    .\scripts\package.ps1 -BlenderOnly
#>
param(
    [switch]$BlenderOnly
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Dist = Join-Path $Root "dist"
$BlenderVersion = "3.1.2"
$UnrealVersion = "3.1.2"
$RefreshToolsVersion = "1.0.0"

New-Item -ItemType Directory -Force -Path $Dist | Out-Null

$BlenderZip = Join-Path $Dist "b2ue_bridge_blender_$BlenderVersion.zip"
$UnrealZip = Join-Path $Dist "B2UEBridge_UE5_Plugin_$UnrealVersion.zip"
$RefreshToolsZip = Join-Path $Dist "ChildActorRefreshTools_UE5_Plugin_$RefreshToolsVersion.zip"

if (Test-Path $BlenderZip) { Remove-Item -LiteralPath $BlenderZip -Force }
if (-not $BlenderOnly -and (Test-Path $UnrealZip)) { Remove-Item -LiteralPath $UnrealZip -Force }
if (-not $BlenderOnly -and (Test-Path $RefreshToolsZip)) { Remove-Item -LiteralPath $RefreshToolsZip -Force }

$Stage = Join-Path ([System.IO.Path]::GetTempPath()) ("b2ue_bridge_pkg_" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $Stage | Out-Null

function Copy-CleanTree {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    $sourcePath = (Resolve-Path -LiteralPath $Source).Path
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null

    Get-ChildItem -LiteralPath $sourcePath -Recurse -Force | Where-Object {
        $_.FullName -notmatch "\\(__pycache__|Binaries|Intermediate|Saved)(\\|$)" -and
        $_.Extension -notin @(".pyc", ".pyo", ".log")
    } | ForEach-Object {
        $relative = $_.FullName.Substring($sourcePath.Length).TrimStart("\", "/")
        $target = Join-Path $Destination $relative
        if ($_.PSIsContainer) {
            New-Item -ItemType Directory -Force -Path $target | Out-Null
        } else {
            $parent = Split-Path -Parent $target
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
            Copy-Item -LiteralPath $_.FullName -Destination $target -Force
        }
    }
}

try {
    $BlenderStage = Join-Path $Stage "b2ue_bridge"
    Copy-CleanTree -Source (Join-Path $Root "blender_addon\b2ue_bridge") -Destination $BlenderStage
    Compress-Archive -Path $BlenderStage -DestinationPath $BlenderZip -CompressionLevel Optimal

    if (-not $BlenderOnly) {
        $UnrealStage = Join-Path $Stage "B2UEBridge"
        Copy-CleanTree -Source (Join-Path $Root "unreal_plugins\B2UEBridge") -Destination $UnrealStage
        Compress-Archive -Path $UnrealStage -DestinationPath $UnrealZip -CompressionLevel Optimal

        $RefreshStage = Join-Path $Stage "ChildActorRefreshTools"
        Copy-CleanTree -Source (Join-Path $Root "unreal_plugins\ChildActorRefreshTools") -Destination $RefreshStage
        Compress-Archive -Path $RefreshStage -DestinationPath $RefreshToolsZip -CompressionLevel Optimal
    }

    Write-Host "Successfully packaged:"
    Write-Host "  $BlenderZip"
    if (-not $BlenderOnly) {
        Write-Host "  $UnrealZip"
        Write-Host "  $RefreshToolsZip"
    }
} finally {
    if (Test-Path $Stage) {
        Remove-Item -LiteralPath $Stage -Recurse -Force
    }
}
