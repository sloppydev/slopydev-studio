#include "InfHeartACPHost.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartErrorLogger.h"
#include "InfHeartLog.h"

#include "Misc/InteractiveProcess.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Interfaces/IPluginManager.h"
#include "HAL/PlatformMisc.h"
#include "HAL/PlatformProcess.h"
#include "HAL/FileManager.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonWriter.h"

namespace
{
	FString GetUserHomeDir()
	{
		FString Home = FPlatformMisc::GetEnvironmentVariable(TEXT("USERPROFILE"));
		if (Home.IsEmpty())
		{
			Home = FPlatformMisc::GetEnvironmentVariable(TEXT("HOME"));
		}
		return Home;
	}

	FString FindFileInPath(const FString& ExeName)
	{
		const FString PathEnv = FPlatformMisc::GetEnvironmentVariable(TEXT("PATH"));
		TArray<FString> Dirs;
		PathEnv.ParseIntoArray(Dirs, TEXT(";"), true);
		for (FString Dir : Dirs)
		{
			Dir.TrimStartAndEndInline();
			Dir.TrimQuotesInline();
			if (Dir.IsEmpty()) continue;
			const FString Candidate = FPaths::Combine(Dir, ExeName);
			if (FPaths::FileExists(Candidate))
			{
				return Candidate;
			}
		}
		return FString();
	}

	FString QuoteWindowsArg(const FString& Arg)
	{
		if (!Arg.Contains(TEXT(" ")) && !Arg.Contains(TEXT("\t")) && !Arg.Contains(TEXT("\"")) && !Arg.IsEmpty())
		{
			return Arg;
		}
		FString Out = TEXT("\"");
		Out += Arg.Replace(TEXT("\""), TEXT("\\\""));
		Out += TEXT("\"");
		return Out;
	}

	FString FindPythonExe()
	{
		const FString PathPy = FindFileInPath(TEXT("python.exe"));
		if (!PathPy.IsEmpty() && !PathPy.Contains(TEXT("WindowsApps")))
		{
			return FPaths::ConvertRelativePathToFull(PathPy);
		}
		// UE 5.9 always ships a clean Python 3 binary inside Engine/Binaries/ThirdParty/Python3/Win64/python.exe
		const FString EnginePy = FPaths::ConvertRelativePathToFull(
			FPaths::Combine(FPaths::EngineDir(), TEXT("Binaries"), TEXT("ThirdParty"), TEXT("Python3"), TEXT("Win64"), TEXT("python.exe")));
		if (FPaths::FileExists(EnginePy))
		{
			return EnginePy;
		}
		if (!PathPy.IsEmpty())
		{
			return FPaths::ConvertRelativePathToFull(PathPy);
		}
		return TEXT("python.exe");
	}

	FString FindBridgeScript(const TCHAR* FileName)
	{
		if (TSharedPtr<IPlugin> Plugin = IPluginManager::Get().FindPlugin(TEXT("InfHeartUnreal")))
		{
			const FString Bundled = FPaths::ConvertRelativePathToFull(
				FPaths::Combine(Plugin->GetContentDir(), TEXT("Bridge"), FileName));
			if (FPaths::FileExists(Bundled))
			{
				return Bundled;
			}
		}
		return FString();
	}

	FString NormalizeProviderId(const FString& Raw)
	{
		const FString Low = Raw.TrimStartAndEnd().ToLower();
		if (Low == TEXT("claude") || Low == TEXT("anthropic")) return TEXT("claude");
		if (Low == TEXT("chatgpt") || Low == TEXT("codex") || Low == TEXT("openai")) return TEXT("chatgpt");
		if (Low == TEXT("grok") || Low == TEXT("xai") || Low == TEXT("supergrok")) return TEXT("grok");
		return TEXT("google");
	}
}

FInfHeartACPHost::FInfHeartACPHost() = default;

FInfHeartACPHost::~FInfHeartACPHost()
{
	Disconnect();
}

FInfHeartGeminiDetection FInfHeartACPHost::DetectGeminiCli()
{
	FInfHeartGeminiDetection Info;

	// 1. PRIMARY (Google AI Ultra): Locate Google Antigravity CLI (agy.exe)
	// Google migrated individual Google AI Pro / Google AI Ultra OAuth from legacy gemini-cli to `agy acp`.
	TArray<FString> AgyCandidates;
	const FString LocalAppData = FPlatformMisc::GetEnvironmentVariable(TEXT("LOCALAPPDATA"));
	if (!LocalAppData.IsEmpty())
	{
		AgyCandidates.Add(FPaths::Combine(LocalAppData, TEXT("agy"), TEXT("bin"), TEXT("agy.exe")));
	}
	const FString PathAgy = FindFileInPath(TEXT("agy.exe"));
	if (!PathAgy.IsEmpty())
	{
		AgyCandidates.Add(PathAgy);
	}
	const FString Home = GetUserHomeDir();
	if (!Home.IsEmpty())
	{
		AgyCandidates.Add(FPaths::Combine(Home, TEXT("AppData"), TEXT("Local"), TEXT("agy"), TEXT("bin"), TEXT("agy.exe")));
		AgyCandidates.Add(FPaths::Combine(Home, TEXT(".local"), TEXT("bin"), TEXT("agy.exe")));
	}

	for (const FString& C : AgyCandidates)
	{
		if (FPaths::FileExists(C))
		{
			Info.AgyExePath = FPaths::ConvertRelativePathToFull(C);
			Info.ProviderKind = TEXT("antigravity");
			Info.AuthSelectedType = TEXT("oauth-personal");
			Info.bHasOAuthCreds = true; // Antigravity shares unified local Google OAuth credentials
			Info.bFound = true;
			return Info;
		}
	}

	// 2. FALLBACK (API Key / Vertex AI): Locate node.exe + @google/gemini-cli
	TArray<FString> NodeCandidates;
	const FString PathNode = FindFileInPath(TEXT("node.exe"));
	if (!PathNode.IsEmpty()) NodeCandidates.Add(PathNode);
	NodeCandidates.Add(TEXT("C:/Program Files/nodejs/node.exe"));
	const FString NvmSymlink = FPlatformMisc::GetEnvironmentVariable(TEXT("NVM_SYMLINK"));
	if (!NvmSymlink.IsEmpty()) NodeCandidates.Add(FPaths::Combine(NvmSymlink, TEXT("node.exe")));

	for (const FString& C : NodeCandidates)
	{
		if (FPaths::FileExists(C))
		{
			Info.NodeExePath = FPaths::ConvertRelativePathToFull(C);
			break;
		}
	}

	TArray<FString> PkgDirs;
	const FString AppData = FPlatformMisc::GetEnvironmentVariable(TEXT("APPDATA"));
	if (!AppData.IsEmpty())
	{
		PkgDirs.Add(FPaths::Combine(AppData, TEXT("npm"), TEXT("node_modules"), TEXT("@google"), TEXT("gemini-cli")));
	}
	if (!Home.IsEmpty())
	{
		PkgDirs.Add(FPaths::Combine(Home, TEXT("AppData"), TEXT("Roaming"), TEXT("npm"), TEXT("node_modules"), TEXT("@google"), TEXT("gemini-cli")));
	}
	if (!Info.NodeExePath.IsEmpty())
	{
		const FString NodeDir = FPaths::GetPath(Info.NodeExePath);
		PkgDirs.Add(FPaths::Combine(NodeDir, TEXT("node_modules"), TEXT("@google"), TEXT("gemini-cli")));
	}

	for (const FString& PkgDir : PkgDirs)
	{
		const FString PkgJsonPath = FPaths::Combine(PkgDir, TEXT("package.json"));
		FString PkgText;
		if (FPaths::FileExists(PkgJsonPath) && FFileHelper::LoadFileToString(PkgText, *PkgJsonPath))
		{
			TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(PkgText);
			TSharedPtr<FJsonObject> PkgObj;
			if (FJsonSerializer::Deserialize(Reader, PkgObj) && PkgObj.IsValid())
			{
				PkgObj->TryGetStringField(TEXT("version"), Info.CliVersion);
				FString RelBin = TEXT("bundle/gemini.js");
				if (PkgObj->HasTypedField<EJson::Object>(TEXT("bin")))
				{
					PkgObj->GetObjectField(TEXT("bin"))->TryGetStringField(TEXT("gemini"), RelBin);
				}
				const FString CandidateJs = FPaths::ConvertRelativePathToFull(FPaths::Combine(PkgDir, RelBin));
				if (FPaths::FileExists(CandidateJs))
				{
					Info.GeminiScriptPath = CandidateJs;
					break;
				}
			}
		}
	}

	if (!Home.IsEmpty())
	{
		const FString GeminiDir = FPaths::Combine(Home, TEXT(".gemini"));
		Info.bHasOAuthCreds = FPaths::FileExists(FPaths::Combine(GeminiDir, TEXT("oauth_creds.json")));

		FString SettingsText;
		const FString SettingsPath = FPaths::Combine(GeminiDir, TEXT("settings.json"));
		if (FFileHelper::LoadFileToString(SettingsText, *SettingsPath))
		{
			TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(SettingsText);
			TSharedPtr<FJsonObject> SettingsObj;
			if (FJsonSerializer::Deserialize(Reader, SettingsObj) && SettingsObj.IsValid())
			{
				if (SettingsObj->HasTypedField<EJson::Object>(TEXT("security")))
				{
					TSharedPtr<FJsonObject> SecObj = SettingsObj->GetObjectField(TEXT("security"));
					if (SecObj.IsValid() && SecObj->HasTypedField<EJson::Object>(TEXT("auth")))
					{
						SecObj->GetObjectField(TEXT("auth"))->TryGetStringField(TEXT("selectedType"), Info.AuthSelectedType);
					}
				}
			}
		}
	}

	if (!Info.NodeExePath.IsEmpty() && !Info.GeminiScriptPath.IsEmpty())
	{
		Info.ProviderKind = TEXT("gemini-cli");
		Info.bFound = true;
	}
	else
	{
		Info.Problem = TEXT("Neither Google Antigravity CLI (agy.exe) nor @google/gemini-cli found. Install Antigravity CLI: irm https://antigravity.google/cli/install.ps1 | iex");
	}

	return Info;
}

