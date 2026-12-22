#include "InfHeartDiagnosticsToolset.h"
#include "InfHeartDiagnosticsCapture.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"

#include "Editor.h"
#include "Engine/World.h"
#include "Engine/Blueprint.h"
#include "UObject/UObjectIterator.h"
#include "ShaderCompiler.h"
#include "HAL/PlatformMemory.h"
#include "HAL/PlatformMisc.h"
#include "HAL/FileManager.h"
#include "Misc/Paths.h"
#include "Misc/FileHelper.h"
#include "Misc/DateTime.h"
#include "ToolsetRegistry/RaiseScriptError.h"

namespace
{
	FString GetMemoryFilePath(const FString& Scope)
	{
		if (Scope.Equals(TEXT("user"), ESearchCase::IgnoreCase))
		{
			const FString LocalAppData = FPlatformMisc::GetEnvironmentVariable(TEXT("LOCALAPPDATA"));
			const FString Base = LocalAppData.IsEmpty() ? FPaths::ProjectSavedDir() : LocalAppData;
			return FPaths::Combine(Base, TEXT("InfHeartUnreal"), TEXT("user_memory.json"));
		}
		return FPaths::Combine(FPaths::ProjectDir(), TEXT(".infheart"), TEXT("memory.json"));
	}

	TSharedRef<FJsonObject> LoadMemoryJson(const FString& FilePath)
	{
		FString Content;
		if (FFileHelper::LoadFileToString(Content, *FilePath))
		{
			TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Content);
			TSharedPtr<FJsonObject> Parsed;
			if (FJsonSerializer::Deserialize(Reader, Parsed) && Parsed.IsValid())
			{
				return Parsed.ToSharedRef();
			}
		}
		TSharedRef<FJsonObject> Empty = MakeShared<FJsonObject>();
		Empty->SetObjectField(TEXT("entries"), MakeShared<FJsonObject>());
		return Empty;
	}

	bool SaveMemoryJson(const FString& FilePath, const TSharedRef<FJsonObject>& Obj)
	{
		IFileManager::Get().MakeDirectory(*FPaths::GetPath(FilePath), true);
		return FFileHelper::SaveStringToFile(
			InfHeartHelpers::SerializeJsonObject(Obj, true),
			*FilePath,
			FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
	}
}

