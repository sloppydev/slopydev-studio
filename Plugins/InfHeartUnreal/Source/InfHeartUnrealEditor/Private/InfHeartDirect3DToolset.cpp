#include "InfHeartDirect3DToolset.h"
#include "InfHeartTripoToolset.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartErrorLogger.h"
#include "InfHeartLog.h"

#include "Async/Async.h"
#include "Containers/Ticker.h"
#include "Interfaces/IPluginManager.h"
#include "HAL/PlatformProcess.h"
#include "HAL/PlatformMisc.h"
#include "HAL/FileManager.h"
#include "HAL/CriticalSection.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Misc/Guid.h"
#include "Misc/Base64.h"
#include "Misc/DateTime.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonReader.h"

#include <initializer_list>

namespace
{
	constexpr int32 MaxRememberedDirect3DJobs = 24;
	constexpr int32 UseSavedPolycount = -1;
	const TCHAR* const Direct3DProviderId = TEXT("local_comfyui_direct3d");

	struct FDirect3DImportOptions
	{
		FString AssetName;
		FString DestinationFolder;
		bool bAutoWirePbr = true;
		bool bRunGeometryCleanup = true;
		int32 TargetPolycount = UseSavedPolycount;
		bool bUniformRemesh = false;
		FString LodTrianglePercents;
		bool bGenerateCollision = true;
	};

	struct FSlopyDevDirect3DJob
	{
		FString JobId;
		FString RequestKey;
		FString Mode;
		FString AssetName;
		/** The sculpt prompt. This is the id a job is resumed by. */
		FString PromptId;
		/** The prompt ComfyUI is working on now: the sculpt, then the texture pass. */
		FString ActivePromptId;
		FString Status = TEXT("queued");
		FString Stage = TEXT("Starting local ComfyUI Direct3D-V3 1.1 job...");
		int32 Progress = 1;
		FString Error;
		FString StartedAt;
		FString UpdatedAt;
		bool bFinished = false;
		bool bSucceeded = false;
		bool bResumable = false;
		bool bCancelRequested = false;
		/** What the worker made and, once imported, the Unreal report. Replaced whole, never changed in place. */
		TSharedPtr<FJsonObject> Result;
	};

	FCriticalSection GDirect3DJobsMutex;
	TMap<FString, FSlopyDevDirect3DJob> GDirect3DJobs;
	TArray<FString> GDirect3DJobOrder;
	TFunction<void(const FString&, const TSharedRef<FJsonObject>&)> GDirect3DUiSink;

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

	FString FindDirect3DPythonExe()
	{
		const FString PathPy = FindFileInPath(TEXT("python.exe"));
		if (!PathPy.IsEmpty() && !PathPy.Contains(TEXT("WindowsApps")))
		{
			return FPaths::ConvertRelativePathToFull(PathPy);
		}
		const FString EnginePy313 = FPaths::ConvertRelativePathToFull(
			FPaths::Combine(FPaths::EngineDir(), TEXT("Binaries"), TEXT("ThirdParty"), TEXT("Python3"), TEXT("3.13"), TEXT("Win64"), TEXT("python.exe")));
		if (FPaths::FileExists(EnginePy313))
		{
			return EnginePy313;
		}
		const FString EnginePy = FPaths::ConvertRelativePathToFull(
			FPaths::Combine(FPaths::EngineDir(), TEXT("Binaries"), TEXT("ThirdParty"), TEXT("Python3"), TEXT("Win64"), TEXT("python.exe")));
		if (FPaths::FileExists(EnginePy))
		{
			return EnginePy;
		}
		return PathPy.IsEmpty() ? TEXT("python.exe") : FPaths::ConvertRelativePathToFull(PathPy);
	}

	FString FindDirect3DWorkerScript()
	{
		if (TSharedPtr<IPlugin> Plugin = IPluginManager::Get().FindPlugin(TEXT("InfHeartUnreal")))
		{
			const FString Bundled = FPaths::ConvertRelativePathToFull(
				FPaths::Combine(Plugin->GetContentDir(), TEXT("Bridge"), TEXT("slopydev_comfyui_direct3d_worker.py")));
			if (FPaths::FileExists(Bundled))
			{
				return Bundled;
			}
		}
		return FString();
	}

	FString QuoteArg(const FString& Arg)
	{
		FString Escaped = Arg.Replace(TEXT("\""), TEXT("\\\""));
		if (Escaped.IsEmpty() || Escaped.Contains(TEXT(" ")) || Escaped.Contains(TEXT("\t")) || Escaped.Contains(TEXT("\"")))
		{
			return TEXT("\"") + Escaped + TEXT("\"");
		}
		return Escaped;
	}

