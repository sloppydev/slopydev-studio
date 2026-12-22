#include "InfHeartUnrealEditorModule.h"
#include "InfHeartLog.h"
#include "InfHeartDiagnosticsCapture.h"
#include "InfHeartSpatialToolset.h"
#include "InfHeartCaptureToolset.h"
#include "InfHeartBatchEditToolset.h"
#include "InfHeartFoliageToolset.h"
#include "InfHeartEnhancedInputToolset.h"
#include "InfHeartDiagnosticsToolset.h"
#include "InfHeartTripoToolset.h"
#include "InfHeartDirect3DToolset.h"
#include "SInfHeartCockpitWidget.h"
#include "InfHeartEditorHelpers.h"

#include "Editor.h"
#include "Engine/World.h"
#include "Engine/Selection.h"
#include "Framework/Docking/TabManager.h"
#include "Widgets/Docking/SDockTab.h"
#include "WorkspaceMenuStructure.h"
#include "WorkspaceMenuStructureModule.h"
#include "ToolMenus.h"
#include "ContentBrowserMenuContexts.h"
#include "Styling/AppStyle.h"
#include "IModelContextProtocolModule.h"
#include "ModelContextProtocolServer.h"
#include "ModelContextProtocolSettings.h"
#include "ToolsetRegistry/UToolsetRegistry.h"
#include "SocketSubsystem.h"
#include "Sockets.h"
#include "IPAddress.h"
#include "Misc/CoreDelegates.h"
#include "Misc/Paths.h"
#include "Misc/FileHelper.h"
#include "Misc/App.h"
#include "Misc/EngineVersion.h"
#include "Misc/DateTime.h"
#include "HAL/PlatformProcess.h"
#include "HAL/PlatformMisc.h"
#include "HAL/FileManager.h"

DEFINE_LOG_CATEGORY(LogInfHeartUnreal);

#define LOCTEXT_NAMESPACE "FInfHeartUnrealEditorModule"

const FName FInfHeartUnrealEditorModule::CockpitTabName(TEXT("InfHeartUnrealStudioTab"));

namespace
{
	bool IsTcpPortFree(uint32 Port)
	{
		ISocketSubsystem* SocketSub = ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM);
		if (!SocketSub)
		{
			return true;
		}
		TSharedRef<FInternetAddr> Addr = SocketSub->CreateInternetAddr();
		bool bValid = false;
		Addr->SetIp(TEXT("127.0.0.1"), bValid);
		Addr->SetPort(static_cast<int32>(Port));

		FSocket* TestSocket = SocketSub->CreateSocket(NAME_Stream, TEXT("InfHeartPortProbe"), Addr->GetProtocolType());
		if (!TestSocket)
		{
			return true;
		}
		TestSocket->SetReuseAddr(false);
		const bool bCanBind = TestSocket->Bind(*Addr);
		TestSocket->Close();
		SocketSub->DestroySocket(TestSocket);
		return bCanBind;
	}
}

FInfHeartUnrealEditorModule& FInfHeartUnrealEditorModule::Get()
{
	return FModuleManager::LoadModuleChecked<FInfHeartUnrealEditorModule>(TEXT("InfHeartUnrealEditor"));
}

bool FInfHeartUnrealEditorModule::IsAvailable()
{
	return FModuleManager::Get().IsModuleLoaded(TEXT("InfHeartUnrealEditor"));
}