void FInfHeartACPHost::SetSelectedProvider(const FString& ProviderId)
{
	SelectedProvider = NormalizeProviderId(ProviderId);
}

FString FInfHeartACPHost::DetectAllProvidersJson(const FString& ActiveProvider)
{
	const FString Home = GetUserHomeDir();
	const FInfHeartGeminiDetection GoogleDet = DetectGeminiCli();

	auto MakeEntry = [](const FString& Id, const FString& Name, const FString& SubLabel, bool bInstalled, bool bSignedIn, const FString& CliHint)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetStringField(TEXT("id"), Id);
		Obj->SetStringField(TEXT("name"), Name);
		Obj->SetStringField(TEXT("subLabel"), SubLabel);
		Obj->SetBoolField(TEXT("installed"), bInstalled);
		Obj->SetBoolField(TEXT("signedIn"), bSignedIn);
		Obj->SetStringField(TEXT("cliHint"), CliHint);
		return Obj;
	};

	// 1. Google AI Ultra (Antigravity CLI)
	const bool bGoogleInstalled = GoogleDet.bFound;
	const bool bGoogleSignedIn = GoogleDet.bFound && (GoogleDet.ProviderKind == TEXT("antigravity") || GoogleDet.bHasOAuthCreds);

	// 2. Claude Pro / Max (Claude Code CLI)
	const FString ClaudeLocal = FPaths::Combine(Home, TEXT(".local"), TEXT("bin"), TEXT("claude.exe"));
	const bool bClaudeInstalled = FPaths::FileExists(ClaudeLocal) || !FindFileInPath(TEXT("claude.exe")).IsEmpty() || !FindFileInPath(TEXT("claude.cmd")).IsEmpty();
	const bool bClaudeSignedIn = bClaudeInstalled && (
		FPaths::FileExists(FPaths::Combine(Home, TEXT(".claude"), TEXT(".credentials.json"))) ||
		FPaths::DirectoryExists(FPaths::Combine(Home, TEXT(".claude"))));

	// 3. ChatGPT Plus / Pro (OpenAI Codex CLI + Desktop Runtime)
	const bool bCodexAuth = FPaths::FileExists(FPaths::Combine(Home, TEXT(".codex"), TEXT("auth.json")));
	const bool bCodexPath = !FindFileInPath(TEXT("codex.exe")).IsEmpty() || !FindFileInPath(TEXT("codex.cmd")).IsEmpty();
	const bool bChatGptInstalled = bCodexPath || bCodexAuth || FPaths::DirectoryExists(FPaths::Combine(Home, TEXT(".codex")));
	const bool bChatGptSignedIn = bCodexAuth;

	// 4. Grok / SuperGrok (xAI Grok Build CLI)
	const FString GrokLocal = FPaths::Combine(Home, TEXT(".grok"), TEXT("bin"), TEXT("grok.exe"));
	const bool bGrokInstalled = FPaths::FileExists(GrokLocal) || !FindFileInPath(TEXT("grok.exe")).IsEmpty();
	const bool bGrokSignedIn = bGrokInstalled && (
		FPaths::DirectoryExists(FPaths::Combine(Home, TEXT(".grok"))) ||
		!FPlatformMisc::GetEnvironmentVariable(TEXT("XAI_API_KEY")).IsEmpty());

	TArray<TSharedPtr<FJsonValue>> Arr;
	Arr.Add(MakeShared<FJsonValueObject>(MakeEntry(TEXT("google"), TEXT("Google AI Ultra"), TEXT("Antigravity CLI (agy)"), bGoogleInstalled, bGoogleSignedIn, TEXT("agy login"))));
	Arr.Add(MakeShared<FJsonValueObject>(MakeEntry(TEXT("claude"), TEXT("Claude Pro / Max"), TEXT("Claude Code CLI"), bClaudeInstalled, bClaudeSignedIn, TEXT("claude auth login"))));
	Arr.Add(MakeShared<FJsonValueObject>(MakeEntry(TEXT("chatgpt"), TEXT("ChatGPT Plus / Pro"), TEXT("OpenAI Codex CLI"), bChatGptInstalled, bChatGptSignedIn, TEXT("codex login"))));
	Arr.Add(MakeShared<FJsonValueObject>(MakeEntry(TEXT("grok"), TEXT("Grok / SuperGrok"), TEXT("xAI Grok Build CLI"), bGrokInstalled, bGrokSignedIn, TEXT("grok login"))));

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("activeProvider"), NormalizeProviderId(ActiveProvider));
	Root->SetArrayField(TEXT("providers"), Arr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

bool FInfHeartACPHost::LaunchProviderLoginTerminal(const FString& ProviderId)
{
	const FString Norm = NormalizeProviderId(ProviderId);
	const FString ScriptPath = FPaths::Combine(
		FPaths::ProjectSavedDir(), TEXT("InfHeartUnreal"), FString::Printf(TEXT("slopydev_%s_login.ps1"), *Norm));
	IFileManager::Get().MakeDirectory(*FPaths::GetPath(ScriptPath), true);

	FString WindowTitle = TEXT("SLOPYDEV Subscription Login");
	FString ScriptBody;

	if (Norm == TEXT("google"))
	{
		WindowTitle = TEXT("SLOPYDEV - Google AI Ultra Login");
		const FInfHeartGeminiDetection Det = DetectGeminiCli();
		if (Det.ProviderKind == TEXT("antigravity") && !Det.AgyExePath.IsEmpty())
		{
			ScriptBody = FString::Printf(TEXT(
				"Write-Host '=== SLOPYDEV x Google AI Ultra (Antigravity CLI Login) ===' -ForegroundColor Cyan\r\n"
				"& '%s' login\r\n"
				"Write-Host 'Sign-in complete! Return to SLOPYDEV in Unreal Engine and click Reconnect.' -ForegroundColor Green\r\n"),
				*Det.AgyExePath);
		}
		else
		{
			ScriptBody = TEXT(
				"Write-Host '=== Installing Google Antigravity CLI (agy) for Google AI Ultra ===' -ForegroundColor Cyan\r\n"
				"irm https://antigravity.google/cli/install.ps1 | iex\r\n"
				"$agy = Join-Path $env:LOCALAPPDATA 'agy\\bin\\agy.exe'\r\n"
				"if (Test-Path $agy) { & $agy login }\r\n"
				"Write-Host 'Done! Return to SLOPYDEV in Unreal Engine and click Reconnect.' -ForegroundColor Green\r\n");
		}
	}
	else if (Norm == TEXT("claude"))
	{
		WindowTitle = TEXT("SLOPYDEV - Claude Pro/Max Login");
		ScriptBody = TEXT(
			"Write-Host '=== SLOPYDEV x Claude Pro / Max (Claude Code CLI Login) ===' -ForegroundColor Cyan\r\n"
			"$bin = Join-Path $env:USERPROFILE '.local\\bin\\claude.exe'\r\n"
			"if (-not (Test-Path $bin)) { $cmd = Get-Command claude -ErrorAction SilentlyContinue; $bin = if ($cmd) { $cmd.Source } else { $null } }\r\n"
			"if (-not $bin) { Write-Host 'Installing Claude Code CLI...' -ForegroundColor Yellow; irm https://claude.ai/install.ps1 | iex; $bin = Join-Path $env:USERPROFILE '.local\\bin\\claude.exe' }\r\n"
			"if (Test-Path $bin) { & $bin auth login }\r\n"
			"Write-Host 'Done! Return to SLOPYDEV in Unreal Engine and switch to Claude.' -ForegroundColor Green\r\n");
	}
	else if (Norm == TEXT("chatgpt"))
	{
		WindowTitle = TEXT("SLOPYDEV - ChatGPT Plus/Pro (Codex) Login");
		ScriptBody = TEXT(
			"Write-Host '=== SLOPYDEV x ChatGPT Plus / Pro (OpenAI Codex CLI Login) ===' -ForegroundColor Cyan\r\n"
			"$bin = $null\r\n"
			"$cmd = Get-Command codex -ErrorAction SilentlyContinue; if ($cmd) { $bin = $cmd.Source }\r\n"
			"if (-not $bin) { $pkg = Get-AppxPackage 'OpenAI.Codex' -ErrorAction SilentlyContinue | Select-Object -First 1; if ($pkg) { $c = Join-Path $pkg.InstallLocation 'app\\resources\\codex.exe'; if (Test-Path $c) { $bin = $c } } }\r\n"
			"if (-not $bin) { Write-Host 'Installing OpenAI Codex CLI via npm...' -ForegroundColor Yellow; npm install -g @openai/codex; $cmd = Get-Command codex -ErrorAction SilentlyContinue; if ($cmd) { $bin = $cmd.Source } }\r\n"
			"if ($bin) { & $bin login }\r\n"
			"Write-Host 'Done! Return to SLOPYDEV in Unreal Engine and switch to ChatGPT.' -ForegroundColor Green\r\n");
	}
	else // grok
	{
		WindowTitle = TEXT("SLOPYDEV - Grok / SuperGrok Login");
		ScriptBody = TEXT(
			"Write-Host '=== SLOPYDEV x Grok / SuperGrok (xAI Grok Build Login) ===' -ForegroundColor Cyan\r\n"
			"$bin = Join-Path $env:USERPROFILE '.grok\\bin\\grok.exe'\r\n"
			"if (-not (Test-Path $bin)) { $cmd = Get-Command grok -ErrorAction SilentlyContinue; $bin = if ($cmd) { $cmd.Source } else { $null } }\r\n"
			"if (-not $bin) { Write-Host 'Installing official xAI Grok CLI...' -ForegroundColor Yellow; irm https://x.ai/cli/install.ps1 | iex; $bin = Join-Path $env:USERPROFILE '.grok\\bin\\grok.exe' }\r\n"
			"if (Test-Path $bin) { & $bin login }\r\n"
			"Write-Host 'Done! Return to SLOPYDEV in Unreal Engine and switch to Grok.' -ForegroundColor Green\r\n");
	}

	FFileHelper::SaveStringToFile(ScriptBody, *ScriptPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);

	const FString FullScript = FPaths::ConvertRelativePathToFull(ScriptPath);
	const FString CmdExe = TEXT("C:\\Windows\\System32\\cmd.exe");
	const FString CmdArgs = FString::Printf(
		TEXT("/c start \"%s\" powershell.exe -NoExit -ExecutionPolicy Bypass -File \"%s\""),
		*WindowTitle,
		*FullScript);

	FProcHandle Handle = FPlatformProcess::CreateProc(
		*CmdExe,
		*CmdArgs,
		true,
		true,
		true,
		nullptr,
		0,
		nullptr,
		nullptr);

	return Handle.IsValid();
}

bool FInfHeartACPHost::LaunchInteractiveGoogleLoginTerminal()
{
	return LaunchProviderLoginTerminal(TEXT("google"));
}

FString FInfHeartACPHost::GetMcpServerName() const
{
	// Google's agent prefers an "unreal-mcp" entry from its own settings over the one it is given,
	// so the relay needs a name of its own there.
	const bool bUsesRelay = SelectedProvider == TEXT("google") && !FindBridgeScript(TEXT("slopydev_mcp_relay.py")).IsEmpty();
	return bUsesRelay ? TEXT("slopydev-unreal") : TEXT("unreal-mcp");
}

TArray<TSharedPtr<FJsonValue>> FInfHeartACPHost::MakeMcpServers() const
{
	TArray<TSharedPtr<FJsonValue>> McpServers;
	if (ActiveMcpUrl.IsEmpty())
	{
		return McpServers;
	}
	TSharedRef<FJsonObject> UnrealMcp = MakeShared<FJsonObject>();
	UnrealMcp->SetStringField(TEXT("name"), GetMcpServerName());
	const FString RelayScript = FindBridgeScript(TEXT("slopydev_mcp_relay.py"));
	if (SelectedProvider == TEXT("google") && !RelayScript.IsEmpty())
	{
		TArray<TSharedPtr<FJsonValue>> Args;
		for (const FString& Arg : { FString(TEXT("-u")), RelayScript, FString(TEXT("--url")), ActiveMcpUrl })
		{
			Args.Add(MakeShared<FJsonValueString>(Arg));
		}
		UnrealMcp->SetStringField(TEXT("command"), FindPythonExe());
		UnrealMcp->SetArrayField(TEXT("args"), Args);
		UnrealMcp->SetArrayField(TEXT("env"), TArray<TSharedPtr<FJsonValue>>());
	}
	else
	{
		// The other agents run through slopydev_provider_acp.py, which starts the relay itself.
		UnrealMcp->SetStringField(TEXT("type"), TEXT("http"));
		UnrealMcp->SetStringField(TEXT("url"), ActiveMcpUrl);
		UnrealMcp->SetArrayField(TEXT("headers"), TArray<TSharedPtr<FJsonValue>>());
	}
	McpServers.Add(MakeShared<FJsonValueObject>(UnrealMcp));
	return McpServers;
}

bool FInfHeartACPHost::Connect(const FString& McpServerUrl, const FString& WorkingDir, const FString& ResumeSessionId)
{
	Disconnect();

	ActiveMcpUrl = McpServerUrl;
	ActiveWorkingDir = WorkingDir.IsEmpty() ? FPaths::ConvertRelativePathToFull(FPaths::ProjectDir()) : WorkingDir;
	PendingResumeSessionId = ResumeSessionId;
	PlanTierName.Empty();

	FString ExePath;
	FString Params;
	const FString NormProv = NormalizeProviderId(SelectedProvider);

	if (NormProv == TEXT("google"))
	{
		const FInfHeartGeminiDetection Det = DetectGeminiCli();
		if (!Det.bFound)
		{
			EmitSimpleStatus(TEXT("error"), Det.Problem);
			return false;
		}
		ActiveProviderKind = Det.ProviderKind;
		if (Det.ProviderKind == TEXT("antigravity"))
		{
			ExePath = Det.AgyExePath;
			Params = TEXT("acp");
			EmitSimpleStatus(TEXT("connecting"), TEXT("Connecting to Google AI Ultra (agy acp)..."));
		}
		else
		{
			ExePath = Det.NodeExePath;
			Params = FString::Printf(TEXT("%s --acp"), *QuoteWindowsArg(Det.GeminiScriptPath));
			EmitSimpleStatus(TEXT("connecting"), FString::Printf(TEXT("Connecting to Gemini CLI v%s..."), *Det.CliVersion));
		}
	}
	else
	{
		const FString AdapterScript = FindBridgeScript(TEXT("slopydev_provider_acp.py"));
		if (AdapterScript.IsEmpty())
		{
			EmitSimpleStatus(TEXT("error"), TEXT("SLOPYDEV multi-provider adapter script (Content/Bridge/slopydev_provider_acp.py) is missing."));
			return false;
		}
		ActiveProviderKind = NormProv;
		ExePath = FindPythonExe();
		Params = FString::Printf(TEXT("-u %s --provider %s"), *QuoteWindowsArg(AdapterScript), *NormProv);
		const FString NiceName = (NormProv == TEXT("claude")) ? TEXT("Claude Pro/Max")
			: ((NormProv == TEXT("chatgpt")) ? TEXT("ChatGPT (Codex)") : TEXT("Grok / SuperGrok"));
		EmitSimpleStatus(TEXT("connecting"), FString::Printf(TEXT("Connecting to %s..."), *NiceName));
	}

	FInteractiveProcessSettings Settings;
	Settings.WorkingDirectory = ActiveWorkingDir;
	Settings.bHidden = true;
	Settings.bQueueOutput = true;
	Settings.MaxQueuedOutputBytes = 16 * 1024 * 1024;
	Settings.bEndDescendantsWithOwner = true; // Windows Job Object ensures zero zombie child processes!

	TWeakPtr<FInfHeartACPHost> WeakSelf = AsWeak();
	Settings.OnErrorLine = [WeakSelf](const FString& Line)
	{
		if (TSharedPtr<FInfHeartACPHost> Self = WeakSelf.Pin())
		{
			FScopeLock Lock(&Self->StderrMutex);
			if (Self->RecentStderrLines.Num() > 60)
			{
				Self->RecentStderrLines.RemoveAt(0);
			}
			Self->RecentStderrLines.Add(Line);
		}
	};

	UE_LOG(LogInfHeartUnreal, Display, TEXT("SLOPYDEV spawning ACP agent (%s): %s %s (cwd=%s)"), *ActiveProviderKind, *ExePath, *Params, *ActiveWorkingDir);

	Process = MakeUnique<FInteractiveProcess>(ExePath, Params, Settings);
	if (!Process->Launch())
	{
		Process.Reset();
		EmitSimpleStatus(TEXT("error"), FString::Printf(TEXT("Failed to launch SLOPYDEV provider process: %s"), *ExePath));
		return false;
	}

	TickerHandle = FTSTicker::GetCoreTicker().AddTicker(
		FTickerDelegate::CreateSP(this, &FInfHeartACPHost::Tick),
		0.03f);

	// Send ACP initialize
	TSharedRef<FJsonObject> InitParams = MakeShared<FJsonObject>();
	InitParams->SetNumberField(TEXT("protocolVersion"), 1);

	TSharedRef<FJsonObject> ClientCaps = MakeShared<FJsonObject>();
	TSharedRef<FJsonObject> FsCaps = MakeShared<FJsonObject>();
	FsCaps->SetBoolField(TEXT("readTextFile"), false);
	FsCaps->SetBoolField(TEXT("writeTextFile"), false);
	ClientCaps->SetObjectField(TEXT("fs"), FsCaps);
	ClientCaps->SetBoolField(TEXT("terminal"), false);
	TSharedRef<FJsonObject> ElicitCaps = MakeShared<FJsonObject>();
	ElicitCaps->SetObjectField(TEXT("form"), MakeShared<FJsonObject>());
	ClientCaps->SetObjectField(TEXT("elicitation"), ElicitCaps);
	InitParams->SetObjectField(TEXT("clientCapabilities"), ClientCaps);

	TSharedRef<FJsonObject> ClientInfo = MakeShared<FJsonObject>();
	ClientInfo->SetStringField(TEXT("name"), TEXT("slopydev-unreal"));
	ClientInfo->SetStringField(TEXT("version"), TEXT("2.0.0"));
	InitParams->SetObjectField(TEXT("clientInfo"), ClientInfo);

	SendJsonRpcRequest(TEXT("initialize"), InitParams, TEXT("initialize"));
	return true;
}

void FInfHeartACPHost::Disconnect()
{
	if (TickerHandle.IsValid())
	{
		FTSTicker::GetCoreTicker().RemoveTicker(TickerHandle);
		TickerHandle.Reset();
	}
	if (Process.IsValid())
	{
		Process->Cancel(true);
		Process.Reset();
	}
	bInitialized = false;
	bTurnInFlight = false;
	SessionId.Empty();
	PendingResumeSessionId.Empty();
	PendingRequests.Empty();
	PendingPermissionRpcIds.Empty();
	PendingElicitationRpcIds.Empty();
	StdoutLineBuffer.Empty();
}

void FInfHeartACPHost::Authenticate(const FString& MethodId)
{
	if (!Process.IsValid())
	{
		EmitSimpleStatus(TEXT("error"), TEXT("Gemini CLI ACP process is not running."));
		return;
	}
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("methodId"), MethodId);
	SendJsonRpcRequest(TEXT("authenticate"), Params, TEXT("authenticate:") + MethodId);
}

