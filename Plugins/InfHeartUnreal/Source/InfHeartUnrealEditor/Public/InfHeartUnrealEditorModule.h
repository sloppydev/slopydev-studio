#pragma once

#include "CoreMinimal.h"
#include "Modules/ModuleManager.h"

class SDockTab;
class FSpawnTabArgs;
class SInfHeartCockpitWidget;

class INFHEARTUNREALEDITOR_API FInfHeartUnrealEditorModule : public IModuleInterface
{
public:
	static FInfHeartUnrealEditorModule& Get();
	static bool IsAvailable();

	virtual void StartupModule() override;
	virtual void ShutdownModule() override;

	/** Ensures UE 5.9's native ModelContextProtocol HTTP server is running and returns its URL (e.g. http://127.0.0.1:8000/mcp). */
	FString EnsureMcpServerRunning();

	/** Returns current MCP server URL if running, or empty string. */
	FString GetMcpServerUrl() const;

	/** Returns active MCP server port (0 if not running). */
	uint32 GetMcpServerPort() const;

	/** Opens or focuses the docked InfHeartOS Studio tab. */
	void OpenCockpitTab();

	/** Opens/focuses InfHeartOS Studio and attaches actors/assets from a right-click context menu. */
	void OpenCockpitWithContext(const TArray<FString>& Items, const FString& OptionalPrompt = TEXT(""), bool bTriggerFourAngle = false);

	/** Writes/updates the instance discovery JSON manifest in %LOCALAPPDATA%/InfHeartUnreal/instances/<pid>.json. */
	void RefreshInstanceManifest();

	static const FName CockpitTabName;

private:
	void RegisterMenus();
	void RegisterToolsets();
	void UnregisterToolsets();
	void BindMcpInstructions();
	void RemoveInstanceManifest();
	TSharedRef<SDockTab> SpawnCockpitTab(const FSpawnTabArgs& SpawnTabArgs);

	FDelegateHandle McpInstructionsHandle;
	FDelegateHandle PostEngineInitHandle;
	FDelegateHandle MapOpenedHandle;
	TWeakPtr<SInfHeartCockpitWidget> ActiveCockpitWidget;
	FString InstanceManifestPath;
	uint32 ActiveMcpPort = 0;
	bool bToolsetsRegistered = false;
};
