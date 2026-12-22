#pragma once

#include "CoreMinimal.h"
#include "Containers/Ticker.h"
#include "HAL/CriticalSection.h"
#include "Templates/UniquePtr.h"
#include "Dom/JsonObject.h"

class FInteractiveProcess;

struct FInfHeartGeminiDetection
{
	bool bFound = false;
	FString ProviderKind; // "antigravity" (agy acp - Google AI Ultra) or "gemini-cli" (gemini --acp)
	FString AgyExePath;
	FString NodeExePath;
	FString GeminiScriptPath;
	FString CliVersion;
	FString AuthSelectedType; // "oauth-personal", "gemini-api-key", "vertex-ai", "gateway", or ""
	bool bHasOAuthCreds = false;
	FString Problem;
};

struct FInfHeartImageAttachment
{
	FString MimeType = TEXT("image/png");
	FString Base64Data;
	FString Label;
};

/**
 * Native C++ Agent Client Protocol (ACP v1) Host for Google Gemini CLI (`gemini --acp`).
 * Spawns `node.exe <gemini-cli>/bundle/gemini.js --acp` inside UE 5.9's FInteractiveProcess
 * (with Windows Job Object descendant cleanup), auto-injects UE 5.9's live ModelContextProtocol
 * Streamable HTTP server into session/new, supports Google AI Ultra OAuth (`oauth-personal`),
 * multimodal base64 viewport screenshots, live model/mode switching, mid-turn cancel, and
 * reverse session/request_permission callbacks.
 */
class FInfHeartACPHost : public TSharedFromThis<FInfHeartACPHost>
{
public:
	DECLARE_DELEGATE_OneParam(FOnUiEventJson, const FString& /*EventJson*/);

	FInfHeartACPHost();
	~FInfHeartACPHost();

	/** Zero-cost local detection of Node.js, @google/gemini-cli, and ~/.gemini/settings.json auth mode. */
	static FInfHeartGeminiDetection DetectGeminiCli();

	/** Launches a visible PowerShell window running the official subscription login for the requested provider. */
	static bool LaunchProviderLoginTerminal(const FString& ProviderId);

	/** Launches a visible PowerShell window running Google AI Ultra login. */
	static bool LaunchInteractiveGoogleLoginTerminal();

	/** Returns JSON status of all 4 supported subscription CLIs (google, claude, chatgpt, grok). */
	static FString DetectAllProvidersJson(const FString& ActiveProvider);

	void SetUiEventCallback(FOnUiEventJson InCallback) { OnUiEvent = MoveTemp(InCallback); }

	/** Sets the active subscription provider ("google", "claude", "chatgpt", or "grok"). */
	void SetSelectedProvider(const FString& ProviderId);
	FString GetSelectedProvider() const { return SelectedProvider; }

	/** Name under which the current agent sees Unreal's tools. */
	FString GetMcpServerName() const;

	/** The mode the agent itself is told to use. Google's own Auto deletes files without asking, so for Google our Auto
	 *  runs its "default" mode: it asks us first, and the cockpit answers for safe steps and shows you the rest. */
	FString GetAgentMode(const FString& ModeId) const;

	/** Keeps showing "auto" in the mode menu while the agent reports the mode it was really given. */
	void ShowChosenMode(const TSharedRef<FJsonObject>& Payload) const;

	/** Starts ACP agent, runs initialize, and creates (or resumes via session/load) an ACP session wired to McpServerUrl. */
	bool Connect(const FString& McpServerUrl, const FString& WorkingDir, const FString& ResumeSessionId = TEXT(""));

	/** Cleanly cancels and shuts down the child Gemini CLI process (and job object descendants). */
	void Disconnect();

	bool IsConnected() const { return bInitialized && !SessionId.IsEmpty(); }
	/** True from launch until the first chat session opens or fails to open. */
	bool IsStarting() const;
	bool IsTurnActive() const { return bTurnInFlight; }
	FString GetSessionId() const { return SessionId; }
	FString GetCurrentModel() const { return CurrentModelId; }
	FString GetCurrentMode() const { return CurrentModeId; }
	FString GetPlanTierName() const { return PlanTierName; }
	FString GetProviderKind() const { return ActiveProviderKind; }
	FString GetCliVersion() const { return ActiveCliVersion; }

	/** Switches Gemini CLI authentication method (e.g. "oauth-personal" for Google AI Ultra). */
	void Authenticate(const FString& MethodId);

