#include "InfHeartCockpitBridge.h"
#include "InfHeartACPHost.h"
#include "InfHeartUnrealEditorModule.h"
#include "InfHeartSpatialToolset.h"
#include "InfHeartCaptureToolset.h"
#include "InfHeartDiagnosticsToolset.h"
#include "InfHeartTripoToolset.h"
#include "InfHeartDirect3DToolset.h"
#include "InfHeartDiagnosticsCapture.h"
#include "InfHeartErrorLogger.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"
#include "Async/Async.h"
#include "Containers/Ticker.h"
#include "Misc/Guid.h"

#include "Editor.h"
#include "Editor/Transactor.h"
#include "Engine/Selection.h"
#include "GameFramework/WorldSettings.h"
#include "Components/MeshComponent.h"
#include "Subsystems/AssetEditorSubsystem.h"
#include "ContentBrowserModule.h"
#include "IContentBrowserSingleton.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "AssetRegistry/IAssetRegistry.h"
#include "Misc/EngineVersion.h"
#if WITH_LIVE_CODING
#include "ILiveCodingModule.h"
#endif
#include "Misc/App.h"
#include "Misc/Paths.h"
#include "Misc/FileHelper.h"
#include "Misc/Base64.h"
#include "Misc/DateTime.h"
#include "HAL/FileManager.h"
#include "ToolsetRegistry/UToolsetRegistry.h"

void UInfHeartCockpitBridge::Initialize(const TSharedRef<FInfHeartACPHost>& InHost)
{
	AcpHost = InHost;

	TWeakPtr<FInfHeartACPHost> WeakHostForD3D = AcpHost;
	UInfHeartDirect3DToolset::SetUiEventSink([WeakHostForD3D](const FString& EventType, const TSharedRef<FJsonObject>& Payload)
	{
		if (TSharedPtr<FInfHeartACPHost> Host = WeakHostForD3D.Pin())
		{
			Host->EmitExternalUiEvent(EventType, Payload);
		}
	});

#if WITH_LIVE_CODING
	if (ILiveCodingModule* LiveCoding = FModuleManager::GetModulePtr<ILiveCodingModule>(LIVE_CODING_MODULE_NAME))
	{
		if (LiveCodingFinishedHandle.IsValid())
		{
			LiveCoding->GetOnCompileFinishedDelegate().Remove(LiveCodingFinishedHandle);
		}
		TWeakObjectPtr<UInfHeartCockpitBridge> WeakSelf(this);
		LiveCodingFinishedHandle = LiveCoding->GetOnCompileFinishedDelegate().AddLambda([WeakSelf](ELiveCodingCompileResult Result)
		{
			UInfHeartCockpitBridge* Self = WeakSelf.Get();
			if (!Self || !Self->AcpHost.IsValid())
			{
				return;
			}
			FString ResultStr = TEXT("Unknown");
			switch (Result)
			{
			case ELiveCodingCompileResult::Success: ResultStr = TEXT("Success"); break;
			case ELiveCodingCompileResult::NoChanges: ResultStr = TEXT("NoChanges"); break;
			case ELiveCodingCompileResult::InProgress: ResultStr = TEXT("InProgress"); break;
			case ELiveCodingCompileResult::CompileStillActive: ResultStr = TEXT("CompileStillActive"); break;
			case ELiveCodingCompileResult::NotStarted: ResultStr = TEXT("NotStarted"); break;
			case ELiveCodingCompileResult::Failure: ResultStr = TEXT("Failure"); break;
			case ELiveCodingCompileResult::Cancelled: ResultStr = TEXT("Cancelled"); break;
			default: break;
			}

			TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
			Payload->SetStringField(TEXT("result"), ResultStr);
			Payload->SetBoolField(TEXT("failed"), Result == ELiveCodingCompileResult::Failure);
			if (Result == ELiveCodingCompileResult::Failure)
			{
				const FString RecentErrs = UInfHeartDiagnosticsToolset::GetRecentLogs(TEXT("Error"), TEXT(""), 15);
				Payload->SetStringField(TEXT("recentErrors"), RecentErrs);
				Self->bHadLiveCodingFailure = true;
				FSlopyDevErrorLogger::LogError(
					TEXT("ue_live_coding"),
					TEXT("Unreal Engine C++ Live Coding compilation failed"),
					Self->AcpHost->GetProviderKind(),
					Self->AcpHost->GetCurrentModel(),
					Self->AcpHost->GetSessionId(),
					TEXT(""),
					TEXT("LiveCoding"),
					RecentErrs.Left(1200),
					TEXT("ue_compile_error"));
			}
			else if ((Result == ELiveCodingCompileResult::Success || Result == ELiveCodingCompileResult::NoChanges) && Self->bHadLiveCodingFailure)
			{
				Self->bHadLiveCodingFailure = false;
				FSlopyDevErrorLogger::LogResolution(
					TEXT("self_healed_compile"),
					FString::Printf(TEXT("session:%s"), *Self->AcpHost->GetSessionId()),
					TEXT("Subsequent C++ Live Coding compile succeeded cleanly"),
					Self->AcpHost->GetProviderKind());
			}
			Self->AcpHost->EmitExternalUiEvent(TEXT("live_coding_result"), Payload);
		});
	}
#endif
}

void UInfHeartCockpitBridge::Shutdown()
{
	UInfHeartDirect3DToolset::ClearUiEventSink();
#if WITH_LIVE_CODING
	if (LiveCodingFinishedHandle.IsValid())
	{
		if (ILiveCodingModule* LiveCoding = FModuleManager::GetModulePtr<ILiveCodingModule>(LIVE_CODING_MODULE_NAME))
		{
			LiveCoding->GetOnCompileFinishedDelegate().Remove(LiveCodingFinishedHandle);
		}
		LiveCodingFinishedHandle.Reset();
	}
#endif

	if (AcpHost.IsValid())
	{
		AcpHost->Disconnect();
		AcpHost.Reset();
	}
}

FString UInfHeartCockpitBridge::GetEnvironmentJson()
{
	const FInfHeartGeminiDetection Det = FInfHeartACPHost::DetectGeminiCli();
	const FString McpUrl = FInfHeartUnrealEditorModule::IsAvailable()
		? FInfHeartUnrealEditorModule::Get().EnsureMcpServerRunning()
		: FString();

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("engineVersion"), FEngineVersion::Current().ToString());
	Root->SetStringField(TEXT("projectName"), FApp::GetProjectName());
	Root->SetStringField(TEXT("projectDir"), FPaths::ConvertRelativePathToFull(FPaths::ProjectDir()));
	Root->SetStringField(TEXT("mcpUrl"), McpUrl);
	Root->SetBoolField(TEXT("mcpRunning"), !McpUrl.IsEmpty());

	const FString ActiveProv = AcpHost.IsValid() ? AcpHost->GetSelectedProvider() : TEXT("google");
	Root->SetStringField(TEXT("activeProvider"), ActiveProv);

	TSharedRef<FJsonObject> Gem = MakeShared<FJsonObject>();
	Gem->SetBoolField(TEXT("found"), ActiveProv == TEXT("google") ? Det.bFound : true);
	Gem->SetStringField(TEXT("provider"), ActiveProv == TEXT("google") ? Det.ProviderKind : ActiveProv);
	const FString Ver = (AcpHost.IsValid() && !AcpHost->GetCliVersion().IsEmpty()) ? AcpHost->GetCliVersion() : (ActiveProv == TEXT("google") ? Det.CliVersion : FString());
	Gem->SetStringField(TEXT("version"), Ver);
	Gem->SetStringField(TEXT("authSelectedType"), Det.AuthSelectedType);
	Gem->SetBoolField(TEXT("hasOAuthCreds"), Det.bHasOAuthCreds);
	Gem->SetStringField(TEXT("planTier"), AcpHost.IsValid() ? AcpHost->GetPlanTierName() : FString());
	Gem->SetStringField(TEXT("problem"), ActiveProv == TEXT("google") ? Det.Problem : FString());
	Gem->SetBoolField(TEXT("connected"), AcpHost.IsValid() && AcpHost->IsConnected());
	Gem->SetStringField(TEXT("sessionId"), AcpHost.IsValid() ? AcpHost->GetSessionId() : FString());
	Gem->SetStringField(TEXT("model"), AcpHost.IsValid() ? AcpHost->GetCurrentModel() : TEXT("gemini-4-neon-high"));
	Gem->SetStringField(TEXT("mode"), AcpHost.IsValid() ? AcpHost->GetCurrentMode() : TEXT("auto"));
	Root->SetObjectField(TEXT("gemini"), Gem);

	return InfHeartHelpers::SerializeJsonObject(Root);
}

bool UInfHeartCockpitBridge::ConnectGemini()
{
	if (!AcpHost.IsValid())
	{
		return false;
	}
	const FString McpUrl = FInfHeartUnrealEditorModule::IsAvailable()
		? FInfHeartUnrealEditorModule::Get().EnsureMcpServerRunning()
		: FString();
	return AcpHost->Connect(McpUrl, FPaths::ConvertRelativePathToFull(FPaths::ProjectDir()));
}

bool UInfHeartCockpitBridge::RestartGemini()
{
	if (!AcpHost.IsValid()) return false;
	AcpHost->Disconnect();
	return ConnectGemini();
}

bool UInfHeartCockpitBridge::ResumeSession(const FString& SessionId)
{
	if (!AcpHost.IsValid()) return false;
	const FString McpUrl = FInfHeartUnrealEditorModule::IsAvailable()
		? FInfHeartUnrealEditorModule::Get().EnsureMcpServerRunning()
		: FString();
	return AcpHost->Connect(McpUrl, FPaths::ConvertRelativePathToFull(FPaths::ProjectDir()), SessionId);
}