bool FInfHeartACPHost::IsStarting() const
{
	if (!Process.IsValid() || IsConnected())
	{
		return false;
	}
	for (const TPair<int32, FString>& Request : PendingRequests)
	{
		if (Request.Value == TEXT("initialize") || Request.Value == TEXT("session/new") || Request.Value == TEXT("session/load"))
		{
			return true;
		}
	}
	return false;
}

bool FInfHeartACPHost::SendPrompt(
	const FString& ContextBlock,
	const FString& UserText,
	const TArray<FInfHeartImageAttachment>& Images)
{
	if (IsStarting())
	{
		// Not an error: the cockpit holds the message and sends it when the session opens.
		EmitSimpleStatus(TEXT("connecting"), TEXT("The agent is still starting. Your message goes out when it is ready."));
		return false;
	}
	if (!IsConnected())
	{
		EmitSimpleStatus(TEXT("error"), TEXT("The agent is not running, so your message was not sent. Start a new chat to restart it."));
		return false;
	}
	if (bTurnInFlight)
	{
		EmitSimpleStatus(TEXT("busy"), TEXT("A prompt turn is already in progress. Cancel or wait for it to finish."));
		return false;
	}

	TArray<TSharedPtr<FJsonValue>> ContentBlocks;

	if (!ContextBlock.IsEmpty())
	{
		TSharedRef<FJsonObject> CtxBlock = MakeShared<FJsonObject>();
		CtxBlock->SetStringField(TEXT("type"), TEXT("text"));
		CtxBlock->SetStringField(TEXT("text"), ContextBlock);
		ContentBlocks.Add(MakeShared<FJsonValueObject>(CtxBlock));
	}

	for (const FInfHeartImageAttachment& Img : Images)
	{
		if (Img.Base64Data.IsEmpty()) continue;
		TSharedRef<FJsonObject> ImgBlock = MakeShared<FJsonObject>();
		ImgBlock->SetStringField(TEXT("type"), TEXT("image"));
		ImgBlock->SetStringField(TEXT("mimeType"), Img.MimeType.IsEmpty() ? TEXT("image/png") : Img.MimeType);
		ImgBlock->SetStringField(TEXT("data"), Img.Base64Data);
		ContentBlocks.Add(MakeShared<FJsonValueObject>(ImgBlock));
	}

	TSharedRef<FJsonObject> UserBlock = MakeShared<FJsonObject>();
	UserBlock->SetStringField(TEXT("type"), TEXT("text"));
	UserBlock->SetStringField(TEXT("text"), UserText);
	ContentBlocks.Add(MakeShared<FJsonValueObject>(UserBlock));

	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("sessionId"), SessionId);
	Params->SetArrayField(TEXT("prompt"), ContentBlocks);

	bTurnInFlight = true;
	bHadErrorInTurn = false;
	bTurnCancelled = false;
	CurrentTurnId = FGuid::NewGuid().ToString(EGuidFormats::Digits).Left(10);
	SendJsonRpcRequest(TEXT("session/prompt"), Params, TEXT("session/prompt"));
	return true;
}