void FInfHeartUnrealEditorModule::StartupModule()
{
	UE_LOG(LogInfHeartUnreal, Display, TEXT("InfHeartOS Studio for Unreal Engine 5.9 starting up..."));

	// 1. Begin capturing Output Log warnings/errors/Blueprint/PIE diagnostics immediately
	FInfHeartDiagnosticsCapture::Get().Start();

	// 2. Register all 8 SLOPYDEV / InfHeartOS C++ Toolsets into UE 5.9's native ToolsetRegistry
	RegisterToolsets();

	// 3. Inject InfHeartOS ground rules into UE 5.9 ModelContextProtocol initialize.instructions
	BindMcpInstructions();

	// 4. Register Nomad Tab & Level Editor Toolbar entry
	FGlobalTabmanager::Get()->RegisterNomadTabSpawner(
		CockpitTabName,
		FOnSpawnTab::CreateRaw(this, &FInfHeartUnrealEditorModule::SpawnCockpitTab))
		.SetDisplayName(LOCTEXT("SlopyDevTabTitle", "SLOPYDEV"))
		.SetTooltipText(LOCTEXT("SlopyDevTabTooltip", "Open SLOPYDEV Studio (Google Ultra · Claude · ChatGPT · Grok + UE 5.9 MCP)"))
		.SetGroup(WorkspaceMenu::GetMenuStructure().GetToolsCategory())
		.SetIcon(FSlateIcon(FAppStyle::GetAppStyleSetName(), "LevelEditor.Tabs.Details"));

	UToolMenus::RegisterStartupCallback(
		FSimpleMulticastDelegate::FDelegate::CreateRaw(this, &FInfHeartUnrealEditorModule::RegisterMenus));

	// 5. Auto-start UE 5.9's native ModelContextProtocol server once engine init finishes
	//    (or immediately if PostEngineInit already ran)
	if (GEditor)
	{
		EnsureMcpServerRunning();
		UInfHeartTripoToolset::RegisterAutoPostImportHook();
	}
	else
	{
		PostEngineInitHandle = FCoreDelegates::GetOnPostEngineInit().AddLambda([this]()
		{
			EnsureMcpServerRunning();
			UInfHeartTripoToolset::RegisterAutoPostImportHook();
		});
	}

	MapOpenedHandle = FEditorDelegates::OnMapOpened.AddLambda([this](const FString&, bool)
	{
		RefreshInstanceManifest();
	});
}

void FInfHeartUnrealEditorModule::ShutdownModule()
{
	if (PostEngineInitHandle.IsValid())
	{
		FCoreDelegates::GetOnPostEngineInit().Remove(PostEngineInitHandle);
		PostEngineInitHandle.Reset();
	}
	if (MapOpenedHandle.IsValid())
	{
		FEditorDelegates::OnMapOpened.Remove(MapOpenedHandle);
		MapOpenedHandle.Reset();
	}
	if (McpInstructionsHandle.IsValid())
	{
		if (IModelContextProtocolModule* Mcp = IModelContextProtocolModule::Get())
		{
			Mcp->OnGatherInstructions().Remove(McpInstructionsHandle);
		}
		McpInstructionsHandle.Reset();
	}

	UToolMenus::UnRegisterStartupCallback(this);
	UToolMenus::UnregisterOwner(this);
	FGlobalTabmanager::Get()->UnregisterNomadTabSpawner(CockpitTabName);

	RemoveInstanceManifest();
	UInfHeartTripoToolset::UnregisterAutoPostImportHook();
	UnregisterToolsets();
	FInfHeartDiagnosticsCapture::Get().Stop();

	UE_LOG(LogInfHeartUnreal, Display, TEXT("InfHeartOS Studio for Unreal Engine 5.9 shut down."));
}

void FInfHeartUnrealEditorModule::RegisterToolsets()
{
	if (bToolsetsRegistered || !UToolsetRegistry::IsAvailable())
	{
		return;
	}
	UToolsetRegistry::RegisterToolsetClass(UInfHeartSpatialToolset::StaticClass());
	UToolsetRegistry::RegisterToolsetClass(UInfHeartCaptureToolset::StaticClass());
	UToolsetRegistry::RegisterToolsetClass(UInfHeartBatchEditToolset::StaticClass());
	UToolsetRegistry::RegisterToolsetClass(UInfHeartFoliageToolset::StaticClass());
	UToolsetRegistry::RegisterToolsetClass(UInfHeartEnhancedInputToolset::StaticClass());
	UToolsetRegistry::RegisterToolsetClass(UInfHeartDiagnosticsToolset::StaticClass());
	UToolsetRegistry::RegisterToolsetClass(UInfHeartTripoToolset::StaticClass());
	UToolsetRegistry::RegisterToolsetClass(UInfHeartDirect3DToolset::StaticClass());
	bToolsetsRegistered = true;

	UE_LOG(LogInfHeartUnreal, Display, TEXT("Registered 8 SLOPYDEV C++ Toolsets (including Tripo 3D + Local Direct3D-V3 1.1 + Geometry Script Cleanup/LOD) into UE 5.9 ToolsetRegistry."));
}

