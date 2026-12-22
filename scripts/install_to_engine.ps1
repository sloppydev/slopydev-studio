param(
    [string]$EngineDir,
    [string]$BuiltPluginDir
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot "engine_path.ps1")
$EngineDir = Resolve-UnrealEngine $EngineDir
if (-not $BuiltPluginDir) { $BuiltPluginDir = Join-Path $repoRoot "Build\InfHeartUnreal" }

if (-not (Test-Path (Join-Path $BuiltPluginDir "Binaries\Win64\UnrealEditor-InfHeartUnrealEditor.dll"))) {
    throw "Compiled plugin not found at $BuiltPluginDir. Run .\scripts\build_plugin.ps1 first."
}

$destDir = Join-Path $EngineDir "Engine\Plugins\Marketplace\InfHeartUnreal"
if (Test-Path $destDir) {
    Remove-Item -Recurse -Force $destDir
}
New-Item -ItemType Directory -Force -Path $destDir | Out-Null
Copy-Item -Recurse -Force (Join-Path $BuiltPluginDir "*") $destDir

Write-Host "Installed InfHeartUnreal to UE 5.9 Engine Marketplace Plugins:" -ForegroundColor Green
Write-Host "  $destDir" -ForegroundColor Cyan
Write-Host "Every UE 5.9 project opened with this engine will automatically load InfHeartOS Studio (EnabledByDefault: true)." -ForegroundColor Yellow