void FInfHeartACPHost::CancelTurn()
{
	if (!IsConnected() || !bTurnInFlight)
	{
		return;
	}
	if (bHadErrorInTurn)
	{
		FSlopyDevErrorLogger::LogError(
			TEXT("user_abort"),
			TEXT("User cancelled prompt turn while agent had active error(s)"),
			SelectedProvider,
			CurrentModelId,
			SessionId,
			CurrentTurnId,
			TEXT(""),
			TEXT(""),
			TEXT("agent_loop_or_abort"));
	}
	bTurnCancelled = true;
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("sessionId"), SessionId);
	SendJsonRpcNotification(TEXT("session/cancel"), Params);
}

void FInfHeartACPHost::SetModel(const FString& ModelId)
{
	CurrentModelId = ModelId;
	if (!IsConnected()) return;

	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("sessionId"), SessionId);
	Params->SetStringField(TEXT("modelId"), ModelId);
	SendJsonRpcRequest(TEXT("session/set_model"), Params, TEXT("session/set_model"));
}

FString FInfHeartACPHost::GetAgentMode(const FString& ModeId) const
{
	const bool bWeDecide = SelectedProvider == TEXT("google") && ModeId.Equals(TEXT("auto"), ESearchCase::IgnoreCase);
	return bWeDecide ? FString(TEXT("default")) : ModeId;
}