bool UInfHeartCockpitBridge::SwitchToGoogleUltra()
{
	if (!AcpHost.IsValid()) return false;
	const FInfHeartGeminiDetection Det = FInfHeartACPHost::DetectGeminiCli();
	if (!Det.bHasOAuthCreds)
	{
		// Open interactive browser OAuth login first so Google AI Ultra session tokens are stored
		return FInfHeartACPHost::LaunchInteractiveGoogleLoginTerminal();
	}
	AcpHost->Authenticate(TEXT("oauth-personal"));
	return true;
}

bool UInfHeartCockpitBridge::LaunchGoogleLoginTerminal()
{
	return FInfHeartACPHost::LaunchInteractiveGoogleLoginTerminal();
}

bool UInfHeartCockpitBridge::SetProvider(const FString& ProviderId)
{
	if (!AcpHost.IsValid()) return false;
	AcpHost->SetSelectedProvider(ProviderId);
	AcpHost->Disconnect();
	return ConnectGemini();
}

FString UInfHeartCockpitBridge::GetProvidersJson()
{
	const FString ActiveProv = AcpHost.IsValid() ? AcpHost->GetSelectedProvider() : TEXT("google");
	return FInfHeartACPHost::DetectAllProvidersJson(ActiveProv);
}

bool UInfHeartCockpitBridge::LaunchProviderLogin(const FString& ProviderId)
{
	return FInfHeartACPHost::LaunchProviderLoginTerminal(ProviderId);
}

FString UInfHeartCockpitBridge::BuildContextBlock(
	const FString& RoleSystemPrompt,
	bool bIncludeSnapshot,
	bool bIncludeLogs,
	const TArray<FString>& DroppedAssets)
{
	FString Ctx = TEXT("<slopydev-unreal-context>\n");
	Ctx += TEXT("Host: SLOPYDEV Studio for Unreal Engine 5.9 (Native C++ Plugin + UE 5.9 ModelContextProtocol).\n");
	const FString ServerName = AcpHost.IsValid() ? AcpHost->GetMcpServerName() : TEXT("unreal-mcp");
	Ctx += FString::Printf(TEXT("Connected MCP Server: %s. Use this one for every Unreal call, also if you see others that reach Unreal.\n"), *ServerName);
	Ctx += TEXT("It offers (42+ Epic UE 5.9 Toolsets + 8 SLOPYDEV C++ Toolsets including InfHeartTripoToolset and InfHeartDirect3DToolset). IMPORTANT: Always pass \"arguments\": {} (JSON object) to call_tool even for zero-argument tools.\n");
	Ctx += TEXT("Core Discipline: Inspect before editing; use BlueprintDslToolset for Blueprints, InfHeartBatchEditToolset for single-undo multi-actor edits, InfHeartSpatialToolset.AuditLevelCollisionsAndPlayability + VerifySceneContract for full collision/PlayerStart/grounding/NavMesh/playability QA, InfHeartCaptureToolset.CaptureActorMultiAngle for non-destructive 4-angle visual verification, InfHeartTripoToolset for Tripo Cloud 3D, and InfHeartDirect3DToolset for free local ComfyUI Direct3D-V3 1.1 3D generation + auto PBR/GeometryScript/LODs.\n");

	if (const FString ProviderRule = UInfHeartDirect3DToolset::GetProviderRuleText(); !ProviderRule.IsEmpty())
	{
		Ctx += TEXT("\n[") + ProviderRule + TEXT("]\n");
	}

	if (!RoleSystemPrompt.IsEmpty())
	{
		Ctx += TEXT("\n[ACTIVE SPECIALIST ROLE]\n") + RoleSystemPrompt + TEXT("\n");
	}

	if (bIncludeSnapshot)
	{
		const FString Snap = UInfHeartSpatialToolset::GetSceneSnapshot();
		Ctx += TEXT("\n[LIVE UE 5.9 SCENE SNAPSHOT]\n") + Snap.Left(3000) + TEXT("\n");
	}

	if (bIncludeLogs)
	{
		const FString Logs = UInfHeartDiagnosticsToolset::GetRecentLogs(TEXT("Warning"), TEXT(""), 20);
		Ctx += TEXT("\n[RECENT OUTPUT LOG WARNINGS/ERRORS]\n") + Logs.Left(2500) + TEXT("\n");
	}

	if (DroppedAssets.Num() > 0)
	{
		Ctx += TEXT("\n[REFERENCED ASSETS / ACTORS]\n");
		for (const FString& A : DroppedAssets)
		{
			Ctx += TEXT("- ") + A + TEXT("\n");
		}
	}

	const FString Mem = UInfHeartDiagnosticsToolset::ReadProjectMemory();
	if (Mem.Len() > 60)
	{
		Ctx += TEXT("\n[PROJECT MEMORY]\n") + Mem.Left(2500) + TEXT("\n");
	}

	Ctx += TEXT("</slopydev-unreal-context>");
	return Ctx;
}

bool UInfHeartCockpitBridge::SendPromptJson(const FString& PromptPayloadJson)
{
	if (!AcpHost.IsValid())
	{
		return false;
	}

	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(PromptPayloadJson);
	TSharedPtr<FJsonObject> Obj;
	if (!FJsonSerializer::Deserialize(Reader, Obj) || !Obj.IsValid())
	{
		return false;
	}

	FString PromptText, RolePrompt;
	bool bAttachViewport = false;
	bool bAttachSelected4Angle = false;
	bool bIncludeSnapshot = true;
	bool bIncludeLogs = false;

	Obj->TryGetStringField(TEXT("text"), PromptText);
	Obj->TryGetStringField(TEXT("rolePrompt"), RolePrompt);
	Obj->TryGetBoolField(TEXT("attachViewport"), bAttachViewport);
	Obj->TryGetBoolField(TEXT("attachSelected4Angle"), bAttachSelected4Angle);
	Obj->TryGetBoolField(TEXT("includeSnapshot"), bIncludeSnapshot);
	Obj->TryGetBoolField(TEXT("includeLogs"), bIncludeLogs);

	TArray<FString> DroppedAssets;
	if (Obj->HasTypedField<EJson::Array>(TEXT("assets")))
	{
		for (const TSharedPtr<FJsonValue>& V : Obj->GetArrayField(TEXT("assets")))
		{
			DroppedAssets.Add(V->AsString());
		}
	}

	TArray<FInfHeartImageAttachment> Images;
	if (bAttachViewport)
	{
		FToolsetImage Shot = UInfHeartCaptureToolset::CaptureActiveViewportClean(960, 540, TEXT("cockpit_viewport"));
		if (!Shot.Data.IsEmpty())
		{
			FInfHeartImageAttachment Att;
			Att.MimeType = Shot.MimeType.IsEmpty() ? TEXT("image/png") : Shot.MimeType;
			Att.Base64Data = Shot.Data;
			Att.Label = TEXT("Active Viewport");
			Images.Add(MoveTemp(Att));
		}
	}

	if (bAttachSelected4Angle && GEditor && GEditor->GetSelectedActors())
	{
		for (FSelectionIterator It(*GEditor->GetSelectedActors()); It; ++It)
		{
			if (AActor* Sel = Cast<AActor>(*It))
			{
				TArray<FToolsetImage> Rig = UInfHeartCaptureToolset::CaptureActorMultiAngle(Sel->GetActorLabel(), 512, 384, 2.5f);
				for (const FToolsetImage& Img : Rig)
				{
					if (!Img.Data.IsEmpty())
					{
						FInfHeartImageAttachment Att;
						Att.MimeType = Img.MimeType.IsEmpty() ? TEXT("image/png") : Img.MimeType;
						Att.Base64Data = Img.Data;
						Att.Label = Img.Label.Get(TEXT("angle"));
						Images.Add(MoveTemp(Att));
					}
				}
				break; // First selected actor's 4-angle turnaround
			}
		}
	}

	// User-pasted / dragged reference images (Ctrl+V screenshots, concept art, UI mockups)
	if (Obj->HasTypedField<EJson::Array>(TEXT("referenceImages")))
	{
		const TArray<TSharedPtr<FJsonValue>>& RefArr = Obj->GetArrayField(TEXT("referenceImages"));
		const int32 MaxRefs = FMath::Min(6, RefArr.Num());
		for (int32 i = 0; i < MaxRefs; ++i)
		{
			TSharedPtr<FJsonObject> RefObj = RefArr[i]->AsObject();
			if (!RefObj.IsValid()) continue;
			FString Mime, Data, Label;
			RefObj->TryGetStringField(TEXT("mimeType"), Mime);
			RefObj->TryGetStringField(TEXT("data"), Data);
			RefObj->TryGetStringField(TEXT("label"), Label);
			if (Data.IsEmpty()) continue;

			// Support full data URLs or raw base64
			if (Data.StartsWith(TEXT("data:")))
			{
				int32 CommaIdx = INDEX_NONE;
				if (Data.FindChar(TEXT(','), CommaIdx))
				{
					const FString Header = Data.Left(CommaIdx);
					int32 SemiIdx = INDEX_NONE;
					if (Mime.IsEmpty() && Header.FindChar(TEXT(';'), SemiIdx) && SemiIdx > 5)
					{
						Mime = Header.Mid(5, SemiIdx - 5);
					}
					Data = Data.Mid(CommaIdx + 1);
				}
			}

			if (Data.Len() > 11 * 1024 * 1024) continue; // Guard against >8MB raw images
			if (Mime.IsEmpty() || !Mime.StartsWith(TEXT("image/"))) Mime = TEXT("image/png");

			FInfHeartImageAttachment Att;
			Att.MimeType = Mime;
			Att.Base64Data = Data;
			Att.Label = Label.IsEmpty() ? FString::Printf(TEXT("Reference #%d"), i + 1) : Label;
			Images.Add(MoveTemp(Att));
		}
	}

	const FString CtxBlock = BuildContextBlock(RolePrompt, bIncludeSnapshot, bIncludeLogs, DroppedAssets);
	return AcpHost->SendPrompt(CtxBlock, PromptText, Images);
}