void FInfHeartUnrealEditorModule::UnregisterToolsets()
{
	if (!bToolsetsRegistered || !UToolsetRegistry::IsAvailable())
	{
		return;
	}
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartDirect3DToolset::StaticClass());
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartTripoToolset::StaticClass());
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartDiagnosticsToolset::StaticClass());
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartEnhancedInputToolset::StaticClass());
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartFoliageToolset::StaticClass());
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartBatchEditToolset::StaticClass());
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartCaptureToolset::StaticClass());
	UToolsetRegistry::UnregisterToolsetClass(UInfHeartSpatialToolset::StaticClass());
	bToolsetsRegistered = false;
}

void FInfHeartUnrealEditorModule::BindMcpInstructions()
{
	if (IModelContextProtocolModule* Mcp = IModelContextProtocolModule::Get())
	{
		McpInstructionsHandle = Mcp->OnGatherInstructions().AddLambda([](TArray<FString>& OutInstructions)
		{
			OutInstructions.Add(TEXT(
				"=== SLOPYDEV Studio for Unreal Engine 5.9 Ground Rules ===\n"
				"1. INSPECT FIRST: Call InfHeartSpatialToolset.GetSceneSnapshot or ScanSceneSemantic before editing so you operate on live verified actor labels and paths.\n"
				"2. USE NATIVE UE 5.9 TOOLSETS: Prefer BlueprintDslToolset for Blueprints, AnimBlueprintDslToolset for AnimBPs, MaterialToolset/MaterialInstanceToolset for shaders, PCGToolset for PCG, NiagaraToolsets for VFX, MetaSoundToolset for audio, and InfHeartFoliageToolset / InfHeartEnhancedInputToolset for Foliage and Enhanced Input.\n"
				"3. SINGLE-UNDO BATCH EDITS: Prefer InfHeartBatchEditToolset.PreviewBatchSceneChanges + ApplyBatchSceneChanges (1 atomic Ctrl+Z step, includes snap_to_ground, align_actors, distribute_actors, duplicate_grid).\n"
				"4. NEVER HIJACK THE USER'S VIEWPORT CAMERA FOR ROUTINE VISUAL CHECKS: Use InfHeartCaptureToolset.CaptureActorMultiAngle or CaptureOffscreenPOV (offscreen SceneCapture2D).\n"
				"5. EVIDENCE-ONLY VERIFICATION: After building or moving actors, ALWAYS verify with InfHeartSpatialToolset.VerifySceneContract (ground_contact, no_overlap, blueprint_compiled, no_recent_log_errors) and offscreen visual captures before declaring completion.\n"
				"6. 3D GENERATION & POST-IMPORT PIPELINE (TRIPO CLOUD OR FREE LOCAL DIRECT3D-V3 1.1):\n"
				"   - Tripo Cloud: InfHeartTripoToolset.TripoGetAuthStatus / TripoTextTo3D / TripoImageTo3D -> async non-blocking job (poll via TripoCheckJobStatus, never resubmit to check progress) -> /Game/GeneratedAssets/Tripo/<AssetName>.\n"
				"   - Free Local ComfyUI Direct3D-V3 1.1: InfHeartDirect3DToolset.Direct3DHealthCheck -> Direct3DSingleView (one straight front picture) or Direct3DMultiView (4-view Front|Left|Back|Right sheet) -> async non-blocking job, around 30 minutes at full quality (poll Direct3DCheckJobStatus about once a minute, never resubmit; Direct3DCancelJob stops it) -> auto-imports a textured mesh to /Game/GeneratedAssets/Direct3D/<AssetName> with LODs and convex collision.\n"
				"   - Existing meshes: InfHeartTripoToolset.ProcessStaticMeshCleanupAndLods.\n"
				"7. UNITS & AXES: Unreal Engine is Left-Handed, Z-Up, X-Forward, in centimeters (100 uu = 1 meter)."
			));
			if (const FString ProviderRule = UInfHeartDirect3DToolset::GetProviderRuleText(); !ProviderRule.IsEmpty())
			{
				OutInstructions.Add(ProviderRule);
			}
		});
	}
}