	FString MakeErrJson(const FString& Msg)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetBoolField(TEXT("ok"), false);
		Obj->SetStringField(TEXT("error"), Msg);
		return InfHeartHelpers::SerializeJsonObject(Obj);
	}

	TSharedPtr<FJsonObject> ParseJson(const FString& Text)
	{
		TSharedPtr<FJsonObject> Obj;
		const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Text);
		return FJsonSerializer::Deserialize(Reader, Obj) ? Obj : nullptr;
	}

	/** Copies the named fields that exist. */
	void CopyFields(const FJsonObject& From, FJsonObject& To, std::initializer_list<const TCHAR*> Names)
	{
		for (const TCHAR* Name : Names)
		{
			if (const TSharedPtr<FJsonValue> Value = From.TryGetField(Name))
			{
				To.SetField(Name, Value);
			}
		}
	}

	TSharedRef<FJsonObject> JobToJson(const FSlopyDevDirect3DJob& J)
	{
		TSharedRef<FJsonObject> O = MakeShared<FJsonObject>();
		O->SetBoolField(TEXT("ok"), J.bFinished ? J.bSucceeded : true);
		O->SetStringField(TEXT("jobId"), J.JobId);
		O->SetStringField(TEXT("provider"), Direct3DProviderId);
		O->SetStringField(TEXT("mode"), J.Mode);
		O->SetStringField(TEXT("assetName"), J.AssetName);
		O->SetStringField(TEXT("prompt_id"), J.PromptId);
		O->SetStringField(TEXT("status"), J.Status);
		O->SetStringField(TEXT("stage"), J.Stage);
		O->SetNumberField(TEXT("progress"), J.Progress);
		O->SetBoolField(TEXT("finished"), J.bFinished);
		O->SetStringField(TEXT("started_at"), J.StartedAt);
		O->SetStringField(TEXT("updated_at"), J.UpdatedAt);
		if (!J.Error.IsEmpty())
		{
			O->SetStringField(TEXT("error"), J.Error);
		}
		if (J.bFinished && J.bResumable && !J.PromptId.IsEmpty())
		{
			O->SetStringField(TEXT("resume_hint"), FString::Printf(
				TEXT("Do not generate again. Call Direct3DImportCompletedJob with PromptId '%s' to pick this job up."), *J.PromptId));
		}
		if (J.Result.IsValid())
		{
			CopyFields(*J.Result, *O, {
				TEXT("static_mesh_path"), TEXT("triangles_before"), TEXT("triangles_after"), TEXT("lod_count"), TEXT("convex_hulls"),
				TEXT("textured"), TEXT("game_ready"), TEXT("alignment"), TEXT("warnings"), TEXT("base_generator_used"),
				TEXT("detail_resolution"), TEXT("pbr_wiring"), TEXT("ran_on"), TEXT("colab_minutes") });
		}
		return O;
	}

	void EmitUiEventSafe(const FString& EventType, const TSharedRef<FJsonObject>& Payload)
	{
		AsyncTask(ENamedThreads::GameThread, [EventType, Payload]()
		{
			TFunction<void(const FString&, const TSharedRef<FJsonObject>&)> SinkCopy;
			{
				FScopeLock Lock(&GDirect3DJobsMutex);
				SinkCopy = GDirect3DUiSink;
			}
			if (SinkCopy)
			{
				SinkCopy(EventType, Payload);
			}
		});
	}

	/** Changes a job under the lock and returns a copy of it. */
	FSlopyDevDirect3DJob UpdateDirect3DJob(const FString& JobId, TFunctionRef<void(FSlopyDevDirect3DJob&)> Change)
	{
		FScopeLock Lock(&GDirect3DJobsMutex);
		FSlopyDevDirect3DJob* Job = GDirect3DJobs.Find(JobId);
		if (!Job)
		{
			return FSlopyDevDirect3DJob();
		}
		Change(*Job);
		Job->UpdatedAt = FDateTime::UtcNow().ToIso8601();
		return *Job;
	}

	/** The worker stops as soon as this file exists. That also works before ComfyUI knows the job, while Colab is still setting up. */
	FString CancelFilePath(const FString& JobId)
	{
		return FPaths::ConvertRelativePathToFull(FPaths::Combine(
			FPaths::ProjectSavedDir(), TEXT("SlopyDev"), TEXT("Direct3D"), TEXT("cancel"), JobId));
	}

	void CancelInComfyUi(const FString& PromptId)
	{
		UInfHeartDirect3DToolset::RunDirect3DWorkerCommand({ TEXT("cancel"), TEXT("--prompt-id"), PromptId }, FString());
	}

	void FailDirect3DJob(const FString& JobId, const FString& Error, bool bCancelled, bool bResumable, const TCHAR* ToolName)
	{
		const FSlopyDevDirect3DJob Job = UpdateDirect3DJob(JobId, [&](FSlopyDevDirect3DJob& J)
		{
			J.Status = bCancelled ? TEXT("cancelled") : TEXT("failed");
			J.Stage = bCancelled ? TEXT("Cancelled") : TEXT("Direct3D generation failed");
			J.Error = bCancelled ? TEXT("The job was cancelled.") : Error;
			J.bResumable = bResumable;
			J.bFinished = true;
		});
		if (!bCancelled)
		{
			FSlopyDevErrorLogger::LogError(
				TEXT("direct3d"), Error, TEXT("direct3d"), TEXT("Direct3D-V3-1.1"), TEXT(""), JobId, ToolName);
		}
		EmitUiEventSafe(TEXT("direct3d_complete"), JobToJson(Job));
	}

	void OnDirect3DProgress(const FString& JobId, const FJsonObject& Event)
	{
		FString Type, Status, Stage, PromptId, ActivePromptId;
		double Percent = 0.0;
		Event.TryGetStringField(TEXT("event"), Type);
		if (Type != TEXT("progress"))
		{
			return;
		}
		Event.TryGetStringField(TEXT("status"), Status);
		Event.TryGetStringField(TEXT("stage"), Stage);
		Event.TryGetStringField(TEXT("prompt_id"), PromptId);
		Event.TryGetStringField(TEXT("active_prompt_id"), ActivePromptId);
		Event.TryGetNumberField(TEXT("progress"), Percent);
		if (ActivePromptId.IsEmpty())
		{
			ActivePromptId = PromptId;
		}

		// A cancel can arrive before ComfyUI has given the next prompt an id. Send it as soon as there is one.
		bool bCancelNow = false;
		const FSlopyDevDirect3DJob Job = UpdateDirect3DJob(JobId, [&](FSlopyDevDirect3DJob& J)
		{
			const bool bNewPrompt = !ActivePromptId.IsEmpty() && J.ActivePromptId != ActivePromptId;
			bCancelNow = J.bCancelRequested && bNewPrompt;
			if (bNewPrompt) J.ActivePromptId = ActivePromptId;
			if (!PromptId.IsEmpty()) J.PromptId = PromptId;
			if (!J.bCancelRequested)
			{
				if (!Status.IsEmpty()) J.Status = Status;
				if (!Stage.IsEmpty()) J.Stage = Stage;
			}
			J.Progress = FMath::Clamp(static_cast<int32>(Percent), J.Progress, 99);
		});
		EmitUiEventSafe(TEXT("direct3d_progress"), JobToJson(Job));
		if (bCancelNow)
		{
			CancelInComfyUi(ActivePromptId);
		}
	}

	/** Adds the preview picture, which only the WebUI needs: agents must not get megabytes of base64. */
	void AddPreviewDataUrl(FJsonObject& Payload, const FString& PreviewPath)
	{
		TArray<uint8> Bytes;
		if (PreviewPath.IsEmpty() || !FFileHelper::LoadFileToArray(Bytes, *PreviewPath, FILEREAD_Silent) || Bytes.Num() == 0)
		{
			return;
		}
		const FString Ext = FPaths::GetExtension(PreviewPath).ToLower();
		const TCHAR* Mime = (Ext == TEXT("jpg") || Ext == TEXT("jpeg")) ? TEXT("image/jpeg")
			: (Ext == TEXT("webp") ? TEXT("image/webp") : TEXT("image/png"));
		Payload.SetStringField(TEXT("previewDataUrl"), FString::Printf(TEXT("data:%s;base64,%s"), Mime, *FBase64::Encode(Bytes)));
	}

	void ImportDirect3DResult(const FString& JobId, const FDirect3DImportOptions& Options, const TSharedRef<FJsonObject>& Worker)
	{
		check(IsInGameThread());
		FString ModelPath, TextureDir, PreviewPath, WorkerName;
		bool bGameReady = false;
		int32 TargetPolycount = Options.TargetPolycount;
		Worker->TryGetStringField(TEXT("model_path"), ModelPath);
		Worker->TryGetStringField(TEXT("texture_dir"), TextureDir);
		Worker->TryGetStringField(TEXT("preview_path"), PreviewPath);
		Worker->TryGetStringField(TEXT("asset_name"), WorkerName);
		Worker->TryGetBoolField(TEXT("game_ready"), bGameReady);
		if (TargetPolycount == UseSavedPolycount)
		{
			TargetPolycount = 0;
			Worker->TryGetNumberField(TEXT("target_faces"), TargetPolycount);
		}

		// A game-ready mesh already has the right triangle count, UVs and normals its normal map was baked for.
		// Simplifying or recomputing normals again would make that normal map wrong.
		const bool bCleanUp = Options.bRunGeometryCleanup && !bGameReady;
		const FString ImportJson = UInfHeartTripoToolset::TripoImportAndProcessMesh(
			ModelPath,
			Options.AssetName.IsEmpty() ? WorkerName : Options.AssetName,
			Options.DestinationFolder.IsEmpty() ? TEXT("/Game/GeneratedAssets/Direct3D") : Options.DestinationFolder,
			TextureDir, Options.bAutoWirePbr, bCleanUp, TargetPolycount,
			Options.bUniformRemesh, Options.LodTrianglePercents, Options.bGenerateCollision);

		const TSharedPtr<FJsonObject> Imported = ParseJson(ImportJson);
		bool bOk = false;
		if (!Imported.IsValid() || !Imported->TryGetBoolField(TEXT("ok"), bOk) || !bOk)
		{
			FString Error = ImportJson.Left(400);
			if (Imported.IsValid())
			{
				Imported->TryGetStringField(TEXT("error"), Error);
			}
			FailDirect3DJob(JobId, Error, false, true, TEXT("Direct3DImportAndProcess"));
			return;
		}

		CopyFields(*Worker, *Imported, {
			TEXT("textured"), TEXT("game_ready"), TEXT("alignment"), TEXT("warnings"), TEXT("base_generator_used"), TEXT("detail_resolution"),
			TEXT("ran_on"), TEXT("colab_minutes") });
		FString MeshPath;
		Imported->TryGetStringField(TEXT("static_mesh_path"), MeshPath);
		const FSlopyDevDirect3DJob Job = UpdateDirect3DJob(JobId, [&](FSlopyDevDirect3DJob& J)
		{
			Imported->TryGetStringField(TEXT("asset_name"), J.AssetName);
			J.Status = TEXT("done");
			J.Stage = FString::Printf(TEXT("Imported %s"), *MeshPath);
			J.Progress = 100;
			J.Result = Imported;
			J.bFinished = true;
			J.bSucceeded = true;
		});
		const TSharedRef<FJsonObject> Payload = JobToJson(Job);
		AddPreviewDataUrl(*Payload, PreviewPath);
		EmitUiEventSafe(TEXT("direct3d_complete"), Payload);
	}

	void RunDirect3DJob(const FString& JobId, const TArray<FString>& WorkerArgs, const FDirect3DImportOptions& Options)
	{
		const FString Output = UInfHeartDirect3DToolset::RunDirect3DWorkerCommand(
			WorkerArgs, FString(), [&JobId](const TSharedPtr<FJsonObject>& Event)
			{
				if (Event.IsValid())
				{
					OnDirect3DProgress(JobId, *Event);
				}
			});

		const TSharedPtr<FJsonObject> Worker = ParseJson(Output);
		bool bOk = false, bCancelled = false, bResumable = false;
		FString Error = Output.Left(450);
		if (Worker.IsValid())
		{
			Worker->TryGetBoolField(TEXT("ok"), bOk);
			Worker->TryGetBoolField(TEXT("cancelled"), bCancelled);
			Worker->TryGetBoolField(TEXT("resumable"), bResumable);
			Worker->TryGetStringField(TEXT("error"), Error);
		}

		const FSlopyDevDirect3DJob Job = UpdateDirect3DJob(JobId, [&](FSlopyDevDirect3DJob& J)
		{
			if (Worker.IsValid())
			{
				FString PromptId;
				if (Worker->TryGetStringField(TEXT("prompt_id"), PromptId) && !PromptId.IsEmpty()) J.PromptId = PromptId;
			}
			if (bOk && !J.bCancelRequested)
			{
				J.Status = TEXT("importing");
				J.Stage = TEXT("Importing into Unreal and building LODs and collision...");
				J.Progress = 96;
			}
		});
		if (!bOk || Job.bCancelRequested)
		{
			FailDirect3DJob(JobId, Error, bCancelled || Job.bCancelRequested, bResumable || bOk, TEXT("Direct3DGenerate"));
			return;
		}
		EmitUiEventSafe(TEXT("direct3d_progress"), JobToJson(Job));

		// ExecuteOnGameThread, not AsyncTask(GameThread): Interchange pumps the game thread task queue while it
		// imports, and doing that from inside an AsyncTask trips the TaskGraph RecursionGuard assertion.
		ExecuteOnGameThread(UE_SOURCE_LOCATION, [JobId, Options, WorkerRef = Worker.ToSharedRef()]()
		{
			ImportDirect3DResult(JobId, Options, WorkerRef);
		});
	}

	/** Forgets the oldest finished jobs. A running job is never forgotten. Call with the lock held. */
	void TrimFinishedDirect3DJobs()
	{
		for (int32 i = 0; GDirect3DJobOrder.Num() > MaxRememberedDirect3DJobs && i < GDirect3DJobOrder.Num();)
		{
			if (GDirect3DJobs.FindChecked(GDirect3DJobOrder[i]).bFinished)
			{
				GDirect3DJobs.Remove(GDirect3DJobOrder[i]);
				GDirect3DJobOrder.RemoveAt(i);
			}
			else
			{
				++i;
			}
		}
	}

	FString LaunchAsyncDirect3DJob(const FString& Mode, const TArray<FString>& WorkerArgs, const FDirect3DImportOptions& Options)
	{
		const FString RequestKey = FString::Join(WorkerArgs, TEXT("\n")) + TEXT("\n") + Options.DestinationFolder;
		FSlopyDevDirect3DJob NewJob;
		{
			FScopeLock Lock(&GDirect3DJobsMutex);
			for (const TPair<FString, FSlopyDevDirect3DJob>& Pair : GDirect3DJobs)
			{
				if (!Pair.Value.bFinished && !Pair.Value.bCancelRequested && Pair.Value.RequestKey == RequestKey)
				{
					TSharedRef<FJsonObject> Existing = JobToJson(Pair.Value);
					Existing->SetStringField(TEXT("message"), TEXT("The same Direct3D job is already running, so no second one was started. Poll Direct3DCheckJobStatus with this jobId."));
					return InfHeartHelpers::SerializeJsonObject(Existing);
				}
			}

			NewJob.JobId = TEXT("d3d_") + FGuid::NewGuid().ToString(EGuidFormats::Digits).Left(10);
			NewJob.RequestKey = RequestKey;
			NewJob.Mode = Mode;
			NewJob.AssetName = Options.AssetName;
			NewJob.StartedAt = FDateTime::UtcNow().ToIso8601();
			NewJob.UpdatedAt = NewJob.StartedAt;
			GDirect3DJobs.Add(NewJob.JobId, NewJob);
			GDirect3DJobOrder.Add(NewJob.JobId);
			TrimFinishedDirect3DJobs();
		}

		Async(EAsyncExecution::Thread, [JobId = NewJob.JobId, WorkerArgs, Options]()
		{
			TArray<FString> Args = WorkerArgs;
			Args.Add(TEXT("--cancel-file"));
			Args.Add(CancelFilePath(JobId));
			RunDirect3DJob(JobId, Args, Options);
			IFileManager::Get().Delete(*CancelFilePath(JobId), false, true, true);
		});

		TSharedRef<FJsonObject> Ack = JobToJson(NewJob);
		Ack->SetStringField(TEXT("message"), TEXT("Direct3D job started in the background and Unreal stays responsive. A full-quality sculpt can take around 30 minutes, so poll Direct3DCheckJobStatus with this jobId about once a minute until finished is true. The mesh is imported automatically. Do not start it again."));
		return InfHeartHelpers::SerializeJsonObject(Ack);
	}

	FString Direct3DOutputDir()
	{
		const FString Dir = FPaths::ConvertRelativePathToFull(
			FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("SlopyDev"), TEXT("Direct3D")));
		IFileManager::Get().MakeDirectory(*Dir, true);
		return Dir;
	}

	void AddOption(TArray<FString>& Args, const TCHAR* Flag, const FString& Value)
	{
		const FString Clean = Value.TrimStartAndEnd();
		if (!Clean.IsEmpty())
		{
			Args.Add(Flag);
			Args.Add(Clean);
		}
	}

	void AddFileOption(TArray<FString>& Args, const TCHAR* Flag, const FString& Path)
	{
		if (!Path.IsEmpty())
		{
			AddOption(Args, Flag, FPaths::ConvertRelativePathToFull(Path));
		}
	}

	/** Uniform remeshing throws UVs away, so textures would be baked for nothing. */
	void AddFinishOptions(TArray<FString>& Args, int32 TargetPolycount, bool bTexture, bool bUniformRemesh, const FString& IcmRunId)
	{
		AddOption(Args, TEXT("--target-faces"), FString::FromInt(FMath::Max(UseSavedPolycount, TargetPolycount)));
		AddOption(Args, TEXT("--texture"), bTexture && !bUniformRemesh ? TEXT("true") : TEXT("false"));
		AddOption(Args, TEXT("--icm-run-id"), IcmRunId);
	}

	FString Direct3DConfigPath()
	{
		return FPaths::Combine(FPlatformMisc::GetEnvironmentVariable(TEXT("LOCALAPPDATA")), TEXT("SlopyDev"), TEXT("direct3d_config.json"));
	}

	const TCHAR* const AlwaysDirect3DField = TEXT("always_use_direct3d");
	const TCHAR* const ColabInPipelineField = TEXT("colab_in_pipeline");

	bool ReadUserSwitch(const TCHAR* Field)
	{
		FString Text;
		bool bOn = false;
		if (FFileHelper::LoadFileToString(Text, *Direct3DConfigPath(), FFileHelper::EHashOptions::None, FILEREAD_Silent))
		{
			if (const TSharedPtr<FJsonObject> Config = ParseJson(Text))
			{
				Config->TryGetBoolField(Field, bOn);
			}
		}
		return bOn;
	}

	bool WriteUserSwitch(const TCHAR* Field, bool bEnabled)
	{
		const FString Path = Direct3DConfigPath();
		TSharedPtr<FJsonObject> Config = MakeShared<FJsonObject>();
		FString Text;
		if (FPaths::FileExists(Path))
		{
			if (!FFileHelper::LoadFileToString(Text, *Path))
			{
				return false;
			}
			if (!Text.TrimStartAndEnd().IsEmpty())
			{
				Config = ParseJson(Text);
				if (!Config.IsValid())
				{
					UE_LOG(LogInfHeartUnreal, Warning, TEXT("SLOPYDEV: %s is not valid JSON, so the Direct3D setting was not saved."), *Path);
					return false;
				}
			}
		}
		Config->SetBoolField(Field, bEnabled);
		return FFileHelper::SaveStringToFile(
			InfHeartHelpers::SerializeJsonObject(Config.ToSharedRef()), *Path, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
	}
}

