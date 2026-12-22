param(
    [switch]$SwitchToGoogleUltraOAuth,
    [switch]$LaunchGoogleLogin
)

$ErrorActionPreference = "Stop"

Write-Host "=== InfHeartOS x Google Gemini CLI (Google AI Ultra) Setup ===" -ForegroundColor Cyan

# 1. Verify Gemini CLI
$gemCmd = Get-Command gemini -ErrorAction SilentlyContinue
if (-not $gemCmd) {
    throw "gemini CLI not found. Install it via: npm install -g @google/gemini-cli"
}
$ver = (gemini --version)
Write-Host "Detected Gemini CLI: v$ver ($($gemCmd.Source))" -ForegroundColor Green

# 2. Link the infheart-unreal Gemini CLI extension
$extPath = Join-Path (Split-Path $PSScriptRoot -Parent) "gemini-extension"
Write-Host "Linking Gemini CLI extension from $extPath..." -ForegroundColor Cyan
$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$existing = (gemini extensions list 2>&1 | Out-String)
if ($existing -match "infheart-unreal") {
    gemini extensions uninstall infheart-unreal 2>&1 | Out-Null
}
$ErrorActionPreference = $prevPref
gemini extensions link $extPath --consent
if ($LASTEXITCODE -ne 0) {
    Write-Warning "gemini extensions link exited with code $LASTEXITCODE; check 'gemini extensions list'."
} else {
    Write-Host "Linked 'infheart-unreal' extension (GEMINI.md + 10 UE 5.9 Skills + /ue:* commands + auto-discovery MCP bridge)." -ForegroundColor Green
}

# 3. Inspect ~/.gemini/settings.json auth mode (without printing any secrets!)
$settingsPath = Join-Path $env:USERPROFILE ".gemini\settings.json"
$oauthCredsPath = Join-Path $env:USERPROFILE ".gemini\oauth_creds.json"
$currentAuth = "unset"
if (Test-Path $settingsPath) {
    $cfg = Get-Content $settingsPath -Raw | ConvertFrom-Json
    if ($cfg.security -and $cfg.security.auth -and $cfg.security.auth.selectedType) {
        $currentAuth = $cfg.security.auth.selectedType
    }
}
$hasOAuth = Test-Path $oauthCredsPath

Write-Host ""
Write-Host "Current Gemini CLI Auth Mode : $currentAuth" -ForegroundColor Yellow
Write-Host "Google OAuth Token Present   : $hasOAuth" -ForegroundColor Yellow

if ($SwitchToGoogleUltraOAuth) {
    if (Test-Path $settingsPath) {
        $cfg = Get-Content $settingsPath -Raw | ConvertFrom-Json
    } else {
        $cfg = [PSCustomObject]@{}
    }
    if (-not $cfg.security) {
        $cfg | Add-Member -NotePropertyName security -NotePropertyValue ([PSCustomObject]@{})
    }
    if (-not $cfg.security.auth) {
        $cfg.security | Add-Member -NotePropertyName auth -NotePropertyValue ([PSCustomObject]@{})
    }
    $cfg.security.auth.selectedType = "oauth-personal"
    $dir = Split-Path $settingsPath -Parent
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $jsonOut = ($cfg | ConvertTo-Json -Depth 12)
    [System.IO.File]::WriteAllText($settingsPath, $jsonOut, [System.Text.UTF8Encoding]::new($false))
    Write-Host "Updated ~/.gemini/settings.json -> security.auth.selectedType = 'oauth-personal' (Google AI Ultra, UTF-8 without BOM)." -ForegroundColor Green
} elseif ($currentAuth -ne "oauth-personal") {
    Write-Host ""
    Write-Host "TIP: To use your Google AI Ultra subscription in Gemini CLI, re-run with:" -ForegroundColor Cyan
    Write-Host "  .\scripts\setup_gemini_ultra.ps1 -SwitchToGoogleUltraOAuth -LaunchGoogleLogin" -ForegroundColor White
    Write-Host "Or click the yellow 'Switch to Google Ultra' button inside Unreal Engine's InfHeartOS Studio tab!" -ForegroundColor White
}

if ($LaunchGoogleLogin) {
    Write-Host "Launching interactive Gemini CLI for Google Sign-In..." -ForegroundColor Cyan
    gemini
}