void UInfHeartCockpitBridge::CancelTurn()
{
	if (AcpHost.IsValid()) AcpHost->CancelTurn();
}

void UInfHeartCockpitBridge::SetModel(const FString& ModelId)
{
	if (AcpHost.IsValid()) AcpHost->SetModel(ModelId);
}

void UInfHeartCockpitBridge::SetMode(const FString& ModeId)
{
	if (AcpHost.IsValid()) AcpHost->SetMode(ModeId);
}

void UInfHeartCockpitBridge::SetConfigOption(const FString& ConfigId, const FString& Value)
{
	if (AcpHost.IsValid()) AcpHost->SetConfigOption(ConfigId, Value);
}

void UInfHeartCockpitBridge::RespondPermission(const FString& RequestId, const FString& OptionId, bool bCancelled)
{
	if (AcpHost.IsValid()) AcpHost->RespondToPermission(RequestId, OptionId, bCancelled);
}

void UInfHeartCockpitBridge::RespondElicitation(const FString& RequestId, const FString& Action, const FString& ContentJson)
{
	if (AcpHost.IsValid()) AcpHost->RespondToElicitation(RequestId, Action, ContentJson);
}

FString UInfHeartCockpitBridge::GetSceneSnapshotJson()
{
	return UInfHeartSpatialToolset::GetSceneSnapshot();
}

FString UInfHeartCockpitBridge::GetDiagnosticsJson()
{
	return UInfHeartDiagnosticsToolset::GetEditorDiagnostics();
}

FString UInfHeartCockpitBridge::GetRecentLogsJson(const FString& MinVerbosity)
{
	return UInfHeartDiagnosticsToolset::GetRecentLogs(MinVerbosity, TEXT(""), 60);
}

void UInfHeartCockpitBridge::ClearDiagnostics()
{
	FInfHeartDiagnosticsCapture::Get().Clear();
}

FString UInfHeartCockpitBridge::GetToolsetsSummaryJson()
{
	if (!UToolsetRegistry::IsAvailable())
	{
		return TEXT("{\"toolsets\":[]}");
	}

	const FString RawSchemas = UToolsetRegistry::GetAllToolsetJsonSchemas();
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(RawSchemas);
	TSharedPtr<FJsonValue> Parsed;
	if (!FJsonSerializer::Deserialize(Reader, Parsed) || !Parsed.IsValid())
	{
		return TEXT("{\"toolsets\":[]}");
	}

	TArray<TSharedPtr<FJsonValue>> SummaryArr;
	if (Parsed->Type == EJson::Object)
	{
		for (const TPair<FString, TSharedPtr<FJsonValue>>& Pair : Parsed->AsObject()->Values)
		{
			TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
			Entry->SetStringField(TEXT("name"), Pair.Key);
			int32 ToolCount = 0;
			if (Pair.Value.IsValid() && Pair.Value->Type == EJson::Object &&
				Pair.Value->AsObject()->HasTypedField<EJson::Array>(TEXT("tools")))
			{
				ToolCount = Pair.Value->AsObject()->GetArrayField(TEXT("tools")).Num();
			}
			Entry->SetNumberField(TEXT("toolCount"), ToolCount);
			Entry->SetBoolField(TEXT("isInfHeart"), Pair.Key.Contains(TEXT("InfHeart"), ESearchCase::IgnoreCase));
			SummaryArr.Add(MakeShared<FJsonValueObject>(Entry));
		}
	}
	else if (Parsed->Type == EJson::Array)
	{
		for (const TSharedPtr<FJsonValue>& Val : Parsed->AsArray())
		{
			TSharedPtr<FJsonObject> Obj = Val->AsObject();
			if (!Obj.IsValid()) continue;
			FString Name;
			Obj->TryGetStringField(TEXT("name"), Name);
			int32 ToolCount = Obj->HasTypedField<EJson::Array>(TEXT("tools"))
				? Obj->GetArrayField(TEXT("tools")).Num()
				: 0;
			TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
			Entry->SetStringField(TEXT("name"), Name);
			Entry->SetNumberField(TEXT("toolCount"), ToolCount);
			Entry->SetBoolField(TEXT("isInfHeart"), Name.Contains(TEXT("InfHeart"), ESearchCase::IgnoreCase));
			SummaryArr.Add(MakeShared<FJsonValueObject>(Entry));
		}
	}

	TSharedRef<FJsonObject> Out = MakeShared<FJsonObject>();
	Out->SetNumberField(TEXT("count"), SummaryArr.Num());
	Out->SetArrayField(TEXT("toolsets"), SummaryArr);
	return InfHeartHelpers::SerializeJsonObject(Out);
}

FString UInfHeartCockpitBridge::GetMemoryJson()
{
	return UInfHeartDiagnosticsToolset::ReadProjectMemory();
}

FString UInfHeartCockpitBridge::SaveMemoryEntry(const FString& Key, const FString& Value, const FString& Scope, const FString& Category)
{
	return UInfHeartDiagnosticsToolset::SaveProjectMemory(Key, Value, Scope, Category);
}

FString UInfHeartCockpitBridge::DeleteMemoryEntry(const FString& Key, const FString& Scope)
{
	return UInfHeartDiagnosticsToolset::DeleteProjectMemory(Key, Scope);
}

FString UInfHeartCockpitBridge::CaptureViewportDataUrl()
{
	FToolsetImage Shot = UInfHeartCaptureToolset::CaptureActiveViewportClean(640, 360, TEXT("preview"));
	if (Shot.Data.IsEmpty())
	{
		return FString();
	}
	const FString Mime = Shot.MimeType.IsEmpty() ? TEXT("image/png") : Shot.MimeType;
	return FString::Printf(TEXT("data:%s;base64,%s"), *Mime, *Shot.Data);
}

namespace
{
	FString GetSessionsDir()
	{
		const FString Dir = FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("InfHeartUnreal"), TEXT("Sessions"));
		IFileManager::Get().MakeDirectory(*Dir, true);
		return Dir;
	}

	FString SanitizeSessionFileId(const FString& SessionId)
	{
		FString Safe;
		Safe.Reserve(SessionId.Len());
		for (TCHAR C : SessionId)
		{
			if (FChar::IsAlnum(C) || C == TEXT('-') || C == TEXT('_'))
			{
				Safe.AppendChar(C);
			}
		}
		return Safe.Left(64);
	}
}

FString UInfHeartCockpitBridge::ReadLocalImageDataUrl(const FString& FilePath)
{
	FString CleanPath = FilePath;
	CleanPath.TrimStartAndEndInline();
	if (CleanPath.StartsWith(TEXT("/")) && CleanPath.Len() > 2 && CleanPath[2] == TEXT(':'))
	{
		// Strip leading slash on "/X:/..." paths reported by ACP tools
		CleanPath.RightChopInline(1);
	}
	if (!FPaths::FileExists(CleanPath))
	{
		// Try resolving relative to ProjectDir
		const FString Rel = FPaths::Combine(FPaths::ProjectDir(), CleanPath);
		if (FPaths::FileExists(Rel))
		{
			CleanPath = Rel;
		}
		else
		{
			return FString();
		}
	}

	const FString FullPath = FPaths::ConvertRelativePathToFull(CleanPath);
	const FString ProjectFull = FPaths::ConvertRelativePathToFull(FPaths::ProjectDir());
	// Security boundary: only preview image files inside the active UE project directory
	if (!FullPath.StartsWith(ProjectFull, ESearchCase::IgnoreCase))
	{
		return FString();
	}

	const FString Ext = FPaths::GetExtension(FullPath).ToLower();
	FString Mime;
	if (Ext == TEXT("png")) Mime = TEXT("image/png");
	else if (Ext == TEXT("jpg") || Ext == TEXT("jpeg")) Mime = TEXT("image/jpeg");
	else if (Ext == TEXT("webp")) Mime = TEXT("image/webp");
	else return FString();

	const int64 FileSize = IFileManager::Get().FileSize(*FullPath);
	if (FileSize <= 0 || FileSize > 8 * 1024 * 1024)
	{
		return FString();
	}

	TArray<uint8> Bytes;
	if (!FFileHelper::LoadFileToArray(Bytes, *FullPath) || Bytes.IsEmpty())
	{
		return FString();
	}

	return FString::Printf(TEXT("data:%s;base64,%s"), *Mime, *FBase64::Encode(Bytes));
}

FString UInfHeartCockpitBridge::FocusActorOrAsset(const FString& TargetPathOrLabel)
{
	FString Clean = TargetPathOrLabel;
	Clean.TrimStartAndEndInline();
	if (Clean.StartsWith(TEXT("Actor:")))
	{
		Clean.RightChopInline(6);
		int32 ParenIdx = INDEX_NONE;
		if (Clean.FindChar(TEXT('('), ParenIdx))
		{
			Clean = Clean.Left(ParenIdx);
		}
		Clean.TrimStartAndEndInline();
	}

	TSharedRef<FJsonObject> Out = MakeShared<FJsonObject>();
	if (Clean.StartsWith(TEXT("/Game/")) || Clean.StartsWith(TEXT("/Engine/")) || Clean.StartsWith(TEXT("/Script/")))
	{
		UObject* Asset = StaticLoadObject(UObject::StaticClass(), nullptr, *Clean);
		if (!Asset && !Clean.Contains(TEXT(".")))
		{
			// Try appending ".AssetName" standard UE object path suffix
			const FString Leaf = FPaths::GetCleanFilename(Clean);
			Asset = StaticLoadObject(UObject::StaticClass(), nullptr, *(Clean + TEXT(".") + Leaf));
		}
		if (Asset && GEditor)
		{
			if (UAssetEditorSubsystem* AssetEd = GEditor->GetEditorSubsystem<UAssetEditorSubsystem>())
			{
				AssetEd->OpenEditorForAsset(Asset);
			}
			FContentBrowserModule& CB = FModuleManager::LoadModuleChecked<FContentBrowserModule>(TEXT("ContentBrowser"));
			TArray<UObject*> ToSync{ Asset };
			CB.Get().SyncBrowserToAssets(ToSync);

			Out->SetBoolField(TEXT("ok"), true);
			Out->SetStringField(TEXT("kind"), TEXT("asset"));
			Out->SetStringField(TEXT("target"), Asset->GetPathName());
			return InfHeartHelpers::SerializeJsonObject(Out);
		}
	}

	// Otherwise try locating & framing an actor in the live Editor World
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (World && InfHeartHelpers::FindActorByLabelOrPath(World, Clean))
	{
		UInfHeartSpatialToolset::NavigateToActor(Clean, 2.4f, -22.0f, 145.0f, true);
		Out->SetBoolField(TEXT("ok"), true);
		Out->SetStringField(TEXT("kind"), TEXT("actor"));
		Out->SetStringField(TEXT("target"), Clean);
		return InfHeartHelpers::SerializeJsonObject(Out);
	}

	Out->SetBoolField(TEXT("ok"), false);
	Out->SetStringField(TEXT("error"), FString::Printf(TEXT("Could not locate actor or asset '%s'."), *Clean));
	return InfHeartHelpers::SerializeJsonObject(Out);
}