bool UInfHeartDirect3DToolset::IsAlwaysDirect3D()
{
	return ReadUserSwitch(AlwaysDirect3DField);
}

bool UInfHeartDirect3DToolset::SetAlwaysDirect3D(bool bAlways)
{
	return WriteUserSwitch(AlwaysDirect3DField, bAlways);
}

bool UInfHeartDirect3DToolset::IsColabInPipeline()
{
	return ReadUserSwitch(ColabInPipelineField);
}

bool UInfHeartDirect3DToolset::SetColabInPipeline(bool bEnabled)
{
	return WriteUserSwitch(ColabInPipelineField, bEnabled);
}

bool UInfHeartDirect3DToolset::LaunchColabLoginTerminal()
{
	const FString ScriptPath = FPaths::ConvertRelativePathToFull(FPaths::Combine(
		FPaths::ProjectSavedDir(), TEXT("InfHeartUnreal"), TEXT("slopydev_colab_login.ps1")));
	const FString ScriptBody = TEXT(
		"Write-Host '=== SLOPYDEV x Google Colab sign-in ===' -ForegroundColor Cyan\r\n"
		"wsl.exe -d Ubuntu -- bash -lc 'command -v colab'\r\n"
		"if ($LASTEXITCODE -ne 0) {\r\n"
		"  Write-Host 'Colab tool not found in Ubuntu (WSL). Install it there with: uv tool install google-colab-cli' -ForegroundColor Red\r\n"
		"  return\r\n"
		"}\r\n"
		"Write-Host '1. Open the Google link below and pick the account with your Colab plan.' -ForegroundColor Yellow\r\n"
		"Write-Host '2. Tick the Colab box on the permissions page. Without it, Colab refuses every request.' -ForegroundColor Yellow\r\n"
		"Write-Host '3. Paste the code Google shows you here, in this window only.' -ForegroundColor Yellow\r\n"
		"wsl.exe -d Ubuntu -- bash -lc 'colab logout && colab usage'\r\n"
		"if ($LASTEXITCODE -eq 0) {\r\n"
		"  Write-Host 'Signed in. Return to SLOPYDEV and click Health Check.' -ForegroundColor Green\r\n"
		"} else {\r\n"
		"  Write-Host 'Colab still refuses. Run this again and check that the Colab box is ticked.' -ForegroundColor Red\r\n"
		"}\r\n");
	if (!FFileHelper::SaveStringToFile(ScriptBody, *ScriptPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM))
	{
		return false;
	}
	FProcHandle Handle = FPlatformProcess::CreateProc(
		TEXT("C:\\Windows\\System32\\cmd.exe"),
		*FString::Printf(TEXT("/c start \"SLOPYDEV - Google Colab sign-in\" powershell.exe -NoExit -ExecutionPolicy Bypass -File \"%s\""), *ScriptPath),
		true, false, false, nullptr, 0, nullptr, nullptr);
	const bool bStarted = Handle.IsValid();
	FPlatformProcess::CloseProc(Handle);
	return bStarted;
}

