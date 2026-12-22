param(
    [Parameter(Mandatory = $true)]
    [string]$ProjectFile,
    [string]$BuiltPluginDir
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path $PSScriptRoot -Parent
if (-not $BuiltPluginDir) { $BuiltPluginDir = Join-Path $repoRoot "Build\InfHeartUnreal" }

if (-not (Test-Path $ProjectFile)) {
    throw "Project file not found: $ProjectFile"
}
if (-not (Test-Path (Join-Path $BuiltPluginDir "Binaries\Win64\UnrealEditor-InfHeartUnrealEditor.dll"))) {
    throw "Compiled plugin not found at $BuiltPluginDir. Run .\scripts\build_plugin.ps1 first."
}

$projectDir = Split-Path $ProjectFile -Parent
$destDir = Join-Path $projectDir "Plugins\InfHeartUnreal"
if (Test-Path $destDir) {
    Remove-Item -Recurse -Force $destDir
}
New-Item -ItemType Directory -Force -Path $destDir | Out-Null
Copy-Item -Recurse -Force (Join-Path $BuiltPluginDir "*") $destDir

Write-Host "Installed InfHeartUnreal into project:" -ForegroundColor Green
Write-Host "  $destDir" -ForegroundColor Cyan
