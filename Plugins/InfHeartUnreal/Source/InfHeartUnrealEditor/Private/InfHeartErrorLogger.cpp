#include "InfHeartErrorLogger.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"

#include "Interfaces/IPluginManager.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "Misc/App.h"
#include "Misc/DateTime.h"
#include "Misc/FileHelper.h"
#include "Misc/Guid.h"
#include "Misc/Paths.h"
#include "Misc/ScopeLock.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformMisc.h"
#include "HAL/PlatformProcess.h"

namespace
{
	FCriticalSection GErrorLogMutex;

	FString FindPythonForErrorLog()
	{
		TArray<FString> Candidates;
		const FString PathEnv = FPlatformMisc::GetEnvironmentVariable(TEXT("PATH"));
		TArray<FString> PathDirs;
		PathEnv.ParseIntoArray(PathDirs, TEXT(";"), true);
		for (const FString& Dir : PathDirs)
		{
			const FString Cand = FPaths::Combine(Dir, TEXT("python.exe"));
			if (FPaths::FileExists(Cand))
			{
				Candidates.Add(Cand);
				break;
			}
		}
		Candidates.Add(FPaths::Combine(FPaths::EngineDir(), TEXT("Binaries/ThirdParty/Python3/3.13/Win64/python.exe")));
		Candidates.Add(FPaths::Combine(FPaths::EngineDir(), TEXT("Binaries/ThirdParty/Python3/Win64/python.exe")));
		Candidates.Add(TEXT("C:/Program Files/Python312/python.exe"));
		Candidates.Add(TEXT("C:/Program Files/Python311/python.exe"));
		Candidates.Add(TEXT("C:/Program Files/Python39/python.exe"));

		for (const FString& C : Candidates)
		{
			if (FPaths::FileExists(C))
			{
				return FPaths::ConvertRelativePathToFull(C);
			}
		}
		return TEXT("python");
	}

	FString FindErrorLogScript()
	{
		if (TSharedPtr<IPlugin> Plugin = IPluginManager::Get().FindPlugin(TEXT("InfHeartUnreal")))
		{
			const FString P = FPaths::ConvertRelativePathToFull(
				FPaths::Combine(Plugin->GetContentDir(), TEXT("Bridge"), TEXT("slopydev_error_log.py")));
			if (FPaths::FileExists(P))
			{
				return P;
			}
		}
		return FString();
	}

	FString QuoteArg(const FString& Arg)
	{
		FString Esc = Arg;
		Esc.ReplaceInline(TEXT("\""), TEXT("\\\""));
		return FString::Printf(TEXT("\"%s\""), *Esc);
	}
}

FString FSlopyDevErrorLogger::GetLedgerPath()
{
	FString Base = FPlatformMisc::GetEnvironmentVariable(TEXT("LOCALAPPDATA"));
	if (Base.IsEmpty())
	{
		Base = FPaths::ProjectSavedDir();
	}
	const FString Dir = FPaths::Combine(Base, TEXT("SlopyDev"), TEXT("logs"));
	IFileManager::Get().MakeDirectory(*Dir, true);
	return FPaths::Combine(Dir, TEXT("agent_errors.jsonl"));
}

void FSlopyDevErrorLogger::AppendRawJsonLine(const FString& JsonLine)
{
	if (JsonLine.IsEmpty())
	{
		return;
	}
	FScopeLock Lock(&GErrorLogMutex);
	const FString Path = GetLedgerPath();
	const FString WithNewline = JsonLine + TEXT("\n");
	FFileHelper::SaveStringToFile(
		WithNewline,
		*Path,
		FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM,
		&IFileManager::Get(),
		FILEWRITE_Append);
}