FString UInfHeartDirect3DToolset::GetProviderRuleText()
{
	if (!IsAlwaysDirect3D())
	{
		return FString();
	}
	const FString OfflineRule = IsColabInPipeline()
		? TEXT("The user has these jobs run on their Google Colab machine, so ComfyUI on this PC may be offline: start the job anyway and leave RunOn empty. ")
		: TEXT("If a model needs Direct3D and ComfyUI is offline, ask the user to start it. ");
	return FString(TEXT(
		"3D MODEL RULE SET BY THE USER. For each model that is needed, take the first of these that fits, without asking which one to use: "
		"(1) REUSE an asset that is already in the project and matches the size and style. "
		"(2) BUILD IT YOURSELF when it is simple or needs exact sizes: walls, floors, stairs, arches, pillars, crates, pipes, modular kits and other shapes made of flat or round parts. "
		"Use Geometry Script in Unreal, or Blender if it is connected. Make a real StaticMesh asset under /Game/GeneratedAssets/Built/<AssetName>, in centimeters, with modular pieces on an even grid, "
		"a sensible pivot, UVs, a material and collision, and look at a capture before calling it done. "
		"(3) USE DIRECT3D-V3 1.1 (InfHeartDirect3DToolset) when it is organic, ornate or worn, or has to match a picture: creatures, characters, statues, detailed hero props. "
		"If you built something and it does not look good enough, switch to Direct3D. If the user names a method, use that one. Say in one line which way you chose and why. "
		"Do not call TripoTextTo3D or TripoImageTo3D: they are switched off. "
		"Direct3D works from a picture, so for a text request first generate a reference image: the whole object, seen straight from the front, on a plain light background, "
		"then call Direct3DSingleView, or Direct3DMultiView for a character with a Front|Left|Back|Right sheet. "
		)) + OfflineRule + TEXT("Never fall back to Tripo or another paid service, and only the user can change this switch.");
}

