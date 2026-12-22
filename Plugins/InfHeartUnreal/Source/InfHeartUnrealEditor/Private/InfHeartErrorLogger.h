#pragma once

#include "CoreMinimal.h"

/**
 * Thread-safe, zero-latency global SLOPYDEV Agent Error & Resolution Logger.
 *
 * Appends structured JSONL records directly into:
 *   %LOCALAPPDATA%/SlopyDev/logs/agent_errors.jsonl
 *
 * And delegates nature-aware digest compilation, historical harvesting, and
 * solved/regression tracking to Content/Bridge/slopydev_error_log.py.
 */
class FSlopyDevErrorLogger
{
public:
	static FString GetPluginVersion() { return TEXT("2.4.0"); }

	/** Appends an error record directly to agent_errors.jsonl without spawning a subprocess. */
	static void LogError(
		const FString& Source,
		const FString& Message,
		const FString& Provider = TEXT(""),
		const FString& Model = TEXT(""),
		const FString& SessionId = TEXT(""),
		const FString& TurnId = TEXT(""),
		const FString& ToolName = TEXT(""),
		const FString& Detail = TEXT(""),
		const FString& ExplicitNature = TEXT(""));

	/** Appends a resolution signal (self_healed_tool, self_healed_compile, self_healed_turn, env_recovered). */
	static void LogResolution(
		const FString& ResolutionType,
		const FString& ScopeKey,
		const FString& Note = TEXT(""),
		const FString& Provider = TEXT(""),
		const FString& SigId = TEXT(""));

	/** Runs `slopydev_error_log.py digest` and returns deduplicated JSON summary. */
	static FString GetDigestJson(bool bIncludeMarkdown = false);

	/** Runs `slopydev_error_log.py harvest --compile` (if bHarvestHistory) or `digest --include-markdown`. */
	static FString CompileReportJson(bool bHarvestHistory = true);

	/** Marks a signature solved_in_code, ignored_noise, or reopens it, then returns refreshed digest JSON. */
	static FString UpdateResolutionJson(const FString& PayloadJson);

private:
	static FString GetLedgerPath();
	static void AppendRawJsonLine(const FString& JsonLine);
	static FString RunWorkerCommand(const TArray<FString>& Args, const FString& StdinPayload = TEXT(""));
};