FString FInfHeartUnrealEditorModule::EnsureMcpServerRunning()
{
	IModelContextProtocolModule* Mcp = IModelContextProtocolModule::Get();
	if (!Mcp)
	{
		UE_LOG(LogInfHeartUnreal, Warning, TEXT("ModelContextProtocol module is not loaded; cannot auto-start MCP server."));
		return FString();
	}

	if (FModelContextProtocolServer* Existing = Mcp->GetServer())
	{
		if (Existing->IsRunning())
		{
			ActiveMcpPort = Existing->GetPort();
			RefreshInstanceManifest();
			return Existing->GetUrl();
		}
	}

	// Pick preferred configured port or first available port in 8000..8020
	const uint32 PreferredPort = UE::ModelContextProtocol::GetServerPortNumber();
	const FString UrlPath = UE::ModelContextProtocol::GetServerUrlPath();
	uint32 ChosenPort = PreferredPort;

	if (!IsTcpPortFree(ChosenPort))
	{
		for (uint32 Candidate = 8000; Candidate <= 8020; ++Candidate)
		{
			if (IsTcpPortFree(Candidate))
			{
				ChosenPort = Candidate;
				break;
			}
		}
	}

	Mcp->StartServer(ChosenPort, UrlPath);
	if (FModelContextProtocolServer* Started = Mcp->GetServer())
	{
		if (Started->IsRunning())
		{
			ActiveMcpPort = Started->GetPort();
			UE_LOG(LogInfHeartUnreal, Display, TEXT("Auto-started UE 5.9 ModelContextProtocol server at %s"), *Started->GetUrl());
			RefreshInstanceManifest();
			return Started->GetUrl();
		}
	}

	UE_LOG(LogInfHeartUnreal, Warning, TEXT("Failed to start UE 5.9 ModelContextProtocol server on port %u"), ChosenPort);
	return FString();
}

FString FInfHeartUnrealEditorModule::GetMcpServerUrl() const
{
	if (IModelContextProtocolModule* Mcp = IModelContextProtocolModule::Get())
	{
		if (FModelContextProtocolServer* Server = Mcp->GetServer())
		{
			if (Server->IsRunning())
			{
				return Server->GetUrl();
			}
		}
	}
	return FString();
}

uint32 FInfHeartUnrealEditorModule::GetMcpServerPort() const
{
	if (IModelContextProtocolModule* Mcp = IModelContextProtocolModule::Get())
	{
		if (FModelContextProtocolServer* Server = Mcp->GetServer())
		{
			if (Server->IsRunning())
			{
				return Server->GetPort();
			}
		}
	}
	return ActiveMcpPort;
}