FString UInfHeartDirect3DToolset::GetTripoBlockedError()
{
	const FString Rule = GetProviderRuleText();
	return Rule.IsEmpty() ? FString() : MakeErrJson(TEXT("Not started, no credits spent. ") + Rule);
}

void UInfHeartDirect3DToolset::SetUiEventSink(TFunction<void(const FString&, const TSharedRef<FJsonObject>&)> InSink)
{
	FScopeLock Lock(&GDirect3DJobsMutex);
	GDirect3DUiSink = MoveTemp(InSink);
}

void UInfHeartDirect3DToolset::ClearUiEventSink()
{
	FScopeLock Lock(&GDirect3DJobsMutex);
	GDirect3DUiSink = nullptr;
}

FString UInfHeartDirect3DToolset::RunDirect3DWorkerCommand(
	const TArray<FString>& Args,
	const FString& StdinPayload,
	TFunction<void(const TSharedPtr<FJsonObject>&)> OnProgressEvent)
{
	const FString WorkerScript = FindDirect3DWorkerScript();
	if (WorkerScript.IsEmpty())
	{
		return MakeErrJson(TEXT("SLOPYDEV Direct3D worker not found in plugin Content/Bridge/slopydev_comfyui_direct3d_worker.py."));
	}

	const FString PythonExe = FindDirect3DPythonExe();
	FString ParamStr = QuoteArg(WorkerScript);
	for (const FString& A : Args)
	{
		ParamStr += TEXT(" ") + QuoteArg(A);
	}

	void* StdoutRead = nullptr;
	void* StdoutWrite = nullptr;
	if (!FPlatformProcess::CreatePipe(StdoutRead, StdoutWrite, false))
	{
		return MakeErrJson(TEXT("Failed to create stdout pipe for Direct3D worker."));
	}

	void* StdinRead = nullptr;
	void* StdinWrite = nullptr;
	const bool bUseStdin = !StdinPayload.IsEmpty();
	if (bUseStdin && !FPlatformProcess::CreatePipe(StdinRead, StdinWrite, true))
	{
		FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
		return MakeErrJson(TEXT("Failed to create stdin pipe for Direct3D worker."));
	}

	uint32 ProcId = 0;
	FProcHandle Proc = FPlatformProcess::CreateProc(
		*PythonExe,
		*ParamStr,
		false,
		true,
		true,
		&ProcId,
		0,
		*FPaths::ProjectDir(),
		StdoutWrite,
		StdinRead,
		StdoutWrite);

	if (!Proc.IsValid())
	{
		FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
		if (bUseStdin) FPlatformProcess::ClosePipe(StdinRead, StdinWrite);
		return MakeErrJson(FString::Printf(TEXT("Failed to spawn Python Direct3D worker (%s)."), *PythonExe));
	}

	if (bUseStdin)
	{
		FTCHARToUTF8 Utf8(*StdinPayload);
		FPlatformProcess::WritePipe(StdinWrite, reinterpret_cast<const uint8*>(Utf8.Get()), Utf8.Length());
		FPlatformProcess::ClosePipe(nullptr, StdinWrite);
		StdinWrite = nullptr;
	}

	FString Buffer;
	FString LastJsonLine;
	FString AllOutput;

	auto DrainBuffer = [&](bool bFlushAll)
	{
		int32 NewlineIdx = INDEX_NONE;
		while (Buffer.FindChar(TEXT('\n'), NewlineIdx))
		{
			FString Line = Buffer.Left(NewlineIdx);
			Buffer.RightChopInline(NewlineIdx + 1);
			Line.TrimStartAndEndInline();
			if (Line.IsEmpty()) continue;
			AllOutput += Line + TEXT("\n");
			if (Line.StartsWith(TEXT("{")))
			{
				LastJsonLine = Line;
				if (OnProgressEvent)
				{
					TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Line);
					TSharedPtr<FJsonObject> EvObj;
					if (FJsonSerializer::Deserialize(Reader, EvObj) && EvObj.IsValid())
					{
						OnProgressEvent(EvObj);
					}
				}
			}
		}
		if (bFlushAll)
		{
			Buffer.TrimStartAndEndInline();
			if (!Buffer.IsEmpty())
			{
				AllOutput += Buffer;
				if (Buffer.StartsWith(TEXT("{"))) LastJsonLine = Buffer;
				Buffer.Empty();
			}
		}
	};

	while (FPlatformProcess::IsProcRunning(Proc))
	{
		const FString Chunk = FPlatformProcess::ReadPipe(StdoutRead);
		if (!Chunk.IsEmpty())
		{
			Buffer += Chunk;
			DrainBuffer(false);
		}
		else
		{
			FPlatformProcess::Sleep(0.08f);
		}
	}

	for (int32 Pass = 0; Pass < 8; ++Pass)
	{
		const FString Chunk = FPlatformProcess::ReadPipe(StdoutRead);
		if (Chunk.IsEmpty()) break;
		Buffer += Chunk;
	}
	DrainBuffer(true);

	int32 ReturnCode = 0;
	FPlatformProcess::GetProcReturnCode(Proc, &ReturnCode);
	FPlatformProcess::CloseProc(Proc);
	FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
	if (bUseStdin) FPlatformProcess::ClosePipe(StdinRead, StdinWrite);

	if (!LastJsonLine.IsEmpty())
	{
		return LastJsonLine;
	}
	return MakeErrJson(FString::Printf(TEXT("Direct3D worker exited (code %d) without JSON output: %s"), ReturnCode, *AllOutput.Left(400)));
}