void FInfHeartACPHost::ShowChosenMode(const TSharedRef<FJsonObject>& Payload) const
{
	if (GetAgentMode(CurrentModeId) == CurrentModeId || !Payload->HasTypedField<EJson::Array>(TEXT("configOptions")))
	{
		return;
	}
	for (const TSharedPtr<FJsonValue>& Value : Payload->GetArrayField(TEXT("configOptions")))
	{
		const TSharedPtr<FJsonObject> Option = Value.IsValid() ? Value->AsObject() : nullptr;
		FString OptionId, ShownMode;
		if (!Option.IsValid() || !Option->TryGetStringField(TEXT("id"), OptionId) || OptionId != TEXT("mode"))
		{
			continue;
		}
		// Replace only the stand-in we asked for. If the agent moved to another mode itself, show that.
		if (Option->TryGetStringField(TEXT("currentValue"), ShownMode) && ShownMode == GetAgentMode(CurrentModeId))
		{
			Option->SetStringField(TEXT("currentValue"), CurrentModeId);
		}
	}
}

void FInfHeartACPHost::SetMode(const FString& ModeId)
{
	CurrentModeId = ModeId;
	if (!IsConnected()) return;

	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("sessionId"), SessionId);
	Params->SetStringField(TEXT("modeId"), GetAgentMode(ModeId));
	SendJsonRpcRequest(TEXT("session/set_mode"), Params, TEXT("session/set_mode"));
}

void FInfHeartACPHost::SetConfigOption(const FString& ConfigId, const FString& Value)
{
	if (ConfigId == TEXT("model")) CurrentModelId = Value;
	else if (ConfigId == TEXT("mode")) CurrentModeId = Value;
	if (!IsConnected()) return;

	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("sessionId"), SessionId);
	Params->SetStringField(TEXT("configId"), ConfigId);
	Params->SetStringField(TEXT("value"), ConfigId == TEXT("mode") ? GetAgentMode(Value) : Value);
	SendJsonRpcRequest(TEXT("session/set_config_option"), Params, TEXT("session/set_config_option"));
}

void FInfHeartACPHost::RespondToElicitation(const FString& RpcRequestId, const FString& Action, const FString& ContentJson)
{
	TSharedPtr<FJsonValue> RawId;
	if (!PendingElicitationRpcIds.RemoveAndCopyValue(RpcRequestId, RawId) || !RawId.IsValid())
	{
		return;
	}

	TSharedRef<FJsonObject> ResultObj = MakeShared<FJsonObject>();
	ResultObj->SetStringField(TEXT("action"), Action.IsEmpty() ? TEXT("cancel") : Action);
	if (Action == TEXT("accept") && !ContentJson.IsEmpty())
	{
		TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(ContentJson);
		TSharedPtr<FJsonObject> ContentObj;
		if (FJsonSerializer::Deserialize(Reader, ContentObj) && ContentObj.IsValid())
		{
			ResultObj->SetObjectField(TEXT("content"), ContentObj);
		}
	}

	TSharedRef<FJsonObject> Reply = MakeShared<FJsonObject>();
	Reply->SetStringField(TEXT("jsonrpc"), TEXT("2.0"));
	Reply->SetField(TEXT("id"), RawId);
	Reply->SetObjectField(TEXT("result"), ResultObj);
	SendRawJsonLine(Reply);
}