void FSlopyDevErrorLogger::LogError(
	const FString& Source,
	const FString& Message,
	const FString& Provider,
	const FString& Model,
	const FString& SessionId,
	const FString& TurnId,
	const FString& ToolName,
	const FString& Detail,
	const FString& ExplicitNature)
{
	const FString TrimmedMsg = Message.TrimStartAndEnd();
	if (TrimmedMsg.IsEmpty())
	{
		return;
	}

	TSharedRef<FJsonObject> Ev = MakeShared<FJsonObject>();
	Ev->SetStringField(TEXT("id"), FString::Printf(TEXT("ev_%s"), *FGuid::NewGuid().ToString(EGuidFormats::Digits).Left(12)));
	Ev->SetStringField(TEXT("ts"), FDateTime::UtcNow().ToIso8601());
	Ev->SetStringField(TEXT("kind"), TEXT("error"));
	Ev->SetStringField(TEXT("source"), Source.IsEmpty() ? TEXT("ue_plugin") : Source);
	if (!ExplicitNature.IsEmpty())
	{
		Ev->SetStringField(TEXT("nature"), ExplicitNature);
	}
	Ev->SetStringField(TEXT("provider"), Provider.IsEmpty() ? TEXT("ue59") : Provider);
	if (!Model.IsEmpty())
	{
		Ev->SetStringField(TEXT("model"), Model.Left(120));
	}
	Ev->SetStringField(TEXT("project"), FApp::GetProjectName());
	Ev->SetStringField(TEXT("plugin_version"), GetPluginVersion());
	if (!SessionId.IsEmpty())
	{
		Ev->SetStringField(TEXT("session_id"), SessionId);
	}
	if (!TurnId.IsEmpty())
	{
		Ev->SetStringField(TEXT("turn_id"), TurnId);
	}
	if (!ToolName.IsEmpty())
	{
		Ev->SetStringField(TEXT("tool_name"), ToolName.Left(160));
	}
	Ev->SetStringField(TEXT("message"), TrimmedMsg.Left(1500));
	if (!Detail.IsEmpty())
	{
		Ev->SetStringField(TEXT("detail"), Detail.Left(1500));
	}
	Ev->SetBoolField(TEXT("resolved_in_turn"), false);

	AppendRawJsonLine(InfHeartHelpers::SerializeJsonObject(Ev, false));
}

void FSlopyDevErrorLogger::LogResolution(
	const FString& ResolutionType,
	const FString& ScopeKey,
	const FString& Note,
	const FString& Provider,
	const FString& SigId)
{
	TSharedRef<FJsonObject> Ev = MakeShared<FJsonObject>();
	Ev->SetStringField(TEXT("id"), FString::Printf(TEXT("res_%s"), *FGuid::NewGuid().ToString(EGuidFormats::Digits).Left(12)));
	Ev->SetStringField(TEXT("ts"), FDateTime::UtcNow().ToIso8601());
	Ev->SetStringField(TEXT("kind"), TEXT("resolution"));
	Ev->SetStringField(TEXT("resolution_type"), ResolutionType);
	Ev->SetStringField(TEXT("scope_key"), ScopeKey);
	Ev->SetStringField(TEXT("project"), FApp::GetProjectName());
	Ev->SetStringField(TEXT("plugin_version"), GetPluginVersion());
	if (!Provider.IsEmpty())
	{
		Ev->SetStringField(TEXT("provider"), Provider);
	}
	if (!SigId.IsEmpty())
	{
		Ev->SetStringField(TEXT("sig_id"), SigId);
	}
	if (!Note.IsEmpty())
	{
		Ev->SetStringField(TEXT("note"), Note.Left(500));
	}

	AppendRawJsonLine(InfHeartHelpers::SerializeJsonObject(Ev, false));
}

FString FSlopyDevErrorLogger::RunWorkerCommand(const TArray<FString>& Args, const FString& StdinPayload)
{
	const FString Script = FindErrorLogScript();
	if (Script.IsEmpty())
	{
		return TEXT("{\"ok\":false,\"error\":\"Content/Bridge/slopydev_error_log.py is missing.\"}");
	}
	const FString PythonExe = FindPythonForErrorLog();

	FString CmdParams = QuoteArg(Script);
	for (const FString& A : Args)
	{
		CmdParams += TEXT(" ");
		CmdParams += QuoteArg(A);
	}

	void* ReadPipe = nullptr;
	void* WritePipe = nullptr;
	FPlatformProcess::CreatePipe(ReadPipe, WritePipe);

	void* StdinRead = nullptr;
	void* StdinWrite = nullptr;
	if (!StdinPayload.IsEmpty())
	{
		FPlatformProcess::CreatePipe(StdinRead, StdinWrite, true);
	}

	FProcHandle Proc = FPlatformProcess::CreateProc(
		*PythonExe,
		*CmdParams,
		false,
		true,
		true,
		nullptr,
		0,
		*FPaths::GetPath(Script),
		WritePipe,
		StdinRead);

	if (!Proc.IsValid())
	{
		FPlatformProcess::ClosePipe(ReadPipe, WritePipe);
		if (StdinRead || StdinWrite) FPlatformProcess::ClosePipe(StdinRead, StdinWrite);
		return TEXT("{\"ok\":false,\"error\":\"Failed to launch Python for slopydev_error_log.py.\"}");
	}

	if (StdinWrite && !StdinPayload.IsEmpty())
	{
		FPlatformProcess::WritePipe(StdinWrite, StdinPayload);
		FPlatformProcess::ClosePipe(nullptr, StdinWrite);
		StdinWrite = nullptr;
	}

	FString Output;
	const double StartTime = FPlatformTime::Seconds();
	while (FPlatformProcess::IsProcRunning(Proc))
	{
		Output += FPlatformProcess::ReadPipe(ReadPipe);
		if (FPlatformTime::Seconds() - StartTime > 25.0)
		{
			FPlatformProcess::TerminateProc(Proc, true);
			break;
		}
		FPlatformProcess::Sleep(0.02f);
	}
	Output += FPlatformProcess::ReadPipe(ReadPipe);

	FPlatformProcess::CloseProc(Proc);
	FPlatformProcess::ClosePipe(ReadPipe, WritePipe);
	if (StdinRead || StdinWrite) FPlatformProcess::ClosePipe(StdinRead, StdinWrite);

	// Return last JSON object line
	TArray<FString> Lines;
	Output.ParseIntoArrayLines(Lines, true);
	for (int32 i = Lines.Num() - 1; i >= 0; --i)
	{
		const FString Trimmed = Lines[i].TrimStartAndEnd();
		if (Trimmed.StartsWith(TEXT("{")) && Trimmed.EndsWith(TEXT("}")))
		{
			return Trimmed;
		}
	}
	TSharedRef<FJsonObject> ErrObj = MakeShared<FJsonObject>();
	ErrObj->SetBoolField(TEXT("ok"), false);
	ErrObj->SetStringField(TEXT("error"), Output.Left(500));
	return InfHeartHelpers::SerializeJsonObject(ErrObj, false);
}