FString UInfHeartDirect3DToolset::Direct3DHealthCheck(const FString& ComfyUiUrl)
{
	TArray<FString> Args = { TEXT("health") };
	if (!ComfyUiUrl.TrimStartAndEnd().IsEmpty())
	{
		Args.Add(TEXT("--url"));
		Args.Add(ComfyUiUrl.TrimStartAndEnd());
	}
	return RunDirect3DWorkerCommand(Args, FString());
}

void UInfHeartDirect3DToolset::RequestHealthReport()
{
	Async(EAsyncExecution::Thread, []()
	{
		if (const TSharedPtr<FJsonObject> Report = ParseJson(Direct3DHealthCheck(FString())))
		{
			EmitUiEventSafe(TEXT("direct3d_status"), Report.ToSharedRef());
		}
	});
}

FString UInfHeartDirect3DToolset::Direct3DConfigure(
	const FString& ComfyUiUrl,
	const FString& WorkflowDir,
	const FString& DefaultVramProfile,
	const FString& DefaultBaseGenerator,
	int32 DefaultTargetPolycount)
{
	TSharedRef<FJsonObject> Cfg = MakeShared<FJsonObject>();
	if (!ComfyUiUrl.TrimStartAndEnd().IsEmpty()) Cfg->SetStringField(TEXT("comfyui_url"), ComfyUiUrl.TrimStartAndEnd());
	if (!WorkflowDir.TrimStartAndEnd().IsEmpty()) Cfg->SetStringField(TEXT("workflow_dir"), WorkflowDir.TrimStartAndEnd());
	if (!DefaultVramProfile.TrimStartAndEnd().IsEmpty()) Cfg->SetStringField(TEXT("default_vram_profile"), DefaultVramProfile.TrimStartAndEnd());
	if (!DefaultBaseGenerator.TrimStartAndEnd().IsEmpty()) Cfg->SetStringField(TEXT("default_base_generator"), DefaultBaseGenerator.TrimStartAndEnd());
	if (DefaultTargetPolycount >= 0) Cfg->SetNumberField(TEXT("default_target_polycount"), DefaultTargetPolycount);
	return SaveDirect3DConfigJson(InfHeartHelpers::SerializeJsonObject(Cfg));
}