void FInfHeartACPHost::RespondToPermission(const FString& RpcRequestId, const FString& OptionId, bool bCancelled)
{
	TSharedPtr<FJsonValue> RawId;
	if (!PendingPermissionRpcIds.RemoveAndCopyValue(RpcRequestId, RawId) || !RawId.IsValid())
	{
		return;
	}

	TSharedRef<FJsonObject> Outcome = MakeShared<FJsonObject>();
	if (bCancelled || OptionId.IsEmpty())
	{
		Outcome->SetStringField(TEXT("outcome"), TEXT("cancelled"));
	}
	else
	{
		Outcome->SetStringField(TEXT("outcome"), TEXT("selected"));
		Outcome->SetStringField(TEXT("optionId"), OptionId);
	}

	TSharedRef<FJsonObject> ResultObj = MakeShared<FJsonObject>();
	ResultObj->SetObjectField(TEXT("outcome"), Outcome);

	TSharedRef<FJsonObject> Reply = MakeShared<FJsonObject>();
	Reply->SetStringField(TEXT("jsonrpc"), TEXT("2.0"));
	Reply->SetField(TEXT("id"), RawId);
	Reply->SetObjectField(TEXT("result"), ResultObj);
	SendRawJsonLine(Reply);
}

bool FInfHeartACPHost::Tick(float DeltaTime)
{
	if (!Process.IsValid())
	{
		return false;
	}

	TArray<uint8> Chunk;
	TOptional<int32> ExitCode = Process->ReadOutput(256 * 1024, Chunk);
	if (Chunk.Num() > 0)
	{
		ProcessStdoutBytes(Chunk);
	}

	if (ExitCode.IsSet())
	{
		FString StderrSummary;
		{
			FScopeLock Lock(&StderrMutex);
			StderrSummary = FString::Join(RecentStderrLines, TEXT("\n"));
		}

		bInitialized = false;
		bTurnInFlight = false;
		SessionId.Empty();
		Process.Reset();

		TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
		Payload->SetNumberField(TEXT("exitCode"), ExitCode.GetValue());
		Payload->SetStringField(TEXT("stderr"), StderrSummary.Right(2000));
		constexpr int32 ClosedByWindows = 0x40010004; // The program was closed from outside, such as at shutdown. Not a crash.
		if (ExitCode.GetValue() != 0 && ExitCode.GetValue() != ClosedByWindows)
		{
			bHadEnvErrorForProvider = true;
			FSlopyDevErrorLogger::LogError(
				TEXT("acp_exit"),
				FString::Printf(TEXT("CLI provider exited (%d): %s"), ExitCode.GetValue(), *StderrSummary.Right(600)),
				SelectedProvider,
				CurrentModelId,
				SessionId,
				CurrentTurnId,
				TEXT(""),
				StderrSummary.Right(1500));
		}
		EmitUiEvent(TEXT("disconnected"), Payload);
		return false;
	}

	return true;
}

void FInfHeartACPHost::ProcessStdoutBytes(const TArray<uint8>& Bytes)
{
	StdoutLineBuffer.Append(Bytes);

	int32 SearchStart = 0;
	while (true)
	{
		int32 NewlineIdx = INDEX_NONE;
		for (int32 i = SearchStart; i < StdoutLineBuffer.Num(); ++i)
		{
			if (StdoutLineBuffer[i] == '\n')
			{
				NewlineIdx = i;
				break;
			}
		}
		if (NewlineIdx == INDEX_NONE)
		{
			break;
		}

		int32 LineLen = NewlineIdx - SearchStart;
		if (LineLen > 0 && StdoutLineBuffer[SearchStart + LineLen - 1] == '\r')
		{
			--LineLen;
		}

		if (LineLen > 0)
		{
			FUTF8ToTCHAR Converter(reinterpret_cast<const ANSICHAR*>(StdoutLineBuffer.GetData() + SearchStart), LineLen);
			FString Line(Converter.Length(), Converter.Get());
			Line.TrimStartAndEndInline();
			if (Line.StartsWith(TEXT("{")))
			{
				HandleJsonRpcLine(Line);
			}
		}

		SearchStart = NewlineIdx + 1;
	}

	if (SearchStart > 0)
	{
		StdoutLineBuffer.RemoveAt(0, SearchStart, EAllowShrinking::No);
	}
}

void FInfHeartACPHost::HandleJsonRpcLine(const FString& Line)
{
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Line);
	TSharedPtr<FJsonObject> Msg;
	if (!FJsonSerializer::Deserialize(Reader, Msg) || !Msg.IsValid())
	{
		return;
	}

	const bool bHasMethod = Msg->HasTypedField<EJson::String>(TEXT("method"));
	const bool bHasId = Msg->HasField(TEXT("id"));

	if (bHasMethod && bHasId)
	{
		// Reverse RPC request from Gemini CLI (e.g. session/request_permission)
		HandleReverseRpcRequest(
			Msg->TryGetField(TEXT("id")),
			Msg->GetStringField(TEXT("method")),
			Msg->HasTypedField<EJson::Object>(TEXT("params")) ? Msg->GetObjectField(TEXT("params")) : MakeShared<FJsonObject>());
	}
	else if (bHasMethod)
	{
		// Notification (e.g. session/update)
		HandleRpcNotification(
			Msg->GetStringField(TEXT("method")),
			Msg->HasTypedField<EJson::Object>(TEXT("params")) ? Msg->GetObjectField(TEXT("params")) : MakeShared<FJsonObject>());
	}
	else if (bHasId)
	{
		// Response to our outgoing request
		double IdNum = 0;
		if (Msg->TryGetNumberField(TEXT("id"), IdNum))
		{
			TSharedPtr<FJsonObject> ResObj = Msg->HasTypedField<EJson::Object>(TEXT("result")) ? Msg->GetObjectField(TEXT("result")) : nullptr;
			TSharedPtr<FJsonObject> ErrObj = Msg->HasTypedField<EJson::Object>(TEXT("error")) ? Msg->GetObjectField(TEXT("error")) : nullptr;
			HandleRpcResponse(static_cast<int32>(IdNum), ResObj, ErrObj);
		}
	}
}

