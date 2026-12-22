# Dot-source this file, then call Resolve-UnrealEngine. It finds the Unreal Engine 5.9 folder on any PC.

$script:EngineVersion = "5.9"

function Resolve-UnrealEngine {
    param([string]$EngineDir)

    if ($EngineDir) {
        if (-not (Test-Path "$EngineDir\Engine\Binaries\Win64")) {
            throw "No Unreal Engine found at: $EngineDir"
        }
        return $EngineDir
    }

    $found = @(
        $env:INFHEART_UE_ENGINE_DIR
        (Get-ItemProperty "HKLM:\SOFTWARE\EpicGames\Unreal Engine\$script:EngineVersion" -ErrorAction Ignore).InstalledDirectory
        (Get-ItemProperty "HKCU:\Software\Epic Games\Unreal Engine\Builds" -ErrorAction Ignore).$script:EngineVersion
    ) | Where-Object { $_ -and (Test-Path "$_\Engine\Binaries\Win64") } | Select-Object -First 1

    if (-not $found) {
        throw "Unreal Engine $script:EngineVersion was not found. Pass -EngineDir ""<folder that contains Engine>"" or set INFHEART_UE_ENGINE_DIR."
    }
    return $found
}