FString UInfHeartDirect3DToolset::SaveDirect3DConfigJson(const FString& ConfigJson)
{
	return RunDirect3DWorkerCommand({ TEXT("set-config") }, ConfigJson);
}

FString UInfHeartDirect3DToolset::Direct3DSingleView(
	const FString& ImagePath,
	const FString& AssetName,
	const FString& BaseGenerator,
	const FString& VramProfile,
	const FString& ClayRefinerImagePath,
	bool bAutoGrayscaleRefiner,
	bool bWatertightRemesh,
	const FString& DestinationFolder,
	bool bAutoWirePbr,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision,
	const FString& IcmRunId,
	int32 Seed,
	bool bTexture,
	const FString& RunOn)
{
	if (!FPaths::FileExists(ImagePath))
	{
		return MakeErrJson(FString::Printf(TEXT("Source image file does not exist: %s"), *ImagePath));
	}
	if (!ClayRefinerImagePath.IsEmpty() && !FPaths::FileExists(ClayRefinerImagePath))
	{
		return MakeErrJson(FString::Printf(TEXT("Clay refiner image file does not exist: %s"), *ClayRefinerImagePath));
	}

	const FString ResolvedName = UInfHeartTripoToolset::SanitizeAssetName(
		AssetName.IsEmpty() ? FPaths::GetBaseFilename(ImagePath) : AssetName, TEXT("Direct3DAsset"));
	TArray<FString> Args = {
		TEXT("single-view"),
		TEXT("--asset-name"), ResolvedName,
		TEXT("--out-dir"), Direct3DOutputDir(),
		TEXT("--auto-grayscale-refiner"), bAutoGrayscaleRefiner ? TEXT("true") : TEXT("false"),
		TEXT("--watertight"), bWatertightRemesh ? TEXT("true") : TEXT("false"),
		TEXT("--seed"), FString::FromInt(Seed),
	};
	AddFileOption(Args, TEXT("--image"), ImagePath);
	AddFileOption(Args, TEXT("--clay-image"), ClayRefinerImagePath);
	AddOption(Args, TEXT("--base-generator"), BaseGenerator);
	AddOption(Args, TEXT("--vram-profile"), VramProfile);
	AddOption(Args, TEXT("--run-on"), RunOn);
	AddFinishOptions(Args, TargetPolycount, bTexture, bUniformRemesh, IcmRunId);

	return LaunchAsyncDirect3DJob(TEXT("single_view"), Args, {
		ResolvedName, DestinationFolder, bAutoWirePbr, bRunGeometryCleanup,
		FMath::Max(UseSavedPolycount, TargetPolycount), bUniformRemesh, LodTrianglePercents, bGenerateCollision });
}

FString UInfHeartDirect3DToolset::Direct3DMultiView(
	const FString& SheetImagePath,
	const FString& FrontImagePath,
	const FString& LeftImagePath,
	const FString& RightImagePath,
	const FString& BackImagePath,
	const FString& AssetName,
	const FString& VramProfile,
	bool bWatertightRemesh,
	const FString& DestinationFolder,
	bool bAutoWirePbr,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision,
	const FString& IcmRunId,
	int32 Seed,
	bool bTexture,
	const FString& RunOn)
{
	const bool bHasSheet = !SheetImagePath.IsEmpty() && FPaths::FileExists(SheetImagePath);
	const bool bHasFour = FPaths::FileExists(FrontImagePath) && FPaths::FileExists(LeftImagePath)
		&& FPaths::FileExists(RightImagePath) && FPaths::FileExists(BackImagePath);
	if (!bHasSheet && !bHasFour)
	{
		return MakeErrJson(TEXT("Provide either an existing SheetImagePath (Front|Left|Back|Right) OR all 4 view images (FrontImagePath, LeftImagePath, RightImagePath, BackImagePath)."));
	}

	const FString ResolvedName = UInfHeartTripoToolset::SanitizeAssetName(
		AssetName.IsEmpty() ? FPaths::GetBaseFilename(bHasSheet ? SheetImagePath : FrontImagePath) : AssetName, TEXT("Direct3DCharacter"));
	TArray<FString> Args = {
		TEXT("multi-view"),
		TEXT("--asset-name"), ResolvedName,
		TEXT("--out-dir"), Direct3DOutputDir(),
		TEXT("--watertight"), bWatertightRemesh ? TEXT("true") : TEXT("false"),
		TEXT("--seed"), FString::FromInt(Seed),
	};
	if (bHasSheet)
	{
		AddFileOption(Args, TEXT("--sheet"), SheetImagePath);
	}
	else
	{
		AddFileOption(Args, TEXT("--front"), FrontImagePath);
		AddFileOption(Args, TEXT("--left"), LeftImagePath);
		AddFileOption(Args, TEXT("--right"), RightImagePath);
		AddFileOption(Args, TEXT("--back"), BackImagePath);
	}
	AddOption(Args, TEXT("--vram-profile"), VramProfile);
	AddOption(Args, TEXT("--run-on"), RunOn);
	AddFinishOptions(Args, TargetPolycount, bTexture, bUniformRemesh, IcmRunId);

	return LaunchAsyncDirect3DJob(TEXT("multi_view"), Args, {
		ResolvedName, DestinationFolder, bAutoWirePbr, bRunGeometryCleanup,
		FMath::Max(UseSavedPolycount, TargetPolycount), bUniformRemesh, LodTrianglePercents, bGenerateCollision });
}