int32 UInfHeartCockpitBridge::GetUndoQueueDepth()
{
	if (GEditor && GEditor->Trans)
	{
		return GEditor->Trans->GetQueueLength() - GEditor->Trans->GetUndoCount();
	}
	return 0;
}

int32 UInfHeartCockpitBridge::UndoEditorTransactions(int32 Steps)
{
	if (!GEditor || !GEditor->Trans)
	{
		return 0;
	}
	const int32 Clamped = FMath::Clamp(Steps, 1, 20);
	int32 Undone = 0;
	for (int32 i = 0; i < Clamped; ++i)
	{
		if (GEditor->UndoTransaction())
		{
			++Undone;
		}
		else
		{
			break;
		}
	}
	if (Undone > 0)
	{
		GEditor->RedrawLevelEditingViewports(true);
	}
	return Undone;
}

FString UInfHeartCockpitBridge::ListSessionsJson()
{
	const FString Dir = GetSessionsDir();
	TArray<FString> Files;
	IFileManager::Get().FindFiles(Files, *FPaths::Combine(Dir, TEXT("*.json")), true, false);

	struct FSessionMeta
	{
		FString Id;
		FString Title;
		FString UpdatedAt;
		int32 MessageCount = 0;
		FDateTime ModTime;
	};

	TArray<FSessionMeta> Metas;
	for (const FString& File : Files)
	{
		const FString Full = FPaths::Combine(Dir, File);
		FString Raw;
		if (!FFileHelper::LoadFileToString(Raw, *Full)) continue;
		TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Raw);
		TSharedPtr<FJsonObject> Obj;
		if (!FJsonSerializer::Deserialize(Reader, Obj) || !Obj.IsValid()) continue;

		FSessionMeta M;
		Obj->TryGetStringField(TEXT("sessionId"), M.Id);
		Obj->TryGetStringField(TEXT("title"), M.Title);
		Obj->TryGetStringField(TEXT("updatedAt"), M.UpdatedAt);
		double Cnt = 0;
		if (Obj->TryGetNumberField(TEXT("messageCount"), Cnt)) M.MessageCount = static_cast<int32>(Cnt);
		M.ModTime = IFileManager::Get().GetTimeStamp(*Full);
		if (!M.Id.IsEmpty()) Metas.Add(MoveTemp(M));
	}

	Metas.Sort([](const FSessionMeta& A, const FSessionMeta& B) { return A.ModTime > B.ModTime; });

	TArray<TSharedPtr<FJsonValue>> Arr;
	for (int32 i = 0; i < FMath::Min(30, Metas.Num()); ++i)
	{
		TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
		Entry->SetStringField(TEXT("sessionId"), Metas[i].Id);
		Entry->SetStringField(TEXT("title"), Metas[i].Title);
		Entry->SetStringField(TEXT("updatedAt"), Metas[i].UpdatedAt);
		Entry->SetNumberField(TEXT("messageCount"), Metas[i].MessageCount);
		Arr.Add(MakeShared<FJsonValueObject>(Entry));
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetArrayField(TEXT("sessions"), Arr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

bool UInfHeartCockpitBridge::SaveSessionJson(const FString& SessionId, const FString& Title, const FString& TranscriptJson)
{
	const FString SafeId = SanitizeSessionFileId(SessionId);
	if (SafeId.IsEmpty()) return false;

	TSharedRef<FJsonObject> Doc = MakeShared<FJsonObject>();
	Doc->SetStringField(TEXT("sessionId"), SessionId);
	Doc->SetStringField(TEXT("title"), Title.Left(120));
	Doc->SetStringField(TEXT("updatedAt"), FDateTime::Now().ToIso8601());
	Doc->SetStringField(TEXT("transcriptJson"), TranscriptJson);

	int32 MsgCount = 0;
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(TranscriptJson);
	TSharedPtr<FJsonValue> Parsed;
	if (FJsonSerializer::Deserialize(Reader, Parsed) && Parsed.IsValid() && Parsed->Type == EJson::Array)
	{
		MsgCount = Parsed->AsArray().Num();
	}
	Doc->SetNumberField(TEXT("messageCount"), MsgCount);

	const FString FullPath = FPaths::Combine(GetSessionsDir(), SafeId + TEXT(".json"));
	return FFileHelper::SaveStringToFile(
		InfHeartHelpers::SerializeJsonObject(Doc, false),
		*FullPath,
		FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
}

FString UInfHeartCockpitBridge::LoadSessionJson(const FString& SessionId)
{
	const FString SafeId = SanitizeSessionFileId(SessionId);
	if (SafeId.IsEmpty()) return TEXT("{}");
	const FString FullPath = FPaths::Combine(GetSessionsDir(), SafeId + TEXT(".json"));
	FString Raw;
	if (FFileHelper::LoadFileToString(Raw, *FullPath))
	{
		return Raw;
	}
	return TEXT("{}");
}

bool UInfHeartCockpitBridge::DeleteSession(const FString& SessionId)
{
	const FString SafeId = SanitizeSessionFileId(SessionId);
	if (SafeId.IsEmpty()) return false;
	const FString FullPath = FPaths::Combine(GetSessionsDir(), SafeId + TEXT(".json"));
	return FPaths::FileExists(FullPath) && IFileManager::Get().Delete(*FullPath, false, true, true);
}

FString UInfHeartCockpitBridge::SearchContextMentionsJson(const FString& Query)
{
	const FString Q = Query.TrimStartAndEnd();
	TArray<TSharedPtr<FJsonValue>> Results;

	// 1. Live Level Actors
	if (UWorld* World = InfHeartHelpers::GetEditorWorld())
	{
		TSet<const AActor*> SelectedSet;
		if (GEditor && GEditor->GetSelectedActors())
		{
			for (FSelectionIterator It(*GEditor->GetSelectedActors()); It; ++It)
			{
				if (const AActor* Sel = Cast<AActor>(*It)) SelectedSet.Add(Sel);
			}
		}

		struct FActorHit { FString Label; FString ClassName; FString Folder; bool bSelected; bool bPrefix; };
		TArray<FActorHit> Hits;
		for (TActorIterator<AActor> It(World); It; ++It)
		{
			AActor* A = *It;
			if (!IsValid(A) || A->IsA<AWorldSettings>()) continue;
			const FString Label = A->GetActorLabel();
			const FString Cls = A->GetClass()->GetName();
			if (Label.IsEmpty()) continue;
			if (!Q.IsEmpty() && !Label.Contains(Q, ESearchCase::IgnoreCase) && !Cls.Contains(Q, ESearchCase::IgnoreCase))
			{
				continue;
			}
			FActorHit H;
			H.Label = Label;
			H.ClassName = Cls;
			H.Folder = A->GetFolderPath().ToString();
			H.bSelected = SelectedSet.Contains(A);
			H.bPrefix = !Q.IsEmpty() && Label.StartsWith(Q, ESearchCase::IgnoreCase);
			Hits.Add(MoveTemp(H));
		}

		Hits.Sort([](const FActorHit& A, const FActorHit& B)
		{
			if (A.bSelected != B.bSelected) return A.bSelected;
			if (A.bPrefix != B.bPrefix) return A.bPrefix;
			return A.Label < B.Label;
		});

		const int32 MaxActors = FMath::Min(14, Hits.Num());
		for (int32 i = 0; i < MaxActors; ++i)
		{
			TSharedRef<FJsonObject> Item = MakeShared<FJsonObject>();
			Item->SetStringField(TEXT("kind"), TEXT("actor"));
			Item->SetStringField(TEXT("label"), Hits[i].Label);
			Item->SetStringField(TEXT("className"), Hits[i].ClassName);
			Item->SetStringField(TEXT("folder"), Hits[i].Folder);
			Item->SetBoolField(TEXT("selected"), Hits[i].bSelected);
			Item->SetStringField(TEXT("token"), FString::Printf(TEXT("Actor:%s"), *Hits[i].Label));
			Results.Add(MakeShared<FJsonValueObject>(Item));
		}
	}

	// 2. Project /Game Assets from AssetRegistry
	if (FAssetRegistryModule* AssetRegMod = FModuleManager::LoadModulePtr<FAssetRegistryModule>(TEXT("AssetRegistry")))
	{
		TArray<FAssetData> Assets;
		AssetRegMod->Get().GetAssetsByPath(FName(TEXT("/Game")), Assets, true);

		struct FAssetHit { FString Name; FString ClassName; FString PackageName; bool bPrefix; };
		TArray<FAssetHit> AssetHits;
		AssetHits.Reserve(64);
		for (const FAssetData& AD : Assets)
		{
			const FString Name = AD.AssetName.ToString();
			const FString Pkg = AD.PackageName.ToString();
			const FString Cls = AD.AssetClassPath.GetAssetName().ToString();
			if (!Q.IsEmpty() && !Name.Contains(Q, ESearchCase::IgnoreCase) && !Pkg.Contains(Q, ESearchCase::IgnoreCase) && !Cls.Contains(Q, ESearchCase::IgnoreCase))
			{
				continue;
			}
			FAssetHit H;
			H.Name = Name;
			H.ClassName = Cls;
			H.PackageName = Pkg;
			H.bPrefix = !Q.IsEmpty() && Name.StartsWith(Q, ESearchCase::IgnoreCase);
			AssetHits.Add(MoveTemp(H));
			if (AssetHits.Num() >= 120) break;
		}

		AssetHits.Sort([](const FAssetHit& A, const FAssetHit& B)
		{
			if (A.bPrefix != B.bPrefix) return A.bPrefix;
			return A.Name < B.Name;
		});

		const int32 MaxAssets = FMath::Min(14, AssetHits.Num());
		for (int32 i = 0; i < MaxAssets; ++i)
		{
			TSharedRef<FJsonObject> Item = MakeShared<FJsonObject>();
			Item->SetStringField(TEXT("kind"), TEXT("asset"));
			Item->SetStringField(TEXT("label"), AssetHits[i].Name);
			Item->SetStringField(TEXT("className"), AssetHits[i].ClassName);
			Item->SetStringField(TEXT("path"), AssetHits[i].PackageName);
			Item->SetStringField(TEXT("token"), AssetHits[i].PackageName);
			Results.Add(MakeShared<FJsonValueObject>(Item));
		}
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("query"), Q);
	Root->SetArrayField(TEXT("items"), Results);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartCockpitBridge::GetSceneOutlinerJson(const FString& Filter)
{
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		Root->SetStringField(TEXT("mapName"), TEXT("None"));
		Root->SetNumberField(TEXT("actorCount"), 0);
		Root->SetNumberField(TEXT("selectedCount"), 0);
		Root->SetArrayField(TEXT("actors"), TArray<TSharedPtr<FJsonValue>>());
		return InfHeartHelpers::SerializeJsonObject(Root);
	}

	const FString Q = Filter.TrimStartAndEnd();
	TSet<const AActor*> SelectedSet;
	if (GEditor && GEditor->GetSelectedActors())
	{
		for (FSelectionIterator It(*GEditor->GetSelectedActors()); It; ++It)
		{
			if (const AActor* Sel = Cast<AActor>(*It)) SelectedSet.Add(Sel);
		}
	}

	struct FOutlinerRow
	{
		FString Label;
		FString ClassName;
		FString Folder;
		FVector Location;
		bool bSelected = false;
		bool bHasMesh = false;
	};

	TArray<FOutlinerRow> Rows;
	int32 TotalActors = 0;
	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* A = *It;
		if (!IsValid(A) || A->IsA<AWorldSettings>()) continue;
		++TotalActors;
		const FString Label = A->GetActorLabel();
		const FString Cls = A->GetClass()->GetName();
		const FString Folder = A->GetFolderPath().ToString();
		if (!Q.IsEmpty() &&
			!Label.Contains(Q, ESearchCase::IgnoreCase) &&
			!Cls.Contains(Q, ESearchCase::IgnoreCase) &&
			!Folder.Contains(Q, ESearchCase::IgnoreCase))
		{
			continue;
		}
		FOutlinerRow R;
		R.Label = Label;
		R.ClassName = Cls;
		R.Folder = Folder.IsEmpty() ? TEXT("Root") : Folder;
		R.Location = A->GetActorLocation();
		R.bSelected = SelectedSet.Contains(A);
		R.bHasMesh = (A->FindComponentByClass<UMeshComponent>() != nullptr);
		Rows.Add(MoveTemp(R));
	}

	Rows.Sort([](const FOutlinerRow& A, const FOutlinerRow& B)
	{
		if (A.bSelected != B.bSelected) return A.bSelected;
		if (A.Folder != B.Folder) return A.Folder < B.Folder;
		return A.Label < B.Label;
	});

	TArray<TSharedPtr<FJsonValue>> Arr;
	const int32 Limit = FMath::Min(250, Rows.Num());
	for (int32 i = 0; i < Limit; ++i)
	{
		TSharedRef<FJsonObject> Item = MakeShared<FJsonObject>();
		Item->SetStringField(TEXT("label"), Rows[i].Label);
		Item->SetStringField(TEXT("className"), Rows[i].ClassName);
		Item->SetStringField(TEXT("folder"), Rows[i].Folder);
		Item->SetBoolField(TEXT("selected"), Rows[i].bSelected);
		Item->SetBoolField(TEXT("hasMesh"), Rows[i].bHasMesh);
		Item->SetObjectField(TEXT("location"), InfHeartHelpers::VectorToJson(Rows[i].Location));
		Arr.Add(MakeShared<FJsonValueObject>(Item));
	}

	Root->SetStringField(TEXT("mapName"), World->GetMapName());
	Root->SetNumberField(TEXT("actorCount"), TotalActors);
	Root->SetNumberField(TEXT("matchedCount"), Rows.Num());
	Root->SetNumberField(TEXT("selectedCount"), SelectedSet.Num());
	Root->SetArrayField(TEXT("actors"), Arr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartCockpitBridge::CaptureActorFourAngleJson(const FString& ActorLabel)
{
	TArray<FToolsetImage> Rig = UInfHeartCaptureToolset::CaptureActorMultiAngle(ActorLabel, 512, 384, 2.5f);
	TArray<TSharedPtr<FJsonValue>> Arr;
	for (const FToolsetImage& Img : Rig)
	{
		if (Img.Data.IsEmpty()) continue;
		const FString Mime = Img.MimeType.IsEmpty() ? TEXT("image/png") : Img.MimeType;
		TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
		Entry->SetStringField(TEXT("label"), Img.Label.Get(TEXT("Angle")));
		Entry->SetStringField(TEXT("dataUrl"), FString::Printf(TEXT("data:%s;base64,%s"), *Mime, *Img.Data));
		Arr.Add(MakeShared<FJsonValueObject>(Entry));
	}
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("actor"), ActorLabel);
	Root->SetArrayField(TEXT("images"), Arr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartCockpitBridge::GetLiveCodingStatusJson()
{
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
#if WITH_LIVE_CODING
	if (ILiveCodingModule* LiveCoding = FModuleManager::GetModulePtr<ILiveCodingModule>(LIVE_CODING_MODULE_NAME))
	{
		Root->SetBoolField(TEXT("supported"), true);
		Root->SetBoolField(TEXT("enabled"), LiveCoding->IsEnabledForSession());
		Root->SetBoolField(TEXT("canEnable"), LiveCoding->CanEnableForSession());
		Root->SetBoolField(TEXT("started"), LiveCoding->HasStarted());
		Root->SetBoolField(TEXT("compiling"), LiveCoding->IsCompiling());
		Root->SetBoolField(TEXT("ready"), LiveCoding->IsReadyForReload());
		return InfHeartHelpers::SerializeJsonObject(Root);
	}
#endif
	Root->SetBoolField(TEXT("supported"), false);
	Root->SetBoolField(TEXT("enabled"), false);
	Root->SetBoolField(TEXT("compiling"), false);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartCockpitBridge::TriggerLiveCodingCompile()
{
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
#if WITH_LIVE_CODING
	if (ILiveCodingModule* LiveCoding = FModuleManager::GetModulePtr<ILiveCodingModule>(LIVE_CODING_MODULE_NAME))
	{
		if (!LiveCoding->IsEnabledForSession() && LiveCoding->CanEnableForSession())
		{
			LiveCoding->EnableForSession(true);
		}
		if (!LiveCoding->IsEnabledForSession())
		{
			Root->SetBoolField(TEXT("ok"), false);
			Root->SetStringField(TEXT("state"), TEXT("Disabled"));
			Root->SetStringField(TEXT("error"), LiveCoding->GetEnableErrorText().ToString());
			return InfHeartHelpers::SerializeJsonObject(Root);
		}
		if (LiveCoding->IsCompiling())
		{
			Root->SetBoolField(TEXT("ok"), true);
			Root->SetStringField(TEXT("state"), TEXT("CompileStillActive"));
			return InfHeartHelpers::SerializeJsonObject(Root);
		}
		ELiveCodingCompileResult Res = ELiveCodingCompileResult::InProgress;
		const bool bStarted = LiveCoding->Compile(ELiveCodingCompileFlags::None, &Res);
		Root->SetBoolField(TEXT("ok"), bStarted || Res == ELiveCodingCompileResult::InProgress);
		Root->SetStringField(TEXT("state"), bStarted ? TEXT("Started") : TEXT("NotStarted"));
		return InfHeartHelpers::SerializeJsonObject(Root);
	}
#endif
	Root->SetBoolField(TEXT("ok"), false);
	Root->SetStringField(TEXT("state"), TEXT("Unsupported"));
	Root->SetStringField(TEXT("error"), TEXT("Live Coding module is not loaded in this Unreal Editor session."));
	return InfHeartHelpers::SerializeJsonObject(Root);
}

void UInfHeartCockpitBridge::ShowLiveCodingConsole()
{
#if WITH_LIVE_CODING
	if (ILiveCodingModule* LiveCoding = FModuleManager::GetModulePtr<ILiveCodingModule>(LIVE_CODING_MODULE_NAME))
	{
		LiveCoding->ShowConsole();
	}
#endif
}

FString UInfHeartCockpitBridge::GetTripoStatusJson()
{
	return UInfHeartTripoToolset::TripoGetAuthStatus();
}

FString UInfHeartCockpitBridge::SaveTripoApiKey(const FString& ApiKey, const FString& Region)
{
	return UInfHeartTripoToolset::SaveTripoApiKeySecure(ApiKey, Region);
}

FString UInfHeartCockpitBridge::ClearTripoApiKey()
{
	return UInfHeartTripoToolset::ClearTripoApiKeySecure();
}

FString UInfHeartCockpitBridge::SwitchTripoProfile(const FString& ProfileName)
{
	return UInfHeartTripoToolset::SwitchTripoCliProfile(ProfileName);
}

bool UInfHeartCockpitBridge::LaunchTripoLoginTerminal()
{
	return UInfHeartTripoToolset::LaunchTripoLoginTerminal();
}

FString UInfHeartCockpitBridge::StartTripoGenerateJson(const FString& RequestJson)
{
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(RequestJson);
	TSharedPtr<FJsonObject> ReqObj;
	if (!FJsonSerializer::Deserialize(Reader, ReqObj) || !ReqObj.IsValid())
	{
		return TEXT("{\"ok\":false,\"error\":\"Invalid Tripo generation request JSON.\"}");
	}

	FString Mode = TEXT("text");
	ReqObj->TryGetStringField(TEXT("mode"), Mode);
	Mode = Mode.ToLower();

	FString Prompt, NegativePrompt, ImagePath, ImageDataUrl, TaskId, AssetName;
	FString ModelVersion = TEXT("P2-20260801");
	FString Style, TextureQuality = TEXT("standard"), GeometryQuality = TEXT("standard");
	FString Format = TEXT("glb");
	FString DestinationFolder = TEXT("/Game/GeneratedAssets/Tripo");
	FString LodPercents = TEXT("1.0,0.5,0.25,0.1");
	bool bPbr = true, bQuad = false, bAutoWirePbr = true, bRunCleanup = true, bUniformRemesh = false, bGenCollision = true;
	int32 FaceLimit = 0, TargetPolycount = 0;

	ReqObj->TryGetStringField(TEXT("prompt"), Prompt);
	ReqObj->TryGetStringField(TEXT("negativePrompt"), NegativePrompt);
	ReqObj->TryGetStringField(TEXT("imagePath"), ImagePath);
	ReqObj->TryGetStringField(TEXT("imageDataUrl"), ImageDataUrl);
	ReqObj->TryGetStringField(TEXT("taskId"), TaskId);
	ReqObj->TryGetStringField(TEXT("assetName"), AssetName);
	ReqObj->TryGetStringField(TEXT("modelVersion"), ModelVersion);
	ReqObj->TryGetStringField(TEXT("style"), Style);
	ReqObj->TryGetStringField(TEXT("textureQuality"), TextureQuality);
	ReqObj->TryGetStringField(TEXT("geometryQuality"), GeometryQuality);
	ReqObj->TryGetStringField(TEXT("format"), Format);
	ReqObj->TryGetStringField(TEXT("destinationFolder"), DestinationFolder);
	ReqObj->TryGetStringField(TEXT("lodPercents"), LodPercents);
	ReqObj->TryGetBoolField(TEXT("pbr"), bPbr);
	ReqObj->TryGetBoolField(TEXT("quad"), bQuad);
	ReqObj->TryGetBoolField(TEXT("autoWirePbr"), bAutoWirePbr);
	ReqObj->TryGetBoolField(TEXT("runCleanup"), bRunCleanup);
	ReqObj->TryGetBoolField(TEXT("uniformRemesh"), bUniformRemesh);
	ReqObj->TryGetBoolField(TEXT("generateCollision"), bGenCollision);
	ReqObj->TryGetNumberField(TEXT("faceLimit"), FaceLimit);
	ReqObj->TryGetNumberField(TEXT("targetPolycount"), TargetPolycount);

	const FString TempOutDir = FPaths::ConvertRelativePathToFull(
		FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("SlopyDev"), TEXT("Tripo")));
	IFileManager::Get().MakeDirectory(*TempOutDir, true);

	// If the user uploaded/pasted an image via browser FileReader data URL, materialize it to disk safely
	if (Mode == TEXT("image") && ImagePath.IsEmpty() && !ImageDataUrl.IsEmpty())
	{
		int32 CommaIdx = INDEX_NONE;
		if (ImageDataUrl.FindChar(TEXT(','), CommaIdx))
		{
			const FString Header = ImageDataUrl.Left(CommaIdx).ToLower();
			FString Ext = TEXT("png");
			if (Header.Contains(TEXT("jpeg")) || Header.Contains(TEXT("jpg"))) Ext = TEXT("jpg");
			else if (Header.Contains(TEXT("webp"))) Ext = TEXT("webp");

			TArray<uint8> Bytes;
			if (FBase64::Decode(ImageDataUrl.Mid(CommaIdx + 1), Bytes) && Bytes.Num() > 0)
			{
				const FString UploadsDir = FPaths::Combine(TempOutDir, TEXT("uploads"));
				IFileManager::Get().MakeDirectory(*UploadsDir, true);
				ImagePath = FPaths::Combine(UploadsDir, FString::Printf(TEXT("tripo_input_%s.%s"), *FGuid::NewGuid().ToString(EGuidFormats::Digits), *Ext));
				FFileHelper::SaveArrayToFile(Bytes, *ImagePath);
			}
		}
	}

	const FString ResolvedName = UInfHeartTripoToolset::SanitizeAssetName(
		!AssetName.IsEmpty() ? AssetName : (Mode == TEXT("text") ? Prompt.Left(36) : FPaths::GetBaseFilename(ImagePath)),
		TEXT("TripoAsset"));

	TArray<FString> Args;
	if (Mode == TEXT("task"))
	{
		if (TaskId.TrimStartAndEnd().IsEmpty())
		{
			return TEXT("{\"ok\":false,\"error\":\"Task ID is required.\"}");
		}
		Args = {
			TEXT("download-task"),
			TEXT("--task-id"), TaskId.TrimStartAndEnd(),
			TEXT("--asset-name"), ResolvedName,
			TEXT("--out-dir"), TempOutDir,
			TEXT("--format"), Format.IsEmpty() ? TEXT("glb") : Format,
		};
	}
	else if (Mode == TEXT("image"))
	{
		if (ImagePath.IsEmpty() || !FPaths::FileExists(ImagePath))
		{
			return TEXT("{\"ok\":false,\"error\":\"Please select or drop a PNG/JPG/WEBP source image.\"}");
		}
		Args = {
			TEXT("image-to-3d"), TEXT("--from-cockpit"),
			TEXT("--image"), FPaths::ConvertRelativePathToFull(ImagePath),
			TEXT("--asset-name"), ResolvedName,
			TEXT("--out-dir"), TempOutDir,
			TEXT("--model-version"), ModelVersion.IsEmpty() ? TEXT("P2-20260801") : ModelVersion,
			TEXT("--pbr"), bPbr ? TEXT("true") : TEXT("false"),
			TEXT("--texture"), TEXT("true"),
			TEXT("--texture-quality"), TextureQuality.IsEmpty() ? TEXT("standard") : TextureQuality,
			TEXT("--geometry-quality"), GeometryQuality.IsEmpty() ? TEXT("standard") : GeometryQuality,
			TEXT("--face-limit"), FString::FromInt(FMath::Max(0, FaceLimit)),
			TEXT("--quad"), bQuad ? TEXT("true") : TEXT("false"),
			TEXT("--format"), Format.IsEmpty() ? TEXT("glb") : Format,
		};
		if (!Style.TrimStartAndEnd().IsEmpty()) { Args.Add(TEXT("--style")); Args.Add(Style.TrimStartAndEnd()); }
	}
	else
	{
		if (Prompt.TrimStartAndEnd().IsEmpty())
		{
			return TEXT("{\"ok\":false,\"error\":\"Please enter a 3D prompt.\"}");
		}
		Args = {
			TEXT("text-to-3d"), TEXT("--from-cockpit"),
			TEXT("--prompt"), Prompt.TrimStartAndEnd(),
			TEXT("--asset-name"), ResolvedName,
			TEXT("--out-dir"), TempOutDir,
			TEXT("--model-version"), ModelVersion.IsEmpty() ? TEXT("P2-20260801") : ModelVersion,
			TEXT("--pbr"), bPbr ? TEXT("true") : TEXT("false"),
			TEXT("--texture"), TEXT("true"),
			TEXT("--texture-quality"), TextureQuality.IsEmpty() ? TEXT("standard") : TextureQuality,
			TEXT("--geometry-quality"), GeometryQuality.IsEmpty() ? TEXT("standard") : GeometryQuality,
			TEXT("--face-limit"), FString::FromInt(FMath::Max(0, FaceLimit)),
			TEXT("--quad"), bQuad ? TEXT("true") : TEXT("false"),
			TEXT("--format"), Format.IsEmpty() ? TEXT("glb") : Format,
		};
		if (!NegativePrompt.TrimStartAndEnd().IsEmpty()) { Args.Add(TEXT("--negative-prompt")); Args.Add(NegativePrompt.TrimStartAndEnd()); }
		if (!Style.TrimStartAndEnd().IsEmpty()) { Args.Add(TEXT("--style")); Args.Add(Style.TrimStartAndEnd()); }
	}

	const FString JobId = FGuid::NewGuid().ToString(EGuidFormats::Digits).Left(12);
	TWeakPtr<FInfHeartACPHost> WeakHost = AcpHost;

	Async(EAsyncExecution::Thread, [WeakHost, JobId, Args, ResolvedName, DestinationFolder, bAutoWirePbr, bRunCleanup, TargetPolycount, bUniformRemesh, LodPercents, bGenCollision]()
	{
		auto EmitUi = [WeakHost](const FString& EventType, const TSharedRef<FJsonObject>& Payload)
		{
			AsyncTask(ENamedThreads::GameThread, [WeakHost, EventType, Payload]()
			{
				if (TSharedPtr<FInfHeartACPHost> Host = WeakHost.Pin())
				{
					Host->EmitExternalUiEvent(EventType, Payload);
				}
			});
		};

		const FString WorkerOut = UInfHeartTripoToolset::RunTripoWorkerCommand(
			Args,
			FString(),
			[EmitUi, JobId, ResolvedName](const TSharedPtr<FJsonObject>& Ev)
			{
				if (!Ev.IsValid()) return;
				FString EvName;
				Ev->TryGetStringField(TEXT("event"), EvName);
				if (EvName == TEXT("progress"))
				{
					TSharedRef<FJsonObject> P = MakeShared<FJsonObject>(*Ev);
					P->SetStringField(TEXT("jobId"), JobId);
					P->SetStringField(TEXT("assetName"), ResolvedName);
					EmitUi(TEXT("tripo_progress"), P);
				}
			});

		TSharedRef<TJsonReader<>> OutReader = TJsonReaderFactory<>::Create(WorkerOut);
		TSharedPtr<FJsonObject> OutObj;
		bool bWorkerOk = false;
		if (FJsonSerializer::Deserialize(OutReader, OutObj) && OutObj.IsValid())
		{
			OutObj->TryGetBoolField(TEXT("ok"), bWorkerOk);
		}

		if (!bWorkerOk)
		{
			TSharedRef<FJsonObject> FailPayload = OutObj.IsValid() ? MakeShared<FJsonObject>(*OutObj) : MakeShared<FJsonObject>();
			FailPayload->SetBoolField(TEXT("ok"), false);
			FailPayload->SetStringField(TEXT("jobId"), JobId);
			FailPayload->SetStringField(TEXT("assetName"), ResolvedName);
			if (!FailPayload->HasField(TEXT("error")))
			{
				FailPayload->SetStringField(TEXT("error"), WorkerOut.Left(400));
			}
			FString TripoWorkerErr;
			FailPayload->TryGetStringField(TEXT("error"), TripoWorkerErr);
			FSlopyDevErrorLogger::LogError(
				TEXT("tripo"),
				TripoWorkerErr.IsEmpty() ? TEXT("Tripo 3D generation worker failed") : TripoWorkerErr,
				TEXT("tripo"),
				TEXT(""),
				TEXT(""),
				JobId,
				TEXT("TripoGenerate"));
			EmitUi(TEXT("tripo_complete"), FailPayload);
			return;
		}

		FString ModelPath, TextureDir, RemoteTaskId, PreviewPath;
		OutObj->TryGetStringField(TEXT("model_path"), ModelPath);
		OutObj->TryGetStringField(TEXT("texture_dir"), TextureDir);
		OutObj->TryGetStringField(TEXT("task_id"), RemoteTaskId);
		OutObj->TryGetStringField(TEXT("preview_path"), PreviewPath);
		double BalanceAfter = -1.0;
		OutObj->TryGetNumberField(TEXT("balance_after"), BalanceAfter);

		// Emit importing stage before hopping to the Game Thread for Interchange + Geometry Script + LODs
		{
			TSharedRef<FJsonObject> ImpProg = MakeShared<FJsonObject>();
			ImpProg->SetStringField(TEXT("jobId"), JobId);
			ImpProg->SetStringField(TEXT("task_id"), RemoteTaskId);
			ImpProg->SetStringField(TEXT("assetName"), ResolvedName);
			ImpProg->SetStringField(TEXT("status"), TEXT("importing"));
			ImpProg->SetNumberField(TEXT("progress"), 97);
			ImpProg->SetStringField(TEXT("stage"), TEXT("Importing to Unreal, auto-wiring PBR, running Geometry Script cleanup & generating LODs..."));
			EmitUi(TEXT("tripo_progress"), ImpProg);
		}

		// Dispatch Interchange GLB/FBX import via FTSTicker (ExecuteOnGameThread) outside TaskGraph recursion guard
		ExecuteOnGameThread(UE_SOURCE_LOCATION, [WeakHost, JobId, RemoteTaskId, PreviewPath, BalanceAfter, ModelPath, TextureDir, ResolvedName, DestinationFolder, bAutoWirePbr, bRunCleanup, TargetPolycount, bUniformRemesh, LodPercents, bGenCollision]()
		{
			const FString ImportResultStr = UInfHeartTripoToolset::TripoImportAndProcessMesh(
				ModelPath,
				ResolvedName,
				DestinationFolder,
				TextureDir,
				bAutoWirePbr,
				bRunCleanup,
				TargetPolycount,
				bUniformRemesh,
				LodPercents,
				bGenCollision);

			TSharedRef<TJsonReader<>> ImpR = TJsonReaderFactory<>::Create(ImportResultStr);
			TSharedPtr<FJsonObject> ImpObj;
			if (!FJsonSerializer::Deserialize(ImpR, ImpObj) || !ImpObj.IsValid())
			{
				ImpObj = MakeShared<FJsonObject>();
				ImpObj->SetBoolField(TEXT("ok"), false);
				ImpObj->SetStringField(TEXT("error"), ImportResultStr);
			}
			ImpObj->SetStringField(TEXT("jobId"), JobId);
			ImpObj->SetStringField(TEXT("task_id"), RemoteTaskId);
			ImpObj->SetStringField(TEXT("preview_path"), PreviewPath);
			if (BalanceAfter >= 0.0)
			{
				ImpObj->SetNumberField(TEXT("balance_after"), BalanceAfter);
			}

			// Embed preview image as data URL so the UI can display the Tripo render inline immediately
			if (!PreviewPath.IsEmpty() && FPaths::FileExists(PreviewPath))
			{
				TArray<uint8> PrevBytes;
				if (FFileHelper::LoadFileToArray(PrevBytes, *PreviewPath) && PrevBytes.Num() > 0)
				{
					const FString Ext = FPaths::GetExtension(PreviewPath).ToLower();
					const FString Mime = (Ext == TEXT("jpg") || Ext == TEXT("jpeg")) ? TEXT("image/jpeg") : (Ext == TEXT("webp") ? TEXT("image/webp") : TEXT("image/png"));
					ImpObj->SetStringField(TEXT("previewDataUrl"), FString::Printf(TEXT("data:%s;base64,%s"), *Mime, *FBase64::Encode(PrevBytes)));
				}
			}

			if (TSharedPtr<FInfHeartACPHost> Host = WeakHost.Pin())
			{
				bool bTripoImpOk = false;
				ImpObj->TryGetBoolField(TEXT("ok"), bTripoImpOk);
				if (!bTripoImpOk)
				{
					FString TripoErr;
					ImpObj->TryGetStringField(TEXT("error"), TripoErr);
					FSlopyDevErrorLogger::LogError(
						TEXT("tripo"),
						TripoErr.IsEmpty() ? TEXT("Tripo 3D import or cleanup failed") : TripoErr,
						TEXT("tripo"),
						TEXT(""),
						Host->GetSessionId(),
						TEXT(""),
						TEXT("TripoImportAndProcessMesh"));
				}
				Host->EmitExternalUiEvent(TEXT("tripo_complete"), ImpObj.ToSharedRef());
			}
		});
	});

	TSharedRef<FJsonObject> Ack = MakeShared<FJsonObject>();
	Ack->SetBoolField(TEXT("ok"), true);
	Ack->SetStringField(TEXT("jobId"), JobId);
	Ack->SetStringField(TEXT("assetName"), ResolvedName);
	return InfHeartHelpers::SerializeJsonObject(Ack);
}

FString UInfHeartCockpitBridge::RunMeshCleanupAndLodsJson(const FString& RequestJson)
{
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(RequestJson);
	TSharedPtr<FJsonObject> ReqObj;
	if (!FJsonSerializer::Deserialize(Reader, ReqObj) || !ReqObj.IsValid())
	{
		return TEXT("{\"ok\":false,\"error\":\"Invalid cleanup request JSON.\"}");
	}

	FString AssetPath;
	bool bRunCleanup = true, bUniformRemesh = false, bGenCollision = true;
	int32 TargetPolycount = 0;
	FString LodPercents = TEXT("1.0,0.5,0.25,0.1");

	ReqObj->TryGetStringField(TEXT("assetPath"), AssetPath);
	ReqObj->TryGetBoolField(TEXT("runCleanup"), bRunCleanup);
	ReqObj->TryGetNumberField(TEXT("targetPolycount"), TargetPolycount);
	ReqObj->TryGetBoolField(TEXT("uniformRemesh"), bUniformRemesh);
	ReqObj->TryGetStringField(TEXT("lodPercents"), LodPercents);
	ReqObj->TryGetBoolField(TEXT("generateCollision"), bGenCollision);

	return UInfHeartTripoToolset::ProcessStaticMeshCleanupAndLods(
		AssetPath, bRunCleanup, TargetPolycount, bUniformRemesh, LodPercents, bGenCollision);
}

FString UInfHeartCockpitBridge::GetDirect3DStatusJson()
{
	UInfHeartDirect3DToolset::RequestHealthReport();
	return TEXT("{\"pending\":true}");
}

FString UInfHeartCockpitBridge::SaveDirect3DConfigJson(const FString& ConfigJson)
{
	return UInfHeartDirect3DToolset::SaveDirect3DConfigJson(ConfigJson);
}

bool UInfHeartCockpitBridge::GetAlwaysDirect3D()
{
	return UInfHeartDirect3DToolset::IsAlwaysDirect3D();
}

bool UInfHeartCockpitBridge::SetAlwaysDirect3D(bool bAlways)
{
	return UInfHeartDirect3DToolset::SetAlwaysDirect3D(bAlways);
}

bool UInfHeartCockpitBridge::GetColabInPipeline()
{
	return UInfHeartDirect3DToolset::IsColabInPipeline();
}

bool UInfHeartCockpitBridge::SetColabInPipeline(bool bEnabled)
{
	return UInfHeartDirect3DToolset::SetColabInPipeline(bEnabled);
}

bool UInfHeartCockpitBridge::LaunchColabLoginTerminal()
{
	return UInfHeartDirect3DToolset::LaunchColabLoginTerminal();
}

FString UInfHeartCockpitBridge::CancelDirect3DJobJson(const FString& JobId)
{
	return UInfHeartDirect3DToolset::Direct3DCancelJob(JobId);
}

FString UInfHeartCockpitBridge::GetDirect3DJobsJson()
{
	return UInfHeartDirect3DToolset::Direct3DCheckJobStatus(FString());
}

FString UInfHeartCockpitBridge::StartDirect3DGenerateJson(const FString& RequestJson)
{
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(RequestJson);
	TSharedPtr<FJsonObject> ReqObj;
	if (!FJsonSerializer::Deserialize(Reader, ReqObj) || !ReqObj.IsValid())
	{
		return TEXT("{\"ok\":false,\"error\":\"Invalid Direct3D generation request JSON.\"}");
	}

	const FString UploadsDir = FPaths::ConvertRelativePathToFull(
		FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("SlopyDev"), TEXT("Direct3D"), TEXT("uploads")));
	IFileManager::Get().MakeDirectory(*UploadsDir, true);

	auto SaveDataUrlIfPresent = [&UploadsDir](const FString& DataUrl, const FString& Prefix) -> FString
	{
		int32 CommaIdx = INDEX_NONE;
		if (DataUrl.IsEmpty() || !DataUrl.FindChar(TEXT(','), CommaIdx)) return FString();
		const FString Header = DataUrl.Left(CommaIdx).ToLower();
		FString Ext = TEXT("png");
		if (Header.Contains(TEXT("jpeg")) || Header.Contains(TEXT("jpg"))) Ext = TEXT("jpg");
		else if (Header.Contains(TEXT("webp"))) Ext = TEXT("webp");

		TArray<uint8> Bytes;
		if (!FBase64::Decode(DataUrl.Mid(CommaIdx + 1), Bytes) || Bytes.Num() == 0) return FString();
		const FString Dest = FPaths::Combine(UploadsDir, FString::Printf(TEXT("%s_%s.%s"), *Prefix, *FGuid::NewGuid().ToString(EGuidFormats::Digits).Left(10), *Ext));
		return FFileHelper::SaveArrayToFile(Bytes, *Dest) ? Dest : FString();
	};

	FString Mode = TEXT("single_view");
	ReqObj->TryGetStringField(TEXT("mode"), Mode);
	Mode = Mode.ToLower();

	FString AssetName, BaseGenerator, VramProfile, RunOn;
	FString DestinationFolder = TEXT("/Game/GeneratedAssets/Direct3D");
	FString LodPercents = TEXT("1.0,0.5,0.25,0.1");
	FString IcmRunId;
	bool bAutoGray = true, bWatertight = true, bTexture = true;
	bool bAutoWirePbr = true, bRunCleanup = true, bUniformRemesh = false, bGenCollision = true;
	int32 TargetPolycount = -1, Seed = -1;

	ReqObj->TryGetStringField(TEXT("assetName"), AssetName);
	ReqObj->TryGetStringField(TEXT("baseGenerator"), BaseGenerator);
	ReqObj->TryGetStringField(TEXT("vramProfile"), VramProfile);
	ReqObj->TryGetStringField(TEXT("runOn"), RunOn);
	ReqObj->TryGetStringField(TEXT("destinationFolder"), DestinationFolder);
	ReqObj->TryGetStringField(TEXT("lodPercents"), LodPercents);
	ReqObj->TryGetStringField(TEXT("icmRunId"), IcmRunId);
	ReqObj->TryGetBoolField(TEXT("autoGrayscaleRefiner"), bAutoGray);
	ReqObj->TryGetBoolField(TEXT("watertightRemesh"), bWatertight);
	ReqObj->TryGetBoolField(TEXT("texture"), bTexture);
	ReqObj->TryGetBoolField(TEXT("autoWirePbr"), bAutoWirePbr);
	ReqObj->TryGetBoolField(TEXT("runCleanup"), bRunCleanup);
	ReqObj->TryGetBoolField(TEXT("uniformRemesh"), bUniformRemesh);
	ReqObj->TryGetBoolField(TEXT("generateCollision"), bGenCollision);
	ReqObj->TryGetNumberField(TEXT("seed"), Seed);
	ReqObj->TryGetNumberField(TEXT("targetPolycount"), TargetPolycount);

	if (Mode == TEXT("fetch_job"))
	{
		FString PromptId;
		ReqObj->TryGetStringField(TEXT("promptId"), PromptId);
		return UInfHeartDirect3DToolset::Direct3DImportCompletedJob(
			PromptId, AssetName, DestinationFolder, bAutoWirePbr, bRunCleanup,
			TargetPolycount, bUniformRemesh, LodPercents, bGenCollision, IcmRunId, bTexture);
	}

	if (Mode == TEXT("multi_view"))
	{
		FString SheetPath, SheetData, FrontPath, LeftPath, RightPath, BackPath;
		FString FrontData, LeftData, RightData, BackData;
		ReqObj->TryGetStringField(TEXT("sheetPath"), SheetPath);
		ReqObj->TryGetStringField(TEXT("sheetDataUrl"), SheetData);
		ReqObj->TryGetStringField(TEXT("frontPath"), FrontPath);
		ReqObj->TryGetStringField(TEXT("leftPath"), LeftPath);
		ReqObj->TryGetStringField(TEXT("rightPath"), RightPath);
		ReqObj->TryGetStringField(TEXT("backPath"), BackPath);
		ReqObj->TryGetStringField(TEXT("frontDataUrl"), FrontData);
		ReqObj->TryGetStringField(TEXT("leftDataUrl"), LeftData);
		ReqObj->TryGetStringField(TEXT("rightDataUrl"), RightData);
		ReqObj->TryGetStringField(TEXT("backDataUrl"), BackData);

		if (SheetPath.IsEmpty() && !SheetData.IsEmpty()) SheetPath = SaveDataUrlIfPresent(SheetData, TEXT("d3d_sheet"));
		if (FrontPath.IsEmpty() && !FrontData.IsEmpty()) FrontPath = SaveDataUrlIfPresent(FrontData, TEXT("d3d_front"));
		if (LeftPath.IsEmpty() && !LeftData.IsEmpty())   LeftPath  = SaveDataUrlIfPresent(LeftData,  TEXT("d3d_left"));
		if (RightPath.IsEmpty() && !RightData.IsEmpty()) RightPath = SaveDataUrlIfPresent(RightData, TEXT("d3d_right"));
		if (BackPath.IsEmpty() && !BackData.IsEmpty())   BackPath  = SaveDataUrlIfPresent(BackData,  TEXT("d3d_back"));

		return UInfHeartDirect3DToolset::Direct3DMultiView(
			SheetPath, FrontPath, LeftPath, RightPath, BackPath,
			AssetName, VramProfile, bWatertight,
			DestinationFolder, bAutoWirePbr, bRunCleanup, TargetPolycount,
			bUniformRemesh, LodPercents, bGenCollision, IcmRunId, Seed, bTexture, RunOn);
	}

	// Default: single_view
	FString ImagePath, ImageData, ClayPath, ClayData;
	ReqObj->TryGetStringField(TEXT("imagePath"), ImagePath);
	ReqObj->TryGetStringField(TEXT("imageDataUrl"), ImageData);
	ReqObj->TryGetStringField(TEXT("clayImagePath"), ClayPath);
	ReqObj->TryGetStringField(TEXT("clayImageDataUrl"), ClayData);

	if (ImagePath.IsEmpty() && !ImageData.IsEmpty()) ImagePath = SaveDataUrlIfPresent(ImageData, TEXT("d3d_src"));
	if (ClayPath.IsEmpty() && !ClayData.IsEmpty())   ClayPath  = SaveDataUrlIfPresent(ClayData,  TEXT("d3d_clay"));

	return UInfHeartDirect3DToolset::Direct3DSingleView(
		ImagePath, AssetName, BaseGenerator, VramProfile, ClayPath,
		bAutoGray, bWatertight,
		DestinationFolder, bAutoWirePbr, bRunCleanup, TargetPolycount,
		bUniformRemesh, LodPercents, bGenCollision, IcmRunId, Seed, bTexture, RunOn);
}

FString UInfHeartCockpitBridge::GetErrorLogDigestJson()
{
	return FSlopyDevErrorLogger::GetDigestJson(false);
}

FString UInfHeartCockpitBridge::CompileErrorReportJson(bool bHarvestHistory)
{
	return FSlopyDevErrorLogger::CompileReportJson(bHarvestHistory);
}

FString UInfHeartCockpitBridge::MarkErrorSolvedJson(const FString& PayloadJson)
{
	return FSlopyDevErrorLogger::UpdateResolutionJson(PayloadJson);
}

FString UInfHeartCockpitBridge::ReportUiErrorJson(const FString& PayloadJson)
{
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(PayloadJson);
	TSharedPtr<FJsonObject> Obj;
	if (!FJsonSerializer::Deserialize(Reader, Obj) || !Obj.IsValid())
	{
		return TEXT("{\"ok\":false}");
	}
	FString Source = TEXT("ui_js"), Msg, Detail, Nature, ToolName;
	Obj->TryGetStringField(TEXT("source"), Source);
	Obj->TryGetStringField(TEXT("message"), Msg);
	Obj->TryGetStringField(TEXT("detail"), Detail);
	Obj->TryGetStringField(TEXT("nature"), Nature);
	Obj->TryGetStringField(TEXT("toolName"), ToolName);

	const FString Prov = AcpHost.IsValid() ? AcpHost->GetProviderKind() : TEXT("ui");
	const FString Mod  = AcpHost.IsValid() ? AcpHost->GetCurrentModel() : TEXT("");
	const FString Sess = AcpHost.IsValid() ? AcpHost->GetSessionId() : TEXT("");
	FSlopyDevErrorLogger::LogError(Source, Msg, Prov, Mod, Sess, TEXT(""), ToolName, Detail, Nature);
	return TEXT("{\"ok\":true}");
}
