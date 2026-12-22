#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "InfHeartDiagnosticsToolset.generated.h"

/**
 * Real-time Unreal Engine 5.9 Diagnostics, Output Log Ring Buffer, Blueprint Error Scanner,
 * MapCheck Runner, and 3-Layer InfHeartOS Persistent Memory (Project .infheart/memory.json + User Memory + GEMINI.md).
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartDiagnosticsToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Queries the live Output Log ring buffer captured since editor startup.
	 * @param MinVerbosity Minimum severity: "Error", "Warning", "Display", or "Log" (default "Warning").
	 * @param CategoryFilter Optional log category substring (e.g. "Blueprint", "PIE", "Python", "Shader").
	 * @param MaxEntries Maximum entries to return (1-250, default 50).
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartDiagnostics")
	static FString GetRecentLogs(
		const FString& MinVerbosity = TEXT("Warning"),
		const FString& CategoryFilter = TEXT(""),
		int32 MaxEntries = 50);

	/**
	 * Returns comprehensive live editor health diagnostics:
	 * loaded Blueprints with compile errors/warnings, Shader compiling queue count, PIE status,
	 * recent Output Log error/warning totals, and physical memory usage.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartDiagnostics")
	static FString GetEditorDiagnostics();

	/**
	 * Runs Unreal's Map Check on the current editor world and returns any captured MapCheck warnings/errors.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartDiagnostics")
	static FString RunMapCheck();

	/**
	 * Reads InfHeartOS persistent memory across all 3 layers:
	 * 1) Project memory (<ProjectDir>/.infheart/memory.json)
	 * 2) User global memory (%LOCALAPPDATA%/InfHeartUnreal/user_memory.json)
	 * 3) Project GEMINI.md excerpt (if present)
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartMemory")
	static FString ReadProjectMemory();

	/**
	 * Saves or updates a durable memory entry in either "project" (.infheart/memory.json) or "user" scope.
	 * @param Key Short unique identifier (e.g. "naming_convention", "lighting_mood").
	 * @param Value Concise factual preference, architecture rule, or project constraint.
	 * @param Scope "project" (default, git-friendly) or "user" (cross-project).
	 * @param Category Optional grouping tag (e.g. "architecture", "art", "gameplay", "workflow").
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartMemory")
	static FString SaveProjectMemory(
		const FString& Key,
		const FString& Value,
		const FString& Scope = TEXT("project"),
		const FString& Category = TEXT("general"));

	/**
	 * Deletes a memory entry by key from "project" or "user" scope.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartMemory")
	static FString DeleteProjectMemory(
		const FString& Key,
		const FString& Scope = TEXT("project"));
};
