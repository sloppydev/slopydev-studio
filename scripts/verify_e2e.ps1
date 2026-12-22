param(
    [string]$BuiltPluginDir
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path $PSScriptRoot -Parent
if (-not $BuiltPluginDir) { $BuiltPluginDir = Join-Path $repoRoot "Build\InfHeartUnreal" }
$bridgeScript = Join-Path $repoRoot "mcp-bridge\infheart_ue_bridge.py"
Write-Host "=== InfHeartUnreal End-to-End Verification ===" -ForegroundColor Cyan

# 1. Verify compiled DLL + WebUI + Skills
$required = @(
    (Join-Path $BuiltPluginDir "InfHeartUnreal.uplugin"),
    (Join-Path $BuiltPluginDir "Binaries\Win64\UnrealEditor-InfHeartUnrealEditor.dll"),
    (Join-Path $BuiltPluginDir "Content\WebUI\index.html"),
    (Join-Path $BuiltPluginDir "Content\WebUI\app.js"),
    (Join-Path $BuiltPluginDir "Content\WebUI\approvals.js"),
    (Join-Path $BuiltPluginDir "Content\WebUI\styles.css"),
    (Join-Path $BuiltPluginDir "Content\WebUI\feel.css"),
    (Join-Path $BuiltPluginDir "Content\WebUI\feel.js"),
    (Join-Path $BuiltPluginDir "Content\Bridge\slopydev_mcp_relay.py"),
    (Join-Path $BuiltPluginDir "Content\Bridge\slopydev_mcp_repair.py"),
    (Join-Path $BuiltPluginDir "Content\Python\slopydev_characters.py"),
    (Join-Path $BuiltPluginDir "Content\Python\slopydev_character_fit.py"),
    (Join-Path $BuiltPluginDir "Content\Python\slopydev_character_skin.py"),
    $bridgeScript,
    (Join-Path $repoRoot "gemini-extension\gemini-extension.json"),
    (Join-Path $repoRoot "gemini-extension\GEMINI.md")
)
foreach ($f in $required) {
    if (-not (Test-Path $f)) { throw "MISSING REQUIRED ARTIFACT: $f" }
    Write-Host "[OK] $f" -ForegroundColor Green
}

$skillCount = (Get-ChildItem (Join-Path $BuiltPluginDir "Skills") -Recurse -Filter "SKILL.md").Count
Write-Host "[OK] Bundled UE 5.9 Skills: $skillCount" -ForegroundColor Green

# 2. Verify Python bridge initialize + tools/list in offline-resilient mode
Write-Host "Testing infheart_ue_bridge.py stdio MCP protocol..." -ForegroundColor Cyan
$pyCheck = @'
import json, subprocess, sys
p = subprocess.Popen(
    [sys.executable, sys.argv[1]],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
)
def rpc(obj):
    p.stdin.write(json.dumps(obj) + "\n")
    p.stdin.flush()
    return json.loads(p.stdout.readline())

r1 = rpc({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"verify","version":"1"}}})
assert "result" in r1 and r1["result"]["serverInfo"]["name"] == "infheart-unreal-bridge", r1
r2 = rpc({"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}})
names = [t["name"] for t in r2["result"]["tools"]]
assert "infheart_bridge_status" in names and "infheart_bridge_reconnect" in names, names
r3 = rpc({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"infheart_bridge_status","arguments":{}}})
assert "result" in r3 and not r3["result"].get("isError"), r3
p.terminate()
print(f"[OK] MCP Bridge verified! Exposed tools: {len(names)} ({names[:5]})")
'@
$pyCheck | python - $bridgeScript
if ($LASTEXITCODE -ne 0) { throw "Python MCP bridge test failed!" }

# 3. Verify Gemini CLI --acp initialize handshake
Write-Host "Testing Gemini CLI --acp handshake..." -ForegroundColor Cyan
$acpCheck = @'
import json, subprocess, sys
node, js = sys.argv[1:3]
p = subprocess.Popen([node, js, "--acp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
req = {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{"fs":{"readTextFile":False,"writeTextFile":False},"terminal":False},"clientInfo":{"name":"infheart-unreal","version":"1.0.0"}}}
p.stdin.write(json.dumps(req) + "\n"); p.stdin.flush()
resp = json.loads(p.stdout.readline())
p.terminate()
res = resp["result"]
assert res["agentCapabilities"]["mcpCapabilities"]["http"] is True
assert res["agentCapabilities"]["promptCapabilities"]["image"] is True
auth_ids = [a["id"] for a in res["authMethods"]]
assert "oauth-personal" in auth_ids
print(f"[OK] Gemini CLI ACP v{res['agentInfo']['version']} verified! HTTP MCP=True, Vision=True, Google Ultra OAuth={auth_ids[0]}")
'@
$node = (Get-Command node -ErrorAction Stop).Source
$geminiJs = Join-Path (npm root -g) "@google\gemini-cli\bundle\gemini.js"
if (-not (Test-Path $geminiJs)) { throw "Gemini CLI not found. Install it with: npm install -g @google/gemini-cli" }
$acpCheck | python - $node $geminiJs
if ($LASTEXITCODE -ne 0) { throw "Gemini CLI ACP handshake test failed!" }

Write-Host "ALL VERIFICATION CHECKS PASSED!" -ForegroundColor Green