FString FSlopyDevErrorLogger::GetDigestJson(bool bIncludeMarkdown)
{
	TArray<FString> Args;
	Args.Add(TEXT("digest"));
	if (bIncludeMarkdown)
	{
		Args.Add(TEXT("--include-markdown"));
	}
	return RunWorkerCommand(Args);
}

FString FSlopyDevErrorLogger::CompileReportJson(bool bHarvestHistory)
{
	TArray<FString> Args;
	if (bHarvestHistory)
	{
		Args.Add(TEXT("harvest"));
		Args.Add(TEXT("--compile"));
		const FString ProjDir = FPaths::ConvertRelativePathToFull(FPaths::ProjectDir());
		if (!ProjDir.IsEmpty())
		{
			Args.Add(TEXT("--project-dir"));
			Args.Add(ProjDir);
		}
	}
	else
	{
		Args.Add(TEXT("digest"));
		Args.Add(TEXT("--include-markdown"));
	}
	return RunWorkerCommand(Args);
}

FString FSlopyDevErrorLogger::UpdateResolutionJson(const FString& PayloadJson)
{
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(PayloadJson);
	TSharedPtr<FJsonObject> Obj;
	if (!FJsonSerializer::Deserialize(Reader, Obj) || !Obj.IsValid())
	{
		return TEXT("{\"ok\":false,\"error\":\"Invalid resolution payload JSON.\"}");
	}

	FString SigId, Action = TEXT("solved"), Note, FixedIn = GetPluginVersion();
	Obj->TryGetStringField(TEXT("sigId"), SigId);
	Obj->TryGetStringField(TEXT("action"), Action);
	Obj->TryGetStringField(TEXT("note"), Note);
	Obj->TryGetStringField(TEXT("fixedIn"), FixedIn);

	if (SigId.IsEmpty())
	{
		return TEXT("{\"ok\":false,\"error\":\"Missing sigId.\"}");
	}

	TArray<FString> Args;
	if (Action.Equals(TEXT("reopen"), ESearchCase::IgnoreCase))
	{
		Args.Add(TEXT("reopen"));
		Args.Add(TEXT("--sig"));
		Args.Add(SigId);
	}
	else
	{
		Args.Add(TEXT("mark-solved"));
		Args.Add(TEXT("--sig"));
		Args.Add(SigId);
		Args.Add(TEXT("--note"));
		Args.Add(Note.IsEmpty() ? TEXT("Marked solved in SLOPYDEV UI") : Note);
		Args.Add(TEXT("--fixed-in"));
		Args.Add(FixedIn);
		Args.Add(TEXT("--status"));
		Args.Add(Action.Equals(TEXT("ignore"), ESearchCase::IgnoreCase) ? TEXT("ignored_noise") : TEXT("solved_in_code"));
	}

	const FString Res = RunWorkerCommand(Args);
	// Return fresh digest right away so UI updates in 1 round-trip
	return GetDigestJson(false);
}
