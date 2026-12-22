param(
    [string]$EngineDir,
    [string]$PluginFile,
    [string]$OutputDir
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot "engine_path.ps1")
$EngineDir = Resolve-UnrealEngine $EngineDir
if (-not $PluginFile) { $PluginFile = Join-Path $repoRoot "Plugins\InfHeartUnreal\InfHeartUnreal.uplugin" }
if (-not $OutputDir) { $OutputDir = Join-Path $repoRoot "Build\InfHeartUnreal" }

$RunUAT = Join-Path $EngineDir "Engine\Build\BatchFiles\RunUAT.bat"
if (-not (Test-Path $RunUAT)) {
    throw "RunUAT.bat not found at: $RunUAT"
}
if (-not (Test-Path $PluginFile)) {
    throw "Plugin file not found at: $PluginFile"
}

# UE 5.9 explicitly bans MSVC 14.51 (VS 2026 18.10.x) in Windows_SDK.json.
# Pin UBT to VisualStudio2022 (MSVC 14.44.35223 + Windows SDK 10.0.26100.0) cleanly.
$ubtCfgDir = Join-Path $env:APPDATA "Unreal Engine\UnrealBuildTool"
$ubtCfgPath = Join-Path $ubtCfgDir "BuildConfiguration.xml"
$hadOriginalCfg = Test-Path $ubtCfgPath
$originalCfgContent = if ($hadOriginalCfg) { Get-Content $ubtCfgPath -Raw } else { $null }

$pinnedXml = @"
<?xml version="1.0" encoding="utf-8" ?>
<Configuration xmlns="https://www.unrealengine.com/BuildConfiguration">
  <WindowsPlatform>
    <Compiler>VisualStudio2022</Compiler>
  </WindowsPlatform>
</Configuration>
"@

if (Test-Path $OutputDir) {
    Remove-Item -Recurse -Force $OutputDir
}

try {
    if (-not (Test-Path $ubtCfgDir)) {
        New-Item -ItemType Directory -Force -Path $ubtCfgDir | Out-Null
    }
    Set-Content -Path $ubtCfgPath -Value $pinnedXml -Encoding UTF8
    Write-Host "Pinned UBT compiler to VisualStudio2022 (avoiding UE 5.9 banned VS 2026 14.51)..." -ForegroundColor Cyan

    # Sync canonical UE 5.9 skills from gemini-extension/skills/ -> Plugins/InfHeartUnreal/Skills/ (single source of truth)
    $canonicalSkills = Join-Path $repoRoot "gemini-extension\skills"
    $pluginSkills = Join-Path (Split-Path $PluginFile -Parent) "Skills"
    if (Test-Path $canonicalSkills) {
        if (Test-Path $pluginSkills) { Remove-Item -Recurse -Force $pluginSkills }
        New-Item -ItemType Directory -Force -Path $pluginSkills | Out-Null
        Copy-Item -Recurse -Force (Join-Path $canonicalSkills "*") $pluginSkills
        Write-Host "Synced canonical UE 5.9 skills from gemini-extension\skills -> Plugins\InfHeartUnreal\Skills" -ForegroundColor Cyan
    }

    Write-Host "Running RunUAT BuildPlugin for InfHeartUnreal..." -ForegroundColor Cyan
    & $RunUAT BuildPlugin `
        "-Plugin=$PluginFile" `
        "-Package=$OutputDir" `
        "-TargetPlatforms=Win64" `
        "-Rocket"

    if ($LASTEXITCODE -ne 0) {
        throw "RunUAT BuildPlugin failed with exit code $LASTEXITCODE"
    }

    # Ensure WebUI, Bridge, Python, Skills, and Resources folders are always present in packaged output
    $srcRoot = Split-Path $PluginFile -Parent
    foreach ($sub in @("Content\WebUI", "Content\Bridge", "Content\Python", "Skills", "Resources")) {
        $srcSub = Join-Path $srcRoot $sub
        $dstSub = Join-Path $OutputDir $sub
        if (Test-Path $srcSub) {
            if (-not (Test-Path $dstSub)) {
                New-Item -ItemType Directory -Force -Path $dstSub | Out-Null
            }
            Copy-Item -Recurse -Force (Join-Path $srcSub "*") $dstSub
        }
    }

    # Preserve EnabledByDefault: true (RunUAT BuildPlugin strips it for Marketplace staging)
    $packagedUplugin = Join-Path $OutputDir "InfHeartUnreal.uplugin"
    if (Test-Path $packagedUplugin) {
        $ujson = Get-Content $packagedUplugin -Raw | ConvertFrom-Json
        $ujson | Add-Member -NotePropertyName EnabledByDefault -NotePropertyValue $true -Force
        $ujson | ConvertTo-Json -Depth 10 | Set-Content -Path $packagedUplugin -Encoding UTF8
    }

    $dllPath = Join-Path $OutputDir "Binaries\Win64\UnrealEditor-InfHeartUnrealEditor.dll"
    if (-not (Test-Path $dllPath)) {
        throw "Build finished but expected DLL missing: $dllPath"
    }
    Write-Host "SUCCESS! Compiled InfHeartUnreal plugin at: $OutputDir" -ForegroundColor Green
    Get-Item $dllPath | Format-Table FullName, Length, LastWriteTime
}
finally {
    if ($hadOriginalCfg) {
        Set-Content -Path $ubtCfgPath -Value $originalCfgContent -Encoding UTF8 -NoNewline
    } elseif (Test-Path $ubtCfgPath) {
        Remove-Item -Force $ubtCfgPath
    }
}