void FInfHeartACPHost::HandleRpcResponse(
	int32 Id,
	const TSharedPtr<FJsonObject>& ResultObj,
	const TSharedPtr<FJsonObject>& ErrorObj)
{
	FString Kind;
	PendingRequests.RemoveAndCopyValue(Id, Kind);

	if (ErrorObj.IsValid())
	{
		FString ErrMsg = TEXT("Unknown ACP error");
		double ErrCode = 0;
		ErrorObj->TryGetStringField(TEXT("message"), ErrMsg);
		ErrorObj->TryGetNumberField(TEXT("code"), ErrCode);

		if (Kind == TEXT("session/prompt"))
		{
			bTurnInFlight = false;
		}

		// If session/load failed (e.g. expired remote session), fall back transparently to session/new!
		if (Kind == TEXT("session/load"))
		{
			PendingResumeSessionId.Empty();
			TSharedRef<FJsonObject> NewParams = MakeShared<FJsonObject>();
			NewParams->SetStringField(TEXT("cwd"), ActiveWorkingDir);
			NewParams->SetArrayField(TEXT("mcpServers"), MakeMcpServers());
			SendJsonRpcRequest(TEXT("session/new"), NewParams, TEXT("session/new"));
			return;
		}

		TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
		Payload->SetStringField(TEXT("requestKind"), Kind);
		Payload->SetNumberField(TEXT("code"), ErrCode);
		Payload->SetStringField(TEXT("message"), ErrMsg);
		bHadErrorInTurn = true;
		bHadEnvErrorForProvider = true;
		FSlopyDevErrorLogger::LogError(
			TEXT("acp_rpc"),
			FString::Printf(TEXT("ACP %s error (%.0f): %s"), *Kind, ErrCode, *ErrMsg),
			SelectedProvider,
			CurrentModelId,
			SessionId,
			CurrentTurnId,
			Kind);
		EmitUiEvent(TEXT("rpc_error"), Payload);
		return;
	}

	if (Kind == TEXT("initialize") && ResultObj.IsValid())
	{
		bInitialized = true;
		if (ResultObj->HasTypedField<EJson::Object>(TEXT("agentInfo")))
		{
			ResultObj->GetObjectField(TEXT("agentInfo"))->TryGetStringField(TEXT("version"), ActiveCliVersion);
		}
		EmitUiEvent(TEXT("initialized"), ResultObj.ToSharedRef());

		// Open new or resumed ACP session wired to UE 5.9's live ModelContextProtocol Streamable HTTP server!
		TSharedRef<FJsonObject> SessionParams = MakeShared<FJsonObject>();
		SessionParams->SetStringField(TEXT("cwd"), ActiveWorkingDir);

		SessionParams->SetArrayField(TEXT("mcpServers"), MakeMcpServers());

		if (!PendingResumeSessionId.IsEmpty())
		{
			SessionParams->SetStringField(TEXT("sessionId"), PendingResumeSessionId);
			SendJsonRpcRequest(TEXT("session/load"), SessionParams, TEXT("session/load"));
		}
		else
		{
			SendJsonRpcRequest(TEXT("session/new"), SessionParams, TEXT("session/new"));
		}
	}
	else if ((Kind == TEXT("session/new") || Kind == TEXT("session/load")) && ResultObj.IsValid())
	{
		if (!ResultObj->TryGetStringField(TEXT("sessionId"), SessionId) && !PendingResumeSessionId.IsEmpty())
		{
			SessionId = PendingResumeSessionId;
		}
		PendingResumeSessionId.Empty();
		if (ResultObj->HasTypedField<EJson::Object>(TEXT("modes")))
		{
			ResultObj->GetObjectField(TEXT("modes"))->TryGetStringField(TEXT("currentModeId"), CurrentModeId);
		}
		if (ResultObj->HasTypedField<EJson::Object>(TEXT("models")))
		{
			ResultObj->GetObjectField(TEXT("models"))->TryGetStringField(TEXT("currentModelId"), CurrentModelId);
		}
		if (ResultObj->HasTypedField<EJson::Object>(TEXT("_meta")))
		{
			TSharedPtr<FJsonObject> MetaObj = ResultObj->GetObjectField(TEXT("_meta"));
			if (MetaObj.IsValid() && MetaObj->HasTypedField<EJson::Object>(TEXT("antigravity")))
			{
				TSharedPtr<FJsonObject> AgyObj = MetaObj->GetObjectField(TEXT("antigravity"));
				if (AgyObj.IsValid() && AgyObj->HasTypedField<EJson::Object>(TEXT("tier")))
				{
					AgyObj->GetObjectField(TEXT("tier"))->TryGetStringField(TEXT("name"), PlanTierName);
				}
			}
		}
		TSharedRef<FJsonObject> ReadyObj = ResultObj.ToSharedRef();
		ReadyObj->SetStringField(TEXT("sessionId"), SessionId);
		ReadyObj->SetBoolField(TEXT("resumed"), Kind == TEXT("session/load"));
		if (bHadEnvErrorForProvider)
		{
			bHadEnvErrorForProvider = false;
			FSlopyDevErrorLogger::LogResolution(
				TEXT("env_recovered"),
				FString::Printf(TEXT("env:%s"), *SelectedProvider),
				TEXT("ACP provider connected and session became ready"),
				SelectedProvider);
		}
		if (GetAgentMode(CurrentModeId) != CurrentModeId)
		{
			SetMode(CurrentModeId); // The agent started in its own Auto. Move it to the mode where it asks us.
		}
		ShowChosenMode(ReadyObj);
		EmitUiEvent(TEXT("session_ready"), ReadyObj);
	}
	else if (Kind == TEXT("session/prompt"))
	{
		bTurnInFlight = false;
		if (bHadErrorInTurn && !bTurnCancelled)
		{
			FSlopyDevErrorLogger::LogResolution(
				TEXT("self_healed_turn"),
				FString::Printf(TEXT("turn:%s"), *CurrentTurnId),
				TEXT("Prompt turn finished cleanly after an earlier in-turn error"),
				SelectedProvider);
		}
		bHadErrorInTurn = false;
		EmitUiEvent(TEXT("turn_complete"), ResultObj.IsValid() ? ResultObj.ToSharedRef() : MakeShared<FJsonObject>());
	}
	else if (Kind.StartsWith(TEXT("authenticate:")))
	{
		TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
		Payload->SetStringField(TEXT("methodId"), Kind.Mid(13));
		Payload->SetBoolField(TEXT("ok"), true);
		EmitUiEvent(TEXT("authenticated"), Payload);
	}
	else if (Kind == TEXT("session/set_model") || Kind == TEXT("session/set_mode") || Kind == TEXT("session/set_config_option"))
	{
		TSharedRef<FJsonObject> Payload = ResultObj.IsValid() ? ResultObj.ToSharedRef() : MakeShared<FJsonObject>();
		Payload->SetStringField(TEXT("kind"), Kind);
		Payload->SetStringField(TEXT("model"), CurrentModelId);
		Payload->SetStringField(TEXT("mode"), CurrentModeId);
		ShowChosenMode(Payload);
		EmitUiEvent(TEXT("config_updated"), Payload);
	}
}