FString UInfHeartDiagnosticsToolset::GetRecentLogs(
	const FString& MinVerbosity,
	const FString& CategoryFilter,
	int32 MaxEntries)
{
	TArray<FInfHeartLogEntry> Entries =
		FInfHeartDiagnosticsCapture::Get().GetRecentEntries(MinVerbosity, CategoryFilter, MaxEntries);

	TArray<TSharedPtr<FJsonValue>> Arr;
	for (const FInfHeartLogEntry& E : Entries)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetStringField(TEXT("timestamp"), E.Timestamp);
		Obj->SetStringField(TEXT("category"), E.Category);
		Obj->SetStringField(TEXT("verbosity"), E.Verbosity);
		Obj->SetStringField(TEXT("message"), E.Message);
		Arr.Add(MakeShared<FJsonValueObject>(Obj));
	}

	int32 TotalErr = 0, TotalWarn = 0;
	FInfHeartDiagnosticsCapture::Get().GetCounts(TotalErr, TotalWarn);

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetNumberField(TEXT("total_errors_since_boot"), TotalErr);
	Root->SetNumberField(TEXT("total_warnings_since_boot"), TotalWarn);
	Root->SetNumberField(TEXT("returned_count"), Arr.Num());
	Root->SetArrayField(TEXT("entries"), Arr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartDiagnosticsToolset::GetEditorDiagnostics()
{
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();

	// Scan loaded Blueprints for compile errors or warnings
	TArray<TSharedPtr<FJsonValue>> BrokenBPs;
	TArray<TSharedPtr<FJsonValue>> WarningBPs;
	int32 TotalLoadedBPs = 0;

	for (TObjectIterator<UBlueprint> It; It; ++It)
	{
		UBlueprint* BP = *It;
		if (!IsValid(BP) || BP->HasAnyFlags(RF_Transient)) continue;
		if (!BP->GetPathName().StartsWith(TEXT("/Game/"))) continue;
		++TotalLoadedBPs;

		if (BP->Status == BS_Error)
		{
			BrokenBPs.Add(MakeShared<FJsonValueString>(BP->GetPathName()));
		}
		else if (BP->Status == BS_UpToDateWithWarnings)
		{
			WarningBPs.Add(MakeShared<FJsonValueString>(BP->GetPathName()));
		}
	}

	Root->SetNumberField(TEXT("loaded_game_blueprints"), TotalLoadedBPs);
	Root->SetArrayField(TEXT("blueprints_with_errors"), BrokenBPs);
	Root->SetArrayField(TEXT("blueprints_with_warnings"), WarningBPs);

	// Shader compiler status
	const int32 ShadersRemaining = GShaderCompilingManager ? GShaderCompilingManager->GetNumRemainingJobs() : 0;
	Root->SetNumberField(TEXT("shaders_compiling_remaining"), ShadersRemaining);

	// PIE state
	Root->SetBoolField(TEXT("pie_running"), GEditor && GEditor->PlayWorld != nullptr);

	// Memory stats
	const FPlatformMemoryStats Mem = FPlatformMemory::GetStats();
	TSharedRef<FJsonObject> MemObj = MakeShared<FJsonObject>();
	MemObj->SetNumberField(TEXT("used_physical_mb"), static_cast<double>(Mem.UsedPhysical) / (1024.0 * 1024.0));
	MemObj->SetNumberField(TEXT("available_physical_mb"), static_cast<double>(Mem.AvailablePhysical) / (1024.0 * 1024.0));
	Root->SetObjectField(TEXT("memory"), MemObj);

	// Log counts
	int32 TotalErr = 0, TotalWarn = 0;
	FInfHeartDiagnosticsCapture::Get().GetCounts(TotalErr, TotalWarn);
	Root->SetNumberField(TEXT("log_errors"), TotalErr);
	Root->SetNumberField(TEXT("log_warnings"), TotalWarn);

	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartDiagnosticsToolset::RunMapCheck()
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World || !GEditor)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	// Execute Unreal's built-in MAP CHECK command and read any captured MapCheck entries
	GEditor->Exec(World, TEXT("MAP CHECK"));

	TArray<FInfHeartLogEntry> MapEntries =
		FInfHeartDiagnosticsCapture::Get().GetRecentEntries(TEXT("Warning"), TEXT("MapCheck"), 80);

	TArray<TSharedPtr<FJsonValue>> IssuesArr;
	for (const FInfHeartLogEntry& E : MapEntries)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetStringField(TEXT("verbosity"), E.Verbosity);
		Obj->SetStringField(TEXT("message"), E.Message);
		Obj->SetStringField(TEXT("timestamp"), E.Timestamp);
		IssuesArr.Add(MakeShared<FJsonValueObject>(Obj));
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("map_name"), World->GetMapName());
	Root->SetNumberField(TEXT("issue_count"), IssuesArr.Num());
	Root->SetArrayField(TEXT("issues"), IssuesArr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartDiagnosticsToolset::ReadProjectMemory()
{
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();

	const FString ProjectFile = GetMemoryFilePath(TEXT("project"));
	const FString UserFile = GetMemoryFilePath(TEXT("user"));

	Root->SetStringField(TEXT("project_memory_file"), ProjectFile);
	Root->SetObjectField(TEXT("project"), LoadMemoryJson(ProjectFile));
	Root->SetObjectField(TEXT("user"), LoadMemoryJson(UserFile));

	// Also read up to 4000 chars of project-root GEMINI.md if present (InfHeartOS AGENTS.md pattern!)
	const FString GeminiMdPath = FPaths::Combine(FPaths::ProjectDir(), TEXT("GEMINI.md"));
	FString GeminiMdContent;
	if (FFileHelper::LoadFileToString(GeminiMdContent, *GeminiMdPath))
	{
		Root->SetStringField(TEXT("project_gemini_md"), GeminiMdContent.Left(4000));
	}

	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartDiagnosticsToolset::SaveProjectMemory(
	const FString& Key,
	const FString& Value,
	const FString& Scope,
	const FString& Category)
{
	if (Key.IsEmpty() || Value.IsEmpty())
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("Key and Value cannot be empty."));
		return TEXT("{}");
	}

	const FString FilePath = GetMemoryFilePath(Scope);
	TSharedRef<FJsonObject> Doc = LoadMemoryJson(FilePath);
	TSharedPtr<FJsonObject> Entries = Doc->HasTypedField<EJson::Object>(TEXT("entries"))
		? Doc->GetObjectField(TEXT("entries"))
		: MakeShared<FJsonObject>();

	TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
	Entry->SetStringField(TEXT("value"), Value);
	Entry->SetStringField(TEXT("category"), Category.IsEmpty() ? TEXT("general") : Category);
	Entry->SetStringField(TEXT("updated_at"), FDateTime::Now().ToIso8601());
	Entries->SetObjectField(Key, Entry);
	Doc->SetObjectField(TEXT("entries"), Entries);

	const bool bSaved = SaveMemoryJson(FilePath, Doc);
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), bSaved);
	Root->SetStringField(TEXT("file"), FilePath);
	Root->SetStringField(TEXT("key"), Key);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartDiagnosticsToolset::DeleteProjectMemory(const FString& Key, const FString& Scope)
{
	const FString FilePath = GetMemoryFilePath(Scope);
	TSharedRef<FJsonObject> Doc = LoadMemoryJson(FilePath);
	bool bRemoved = false;
	if (Doc->HasTypedField<EJson::Object>(TEXT("entries")))
	{
		TSharedPtr<FJsonObject> Entries = Doc->GetObjectField(TEXT("entries"));
		if (Entries->HasField(Key))
		{
			Entries->RemoveField(Key);
			bRemoved = SaveMemoryJson(FilePath, Doc);
		}
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("removed"), bRemoved);
	Root->SetStringField(TEXT("key"), Key);
	return InfHeartHelpers::SerializeJsonObject(Root);
}