FString UInfHeartDirect3DToolset::Direct3DCancelJob(const FString& JobId)
{
	FString TargetId = JobId.TrimStartAndEnd();
	FSlopyDevDirect3DJob Job;
	{
		FScopeLock Lock(&GDirect3DJobsMutex);
		if (TargetId.IsEmpty())
		{
			TArray<FString> Running = GDirect3DJobOrder.FilterByPredicate([](const FString& Id) { return !GDirect3DJobs.FindChecked(Id).bFinished; });
			if (Running.Num() != 1)
			{
				return MakeErrJson(FString::Printf(TEXT("%d Direct3D jobs are running. Pass the jobId of the one to cancel."), Running.Num()));
			}
			TargetId = Running[0];
		}
		FSlopyDevDirect3DJob* Found = GDirect3DJobs.Find(TargetId);
		if (!Found)
		{
			return MakeErrJson(FString::Printf(TEXT("Unknown Direct3D jobId '%s'."), *TargetId));
		}
		if (Found->bFinished || Found->Status == TEXT("importing"))
		{
			return MakeErrJson(FString::Printf(TEXT("Job '%s' can no longer be cancelled (%s)."), *TargetId, *Found->Status));
		}
		Found->bCancelRequested = true;
		Found->Status = TEXT("cancelling");
		Found->Stage = TEXT("Cancelling...");
		Job = *Found;
	}

	if (!FFileHelper::SaveStringToFile(TEXT("cancel"), *CancelFilePath(TargetId)))
	{
		UE_LOG(LogInfHeartUnreal, Warning, TEXT("SLOPYDEV: could not write %s, so a job on Colab may not stop at once."), *CancelFilePath(TargetId));
	}
	if (!Job.ActivePromptId.IsEmpty())
	{
		Async(EAsyncExecution::Thread, [PromptId = Job.ActivePromptId]() { CancelInComfyUi(PromptId); });
	}
	TSharedRef<FJsonObject> Ack = JobToJson(Job);
	Ack->SetStringField(TEXT("message"), TEXT("Cancelling this job. ComfyUI stops at the next step and other jobs in its queue are not touched. A rented Colab machine is switched off."));
	return InfHeartHelpers::SerializeJsonObject(Ack);
}

FString UInfHeartDirect3DToolset::Direct3DCheckJobStatus(const FString& JobId)
{
	FScopeLock Lock(&GDirect3DJobsMutex);
	if (!JobId.TrimStartAndEnd().IsEmpty())
	{
		if (const FSlopyDevDirect3DJob* J = GDirect3DJobs.Find(JobId.TrimStartAndEnd()))
		{
			return InfHeartHelpers::SerializeJsonObject(JobToJson(*J));
		}
		return MakeErrJson(FString::Printf(TEXT("Unknown Direct3D jobId '%s'. Jobs are forgotten when Unreal restarts; pick the newest one up with Direct3DImportCompletedJob and PromptId 'latest'."), *JobId));
	}

	TArray<TSharedPtr<FJsonValue>> Arr;
	for (int32 i = GDirect3DJobOrder.Num() - 1; i >= 0; --i)
	{
		if (const FSlopyDevDirect3DJob* J = GDirect3DJobs.Find(GDirect3DJobOrder[i]))
		{
			Arr.Add(MakeShared<FJsonValueObject>(JobToJson(*J)));
		}
	}
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), true);
	Root->SetNumberField(TEXT("count"), Arr.Num());
	Root->SetArrayField(TEXT("jobs"), Arr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartDirect3DToolset::Direct3DImportCompletedJob(
	const FString& PromptId,
	const FString& AssetName,
	const FString& DestinationFolder,
	bool bAutoWirePbr,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision,
	const FString& IcmRunId,
	bool bTexture)
{
	const FString CleanId = PromptId.TrimStartAndEnd();
	// Without a name the worker uses the one the job was queued with.
	const FString ResolvedName = AssetName.TrimStartAndEnd().IsEmpty()
		? FString() : UInfHeartTripoToolset::SanitizeAssetName(AssetName, TEXT("Direct3DAsset"));
	TArray<FString> Args = {
		TEXT("fetch-job"),
		TEXT("--prompt-id"), CleanId.IsEmpty() ? TEXT("latest") : CleanId,
		TEXT("--out-dir"), Direct3DOutputDir(),
	};
	AddOption(Args, TEXT("--asset-name"), ResolvedName);
	AddFinishOptions(Args, TargetPolycount, bTexture, bUniformRemesh, IcmRunId);

	return LaunchAsyncDirect3DJob(TEXT("fetch_job"), Args, {
		ResolvedName, DestinationFolder, bAutoWirePbr, bRunGeometryCleanup,
		FMath::Max(UseSavedPolycount, TargetPolycount), bUniformRemesh, LodTrianglePercents, bGenerateCollision });
}