void FInfHeartUnrealEditorModule::RefreshInstanceManifest()
{
	const FString Url = GetMcpServerUrl();
	if (Url.IsEmpty())
	{
		return;
	}

	const FString LocalAppData = FPlatformMisc::GetEnvironmentVariable(TEXT("LOCALAPPDATA"));
	const FString InstancesDir = FPaths::Combine(
		LocalAppData.IsEmpty() ? FPaths::ProjectSavedDir() : LocalAppData,
		TEXT("InfHeartUnreal"),
		TEXT("instances"));
	IFileManager::Get().MakeDirectory(*InstancesDir, true);

	const uint32 Pid = FPlatformProcess::GetCurrentProcessId();
	InstanceManifestPath = FPaths::Combine(InstancesDir, FString::Printf(TEXT("ue59_%u.json"), Pid));

	UWorld* World = InfHeartHelpers::GetEditorWorld();
	TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
	Obj->SetNumberField(TEXT("pid"), static_cast<double>(Pid));
	Obj->SetNumberField(TEXT("port"), static_cast<double>(GetMcpServerPort()));
	Obj->SetStringField(TEXT("mcp_url"), Url);
	Obj->SetStringField(TEXT("engine_version"), FEngineVersion::Current().ToString());
	Obj->SetStringField(TEXT("project_name"), FApp::GetProjectName());
	Obj->SetStringField(TEXT("project_dir"), FPaths::ConvertRelativePathToFull(FPaths::ProjectDir()));
	Obj->SetStringField(TEXT("project_file"), FPaths::ConvertRelativePathToFull(FPaths::GetProjectFilePath()));
	Obj->SetStringField(TEXT("map_name"), World ? World->GetMapName() : TEXT(""));
	Obj->SetStringField(TEXT("updated_at"), FDateTime::Now().ToIso8601());

	FFileHelper::SaveStringToFile(
		InfHeartHelpers::SerializeJsonObject(Obj, true),
		*InstanceManifestPath,
		FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
}

void FInfHeartUnrealEditorModule::RemoveInstanceManifest()
{
	if (!InstanceManifestPath.IsEmpty() && FPaths::FileExists(InstanceManifestPath))
	{
		IFileManager::Get().Delete(*InstanceManifestPath, false, true, true);
		InstanceManifestPath.Empty();
	}
}

void FInfHeartUnrealEditorModule::RegisterMenus()
{
	FToolMenuOwnerScoped OwnerScoped(this);

	if (UToolMenu* ToolbarMenu = UToolMenus::Get()->ExtendMenu(TEXT("LevelEditor.LevelEditorToolBar.PlayToolBar")))
	{
		FToolMenuSection& Section = ToolbarMenu->FindOrAddSection(TEXT("PluginTools"));
		FToolMenuEntry Entry = FToolMenuEntry::InitToolBarButton(
			TEXT("InfHeartOSStudioButton"),
			FUIAction(FExecuteAction::CreateRaw(this, &FInfHeartUnrealEditorModule::OpenCockpitTab)),
			LOCTEXT("SlopyDevToolbarLabel", "SLOPYDEV"),
			LOCTEXT("SlopyDevToolbarTooltip", "Open SLOPYDEV Studio (Google Ultra · Claude · ChatGPT · Grok + UE 5.9 MCP)"),
			FSlateIcon(FAppStyle::GetAppStyleSetName(), "LevelEditor.Tabs.Details"));
		Section.AddEntry(Entry);
	}

	if (UToolMenu* WindowMenu = UToolMenus::Get()->ExtendMenu(TEXT("MainFrame.MainMenu.Window")))
	{
		FToolMenuSection& Section = WindowMenu->FindOrAddSection(TEXT("WindowLayout"));
		Section.AddMenuEntry(
			TEXT("OpenInfHeartOSStudio"),
			LOCTEXT("SlopyDevMenuLabel", "SLOPYDEV Studio"),
			LOCTEXT("SlopyDevMenuTooltip", "Open SLOPYDEV AI Studio connected to Google Ultra, Claude, ChatGPT, Grok & UE 5.9 MCP."),
			FSlateIcon(FAppStyle::GetAppStyleSetName(), "LevelEditor.Tabs.Details"),
			FUIAction(FExecuteAction::CreateRaw(this, &FInfHeartUnrealEditorModule::OpenCockpitTab)));
	}

	// Right-click Actor context menu in 3D Viewport & World Outliner
	if (UToolMenu* ActorMenu = UToolMenus::Get()->ExtendMenu(TEXT("LevelEditor.ActorContextMenu")))
	{
		FToolMenuSection& Section = ActorMenu->AddSection(TEXT("InfHeartOSActorActions"), LOCTEXT("SlopyDevActorSection", "SLOPYDEV"));
		Section.AddMenuEntry(
			TEXT("InfHeartAskAboutActors"),
			LOCTEXT("SlopyDevAskActorsLabel", "Ask SLOPYDEV..."),
			LOCTEXT("SlopyDevAskActorsTip", "Attach selected actor(s) to SLOPYDEV chat."),
			FSlateIcon(FAppStyle::GetAppStyleSetName(), "LevelEditor.Tabs.Details"),
			FUIAction(FExecuteAction::CreateLambda([this]()
			{
				TArray<FString> Items;
				if (GEditor && GEditor->GetSelectedActors())
				{
					for (FSelectionIterator It(*GEditor->GetSelectedActors()); It; ++It)
					{
						if (AActor* A = Cast<AActor>(*It))
						{
							Items.Add(FString::Printf(TEXT("Actor:%s (%s)"), *A->GetActorLabel(), *A->GetClass()->GetName()));
						}
					}
				}
				OpenCockpitWithContext(Items, FString(), false);
			})));

		Section.AddMenuEntry(
			TEXT("InfHeart4AngleAuditActor"),
			LOCTEXT("SlopyDev4AngleLabel", "4-Angle Visual & Physics Audit (SLOPYDEV)"),
			LOCTEXT("SlopyDev4AngleTip", "Open SLOPYDEV and capture 4 clean offscreen angles + ground-contact physics check on this actor."),
			FSlateIcon(FAppStyle::GetAppStyleSetName(), "LevelEditor.Tabs.Details"),
			FUIAction(FExecuteAction::CreateLambda([this]()
			{
				TArray<FString> Items;
				FString FirstLabel;
				if (GEditor && GEditor->GetSelectedActors())
				{
					for (FSelectionIterator It(*GEditor->GetSelectedActors()); It; ++It)
					{
						if (AActor* A = Cast<AActor>(*It))
						{
							if (FirstLabel.IsEmpty()) FirstLabel = A->GetActorLabel();
							Items.Add(FString::Printf(TEXT("Actor:%s (%s)"), *A->GetActorLabel(), *A->GetClass()->GetName()));
						}
					}
				}
				const FString Prompt = FirstLabel.IsEmpty()
					? TEXT("Capture the selected actor from 4 clean offscreen angles and run ground_contact + no_overlap verification.")
					: FString::Printf(TEXT("Capture '%s' with InfHeartUnrealEditor.InfHeartCaptureToolset.CaptureActorMultiAngle, run VerifySceneContract (ground_contact + no_overlap), and inspect proportions, grounding, materials, and lighting."), *FirstLabel);
				OpenCockpitWithContext(Items, Prompt, false);
			})));
	}

	// Right-click Asset context menu in Content Browser
	if (UToolMenu* AssetMenu = UToolMenus::Get()->ExtendMenu(TEXT("ContentBrowser.AssetContextMenu")))
	{
		FToolMenuSection& Section = AssetMenu->AddSection(TEXT("InfHeartOSAssetActions"), LOCTEXT("SlopyDevAssetSection", "SLOPYDEV"));
		Section.AddDynamicEntry(TEXT("InfHeartAskAssetDynamic"), FNewToolMenuSectionDelegate::CreateLambda([this](FToolMenuSection& InSection)
		{
			const UContentBrowserAssetContextMenuContext* Ctx = InSection.FindContext<UContentBrowserAssetContextMenuContext>();
			if (!Ctx || Ctx->SelectedAssets.IsEmpty()) return;

			TArray<FString> AssetPaths;
			for (const FAssetData& Data : Ctx->SelectedAssets)
			{
				AssetPaths.Add(Data.GetObjectPathString());
			}

			InSection.AddMenuEntry(
				TEXT("InfHeartAskAboutAssets"),
				LOCTEXT("SlopyDevAskAssetsLabel", "Ask SLOPYDEV..."),
				LOCTEXT("SlopyDevAskAssetsTip", "Attach selected Content Browser asset(s) to SLOPYDEV chat."),
				FSlateIcon(FAppStyle::GetAppStyleSetName(), "LevelEditor.Tabs.Details"),
				FUIAction(FExecuteAction::CreateLambda([this, AssetPaths]()
				{
					OpenCockpitWithContext(AssetPaths, FString(), false);
				})));
		}));
	}
}

void FInfHeartUnrealEditorModule::OpenCockpitTab()
{
	FGlobalTabmanager::Get()->TryInvokeTab(CockpitTabName);
}

void FInfHeartUnrealEditorModule::OpenCockpitWithContext(const TArray<FString>& Items, const FString& OptionalPrompt, bool bTriggerFourAngle)
{
	OpenCockpitTab();
	if (TSharedPtr<SInfHeartCockpitWidget> Widget = ActiveCockpitWidget.Pin())
	{
		// Delay slightly if tab was just spawned so WebBrowser JS is initialized
		Widget->InjectContextAction(Items, OptionalPrompt, bTriggerFourAngle);
	}
}

TSharedRef<SDockTab> FInfHeartUnrealEditorModule::SpawnCockpitTab(const FSpawnTabArgs& SpawnTabArgs)
{
	EnsureMcpServerRunning();

	TSharedRef<SInfHeartCockpitWidget> Widget = SNew(SInfHeartCockpitWidget);
	ActiveCockpitWidget = Widget;

	return SNew(SDockTab)
		.TabRole(ETabRole::NomadTab)
		[
			Widget
		];
}

#undef LOCTEXT_NAMESPACE

IMPLEMENT_MODULE(FInfHeartUnrealEditorModule, InfHeartUnrealEditor)