	/** Sends a multimodal prompt turn (context block + user text + optional base64 PNG viewport captures). */
	bool SendPrompt(
		const FString& ContextBlock,
		const FString& UserText,
		const TArray<FInfHeartImageAttachment>& Images);

	/** Cancels the currently active prompt turn via ACP session/cancel. */
	void CancelTurn();

	/** Live-switches the active Gemini model (e.g. "auto", "pro", "gemini-3.1-pro-preview", "gemini-2.5-pro"). */
	void SetModel(const FString& ModelId);

	/** Live-switches the ACP approval mode ("default", "autoEdit", "yolo", "plan", "auto", "accept-edits"). */
	void SetMode(const FString& ModeId);

	/** Live-switches an ACP configOption (e.g. configId="model", "thought_level", or "mode"). */
	void SetConfigOption(const FString& ConfigId, const FString& Value);

	/** Responds to a reverse session/request_permission RPC. */
	void RespondToPermission(const FString& RpcRequestId, const FString& OptionId, bool bCancelled = false);

	/** Responds to a reverse elicitation/create RPC form ("accept" or "cancel"). */
	void RespondToElicitation(const FString& RpcRequestId, const FString& Action, const FString& ContentJson);

	/** Emits a host-side Unreal Editor event (e.g. Live Coding compile finished) into the Cockpit UI. */
	void EmitExternalUiEvent(const FString& Type, const TSharedRef<FJsonObject>& Payload) { EmitUiEvent(Type, Payload); }

private:
	bool Tick(float DeltaTime);
	void ProcessStdoutBytes(const TArray<uint8>& Bytes);
	void HandleJsonRpcLine(const FString& Line);
	void HandleRpcResponse(int32 Id, const TSharedPtr<FJsonObject>& ResultObj, const TSharedPtr<FJsonObject>& ErrorObj);
	void HandleRpcNotification(const FString& Method, const TSharedPtr<FJsonObject>& Params);
	void HandleReverseRpcRequest(const TSharedPtr<FJsonValue>& IdVal, const FString& Method, const TSharedPtr<FJsonObject>& Params);

	int32 SendJsonRpcRequest(const FString& Method, const TSharedRef<FJsonObject>& Params, const FString& RequestKind);
	void SendJsonRpcNotification(const FString& Method, const TSharedRef<FJsonObject>& Params);
	void SendRawJsonLine(const TSharedRef<FJsonObject>& Obj);
	void EmitUiEvent(const FString& Type, const TSharedRef<FJsonObject>& Payload);
	void EmitSimpleStatus(const FString& State, const FString& Message);

	TUniquePtr<FInteractiveProcess> Process;
	FTSTicker::FDelegateHandle TickerHandle;
	FOnUiEventJson OnUiEvent;

	/** The Unreal connection handed to the agent: through the repairing relay where the agent supports it. */
	TArray<TSharedPtr<FJsonValue>> MakeMcpServers() const;

	FString ActiveMcpUrl;
	FString ActiveWorkingDir;
	FString PendingResumeSessionId;
	FString SelectedProvider = TEXT("google"); // "google" | "claude" | "chatgpt" | "grok"
	FString ActiveProviderKind;
	FString ActiveCliVersion;
	FString PlanTierName;
	FString SessionId;
	FString CurrentModelId = TEXT("gemini-4-neon-high");
	FString CurrentModeId = TEXT("auto");

	bool bInitialized = false;
	bool bTurnInFlight = false;
	bool bHadErrorInTurn = false;
	bool bTurnCancelled = false;
	bool bHadEnvErrorForProvider = false;
	FString CurrentTurnId;
	TSet<FString> FailedToolsInSession;
	int32 NextRpcId = 1;

	TMap<int32, FString> PendingRequests; // RpcId -> RequestKind ("initialize", "session/new", "session/load", "session/prompt", etc.)
	TMap<FString, TSharedPtr<FJsonValue>> PendingPermissionRpcIds; // Stringified RpcId -> raw JSON ID value
	TMap<FString, TSharedPtr<FJsonValue>> PendingElicitationRpcIds; // Stringified RpcId -> raw JSON ID value

	TArray<uint8> StdoutLineBuffer;
	mutable FCriticalSection StderrMutex;
	TArray<FString> RecentStderrLines;
};
