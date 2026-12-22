#pragma once

#include "CoreMinimal.h"
#include "UObject/Object.h"
#include "InfHeartCockpitBridge.generated.h"

class FInfHeartACPHost;

/**
 * UObject bound directly into SWebBrowser as `window.ue.infheartos`.
 * Remember UE CEF rule: all UFUNCTION names are exposed in JavaScript as ALL-LOWERCASE
 * (e.g. `window.ue.infheartos.getenvironmentjson()`).
 */
UCLASS()
class UInfHeartCockpitBridge : public UObject
{
	GENERATED_BODY()

public:
	void Initialize(const TSharedRef<FInfHeartACPHost>& InHost);
	void Shutdown();

	UFUNCTION()
	FString GetEnvironmentJson();

	UFUNCTION()
	bool ConnectGemini();

	UFUNCTION()
	bool RestartGemini();

	UFUNCTION()
	bool ResumeSession(const FString& SessionId);

	UFUNCTION()
	bool SwitchToGoogleUltra();

	UFUNCTION()
	bool LaunchGoogleLoginTerminal();

	UFUNCTION()
	bool SetProvider(const FString& ProviderId);

	UFUNCTION()
	FString GetProvidersJson();

	UFUNCTION()
	bool LaunchProviderLogin(const FString& ProviderId);

	UFUNCTION()
	bool SendPromptJson(const FString& PromptPayloadJson);

	UFUNCTION()
	void CancelTurn();

	UFUNCTION()
	void SetModel(const FString& ModelId);

	UFUNCTION()
	void SetMode(const FString& ModeId);

	UFUNCTION()
	void SetConfigOption(const FString& ConfigId, const FString& Value);

	UFUNCTION()
	void RespondPermission(const FString& RequestId, const FString& OptionId, bool bCancelled);

	UFUNCTION()
	void RespondElicitation(const FString& RequestId, const FString& Action, const FString& ContentJson);

	UFUNCTION()
	FString GetSceneSnapshotJson();

	UFUNCTION()
	FString GetDiagnosticsJson();

	UFUNCTION()
	FString GetRecentLogsJson(const FString& MinVerbosity);

	UFUNCTION()
	void ClearDiagnostics();

	UFUNCTION()
	FString GetToolsetsSummaryJson();

	UFUNCTION()
	FString GetMemoryJson();

	UFUNCTION()
	FString SaveMemoryEntry(const FString& Key, const FString& Value, const FString& Scope, const FString& Category);

	UFUNCTION()
	FString DeleteMemoryEntry(const FString& Key, const FString& Scope);

	UFUNCTION()
	FString CaptureViewportDataUrl();

	UFUNCTION()
	FString ReadLocalImageDataUrl(const FString& FilePath);

	UFUNCTION()
	FString FocusActorOrAsset(const FString& TargetPathOrLabel);

	UFUNCTION()
	int32 GetUndoQueueDepth();

	UFUNCTION()
	int32 UndoEditorTransactions(int32 Steps);

	UFUNCTION()
	FString ListSessionsJson();

	UFUNCTION()
	bool SaveSessionJson(const FString& SessionId, const FString& Title, const FString& TranscriptJson);

	UFUNCTION()
	FString LoadSessionJson(const FString& SessionId);

	UFUNCTION()
	bool DeleteSession(const FString& SessionId);

	UFUNCTION()
	FString SearchContextMentionsJson(const FString& Query);

	UFUNCTION()
	FString GetSceneOutlinerJson(const FString& Filter);

	UFUNCTION()
	FString CaptureActorFourAngleJson(const FString& ActorLabel);

	UFUNCTION()
	FString GetLiveCodingStatusJson();

	UFUNCTION()
	FString TriggerLiveCodingCompile();

	UFUNCTION()
	void ShowLiveCodingConsole();

	UFUNCTION()
	FString GetTripoStatusJson();

	UFUNCTION()
	FString SaveTripoApiKey(const FString& ApiKey, const FString& Region);

	UFUNCTION()
	FString ClearTripoApiKey();

	UFUNCTION()
	FString SwitchTripoProfile(const FString& ProfileName);

	UFUNCTION()
	bool LaunchTripoLoginTerminal();

	UFUNCTION()
	FString StartTripoGenerateJson(const FString& RequestJson);

	UFUNCTION()
	FString RunMeshCleanupAndLodsJson(const FString& RequestJson);

	UFUNCTION()
	FString GetDirect3DStatusJson();

	UFUNCTION()
	FString SaveDirect3DConfigJson(const FString& ConfigJson);

	UFUNCTION()
	FString StartDirect3DGenerateJson(const FString& RequestJson);

	UFUNCTION()
	FString GetDirect3DJobsJson();

	/** The "Smart free 3D" switch: agents reuse, build or use Direct3D, and never a paid service. */
	UFUNCTION()
	bool GetAlwaysDirect3D();

	UFUNCTION()
	bool SetAlwaysDirect3D(bool bAlways);

	/** The "Run on Google Colab" checkbox: Direct3D jobs then use the user's Colab compute units. */
	UFUNCTION()
	bool GetColabInPipeline();

	UFUNCTION()
	bool SetColabInPipeline(bool bEnabled);

	UFUNCTION()
	bool LaunchColabLoginTerminal();

	UFUNCTION()
	FString CancelDirect3DJobJson(const FString& JobId);

	UFUNCTION()
	FString GetErrorLogDigestJson();

	UFUNCTION()
	FString CompileErrorReportJson(bool bHarvestHistory);

	UFUNCTION()
	FString MarkErrorSolvedJson(const FString& PayloadJson);

	UFUNCTION()
	FString ReportUiErrorJson(const FString& PayloadJson);

private:
	FString BuildContextBlock(
		const FString& RoleSystemPrompt,
		bool bIncludeSnapshot,
		bool bIncludeLogs,
		const TArray<FString>& DroppedAssets);

	TSharedPtr<FInfHeartACPHost> AcpHost;
	FDelegateHandle LiveCodingFinishedHandle;
	bool bHadLiveCodingFailure = false;
};