void FInfHeartACPHost::HandleRpcNotification(const FString& Method, const TSharedPtr<FJsonObject>& Params)
{
	if (Method == TEXT("session/update") && Params.IsValid())
	{
		// Automatically log failed tool calls & detect in-session tool self-healing
		const TSharedPtr<FJsonObject>* UpdObjPtr = nullptr;
		const TSharedPtr<FJsonObject> UpdObj = Params->TryGetObjectField(TEXT("update"), UpdObjPtr) && UpdObjPtr
			? *UpdObjPtr
			: Params;
		if (UpdObj.IsValid())
		{
			FString UpdType, StatusStr, TitleStr;
			UpdObj->TryGetStringField(TEXT("sessionUpdate"), UpdType);
			if (UpdType == TEXT("config_option_update"))
			{
				ShowChosenMode(UpdObj.ToSharedRef());
			}
			// Opening an old chat replays its history outside a turn. Those results were logged when they happened.
			if (bTurnInFlight && (UpdType == TEXT("tool_call_update") || UpdType == TEXT("tool_call")))
			{
				UpdObj->TryGetStringField(TEXT("status"), StatusStr);
				UpdObj->TryGetStringField(TEXT("title"), TitleStr);
				FString OutStr;
				if (!UpdObj->TryGetStringField(TEXT("rawOutput"), OutStr))
				{
					const TSharedPtr<FJsonObject>* OutObjPtr = nullptr;
					if (UpdObj->TryGetObjectField(TEXT("rawOutput"), OutObjPtr) && OutObjPtr && OutObjPtr->IsValid())
					{
						OutStr = InfHeartHelpers::SerializeJsonObject(OutObjPtr->ToSharedRef(), false);
					}
				}
				const FString LowOut = OutStr.ToLower();
				const bool bLooksFailed = StatusStr.Equals(TEXT("failed"), ESearchCase::IgnoreCase)
					|| StatusStr.Equals(TEXT("error"), ESearchCase::IgnoreCase)
					|| LowOut.Contains(TEXT("\"ok\":false"))
					|| LowOut.Contains(TEXT("expected object parameter"))
					|| LowOut.Contains(TEXT("unknown tool:"));

				// Stopping a turn makes the agent report its open calls as failed. That is what you asked for, not an error.
				if (bLooksFailed && !bTurnCancelled)
				{
					bHadErrorInTurn = true;
					if (!TitleStr.IsEmpty())
					{
						FailedToolsInSession.Add(TitleStr);
					}
					const FString ErrBody = OutStr.IsEmpty()
						? FString::Printf(TEXT("Tool call failed: %s"), *TitleStr)
						: OutStr.Left(800);
					FSlopyDevErrorLogger::LogError(
						TEXT("mcp_tool"),
						ErrBody,
						SelectedProvider,
						CurrentModelId,
						SessionId,
						CurrentTurnId,
						TitleStr);
				}
				else if (!bLooksFailed && StatusStr.Equals(TEXT("completed"), ESearchCase::IgnoreCase) && !TitleStr.IsEmpty() && FailedToolsInSession.Remove(TitleStr) > 0)
				{
					FSlopyDevErrorLogger::LogResolution(
						TEXT("self_healed_tool"),
						FString::Printf(TEXT("tool:%s"), *TitleStr),
						FString::Printf(TEXT("Subsequent %s call succeeded in same session"), *TitleStr),
						SelectedProvider);
				}
			}
		}

		EmitUiEvent(TEXT("session_update"), Params.ToSharedRef());
	}
}

void FInfHeartACPHost::HandleReverseRpcRequest(
	const TSharedPtr<FJsonValue>& IdVal,
	const FString& Method,
	const TSharedPtr<FJsonObject>& Params)
{
	if (Method == TEXT("session/request_permission") && Params.IsValid())
	{
		FString StrId;
		if (IdVal.IsValid())
		{
			if (IdVal->Type == EJson::Number) StrId = FString::Printf(TEXT("%.0f"), IdVal->AsNumber());
			else StrId = IdVal->AsString();
		}
		if (StrId.IsEmpty()) StrId = FGuid::NewGuid().ToString();

		// Only yolo answers everything here. In Auto the cockpit decides, and asks before what cannot be undone.
		if (CurrentModeId.Equals(TEXT("yolo"), ESearchCase::IgnoreCase))
		{
			FString BestOptionId;
			if (Params->HasTypedField<EJson::Array>(TEXT("options")))
			{
				for (const TSharedPtr<FJsonValue>& OptVal : Params->GetArrayField(TEXT("options")))
				{
					TSharedPtr<FJsonObject> OptObj = OptVal->AsObject();
					if (!OptObj.IsValid()) continue;
					FString KindStr, OptId;
					OptObj->TryGetStringField(TEXT("kind"), KindStr);
					OptObj->TryGetStringField(TEXT("optionId"), OptId);
					if (KindStr == TEXT("allow_always") || KindStr == TEXT("allow_once"))
					{
						BestOptionId = OptId;
						break;
					}
				}
			}
			PendingPermissionRpcIds.Add(StrId, IdVal);
			RespondToPermission(StrId, BestOptionId, BestOptionId.IsEmpty());
			return;
		}

		PendingPermissionRpcIds.Add(StrId, IdVal);

		TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
		Payload->SetStringField(TEXT("requestId"), StrId);
		Payload->SetObjectField(TEXT("params"), Params);
		Payload->SetStringField(TEXT("mode"), CurrentModeId);
		EmitUiEvent(TEXT("permission_request"), Payload);
	}
	else if (Method == TEXT("elicitation/create") && Params.IsValid())
	{
		FString StrId;
		if (IdVal.IsValid())
		{
			if (IdVal->Type == EJson::Number) StrId = FString::Printf(TEXT("%.0f"), IdVal->AsNumber());
			else StrId = IdVal->AsString();
		}
		if (StrId.IsEmpty()) StrId = FGuid::NewGuid().ToString();

		PendingElicitationRpcIds.Add(StrId, IdVal);

		TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
		Payload->SetStringField(TEXT("requestId"), StrId);
		Payload->SetObjectField(TEXT("params"), Params);
		EmitUiEvent(TEXT("elicitation_request"), Payload);
	}
}

int32 FInfHeartACPHost::SendJsonRpcRequest(
	const FString& Method,
	const TSharedRef<FJsonObject>& Params,
	const FString& RequestKind)
{
	const int32 Id = NextRpcId++;
	PendingRequests.Add(Id, RequestKind);

	TSharedRef<FJsonObject> Req = MakeShared<FJsonObject>();
	Req->SetStringField(TEXT("jsonrpc"), TEXT("2.0"));
	Req->SetNumberField(TEXT("id"), Id);
	Req->SetStringField(TEXT("method"), Method);
	Req->SetObjectField(TEXT("params"), Params);
	SendRawJsonLine(Req);
	return Id;
}

void FInfHeartACPHost::SendJsonRpcNotification(const FString& Method, const TSharedRef<FJsonObject>& Params)
{
	TSharedRef<FJsonObject> Notif = MakeShared<FJsonObject>();
	Notif->SetStringField(TEXT("jsonrpc"), TEXT("2.0"));
	Notif->SetStringField(TEXT("method"), Method);
	Notif->SetObjectField(TEXT("params"), Params);
	SendRawJsonLine(Notif);
}

void FInfHeartACPHost::SendRawJsonLine(const TSharedRef<FJsonObject>& Obj)
{
	if (!Process.IsValid())
	{
		return;
	}
	FString Line = InfHeartHelpers::SerializeJsonObject(Obj, false);
	Line.AppendChar(TEXT('\n'));
	FTCHARToUTF8 Utf8(*Line);
	Process->Write(TConstArrayView<uint8>(reinterpret_cast<const uint8*>(Utf8.Get()), Utf8.Length()));
}

void FInfHeartACPHost::EmitUiEvent(const FString& Type, const TSharedRef<FJsonObject>& Payload)
{
	if (!OnUiEvent.IsBound())
	{
		return;
	}
	TSharedRef<FJsonObject> Envelope = MakeShared<FJsonObject>();
	Envelope->SetStringField(TEXT("type"), Type);
	Envelope->SetObjectField(TEXT("payload"), Payload);
	OnUiEvent.Execute(InfHeartHelpers::SerializeJsonObject(Envelope, false));
}

void FInfHeartACPHost::EmitSimpleStatus(const FString& State, const FString& Message)
{
	if (State.Equals(TEXT("error"), ESearchCase::IgnoreCase))
	{
		bHadEnvErrorForProvider = true;
		FSlopyDevErrorLogger::LogError(
			TEXT("acp_status"),
			Message,
			SelectedProvider,
			CurrentModelId,
			SessionId,
			CurrentTurnId);
	}
	TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
	Payload->SetStringField(TEXT("state"), State);
	Payload->SetStringField(TEXT("message"), Message);
	EmitUiEvent(TEXT("status"), Payload);
}
